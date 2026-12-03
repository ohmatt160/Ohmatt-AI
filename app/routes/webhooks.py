# app/routes/webhooks.py
from fastapi import APIRouter, Depends, Request, HTTPException
from sqlalchemy.orm import Session
from datetime import datetime
import hashlib, hmac, json
from app.extensions import get_db
from app.models.transaction import Transaction
from app.models.user import User
from app.models.mono_webhook_event import MonoWebhookEvent
from sqlalchemy.exc import IntegrityError
from app.services.ai_service import ai_service
from app.config import settings
from app.utils.i18n import user_currency

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
MONO_WEBHOOK_MAX_BYTES = 64 * 1024


def _decode_json_object(body: bytes) -> dict:
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    return payload


def parse_mono_webhook(payload: dict, raw_body: bytes) -> dict | None:
    """Extract only sync metadata; do not persist Mono's PII-rich webhook body."""
    event_type = payload.get("event")
    if event_type not in {
        "mono.events.account_connected",
        "mono.events.account_updated",
        "mono.events.account_unlinked",
    }:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

    account = data.get("account")
    if event_type in {"mono.events.account_updated", "mono.events.account_unlinked"} and isinstance(account, dict):
        account_id = account.get("_id") or account.get("id") or data.get("id")
    else:
        account_id = data.get("id")
    if not isinstance(account_id, (str, int)) or not str(account_id).strip():
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    account_id = str(account_id).strip()
    if len(account_id) > 100:
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

    meta = data.get("meta") or {}
    if not isinstance(meta, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    account_app = account.get("app") if isinstance(account, dict) else None
    app_id = data.get("app") or account_app or payload.get("app")
    event_id = payload.get("event_id")
    if not isinstance(event_id, (str, int)) or not str(event_id).strip():
        event_id = hashlib.sha256(raw_body).hexdigest()
    elif len(str(event_id)) > 200:
        event_id = hashlib.sha256(str(event_id).encode("utf-8")).hexdigest()

    retrieved_data = meta.get("retrieved_data")
    if not isinstance(retrieved_data, list):
        retrieved_data = []
    return {
        "event_id": str(event_id)[:200],
        "event_type": event_type,
        "account_id": account_id,
        "app_id": str(app_id)[:100] if app_id else None,
        "data_status": str(meta.get("data_status") or "").upper()[:32] or None,
        "sync_status": str(meta.get("sync_status") or "").upper()[:40] or None,
        "has_new_data": meta.get("has_new_data") if isinstance(meta.get("has_new_data"), bool) else None,
        "retrieved_data": [str(item)[:32] for item in retrieved_data[:16]],
    }


@router.post("/mono")
async def mono_webhook(request: Request, db: Session = Depends(get_db)):
    """Authenticate and durably queue Mono account events for asynchronous sync."""
    expected_secret = settings.MONO_WEBHOOK_SECRET
    if not all((
        settings.MONO_ENABLED,
        settings.MONO_SECRET_KEY,
        settings.MONO_PUBLIC_KEY,
        expected_secret,
        settings.BANK_TOKEN_ENCRYPTION_KEY,
    )):
        raise HTTPException(status_code=503, detail="Webhook is not configured")
    supplied_secret = request.headers.get("mono-webhook-secret", "")
    if not supplied_secret or not hmac.compare_digest(supplied_secret, expected_secret):
        raise HTTPException(status_code=401, detail="Invalid signature")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MONO_WEBHOOK_MAX_BYTES:
                raise HTTPException(status_code=413, detail="Webhook payload too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid content length") from exc
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MONO_WEBHOOK_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Webhook payload too large")
    raw_body = bytes(body)
    if not raw_body:
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    payload = _decode_json_object(raw_body)
    event = parse_mono_webhook(payload, raw_body)
    if event is None:
        return {"status": "ignored"}
    if settings.MONO_APP_ID and event["app_id"] and not hmac.compare_digest(
        settings.MONO_APP_ID, event["app_id"]
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook app")

    if db.query(MonoWebhookEvent.id).filter_by(event_id=event["event_id"]).first():
        return {"status": "duplicate"}
    db.add(MonoWebhookEvent(**event, status="pending", available_at=datetime.utcnow()))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate"}
    return {"status": "accepted"}


@router.post("/flutterwave")
async def flutterwave_webhook(request: Request, db: Session = Depends(get_db)):
    """Receive transaction notifications from Flutterwave"""
    payload = _decode_json_object(await request.body())
    signature = request.headers.get("verif-hash", "")

    expected_signature = settings.FLUTTERWAVE_WEBHOOK_SECRET
    if not expected_signature:
        raise HTTPException(503, "Webhook is not configured")
    if not signature or not hmac.compare_digest(signature, expected_signature):
        raise HTTPException(401, "Invalid signature")

    event = payload.get("event")
    data = payload.get("data", {})
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

    if event == "charge.completed" and data.get("status") == "successful":
        # Find user by customer email
        customer = data.get("customer", {})
        if not isinstance(customer, dict):
            raise HTTPException(status_code=400, detail="Invalid webhook payload")
        email = customer.get("email")
        if email:
            user = db.query(User).filter_by(email=email).first()
            if user:
                transaction_id = str(data.get("id")) if data.get("id") is not None else None
                if transaction_id and db.query(Transaction.id).filter_by(transaction_id=transaction_id).first():
                    return {"status": "ok"}
                description = data.get("narration", "Flutterwave payment")
                amount = data.get("amount", 0)
                category, confidence, category_source = ai_service.categorize_transaction_with_source(description)

                transaction = Transaction(
                    user_id=user.id,
                    description=description,
                    amount=amount,
                    date=datetime.utcnow(),
                    datetime=datetime.utcnow(),
                    category=category,
                    ml_confidence=confidence,
                    category_source=category_source,
                    transaction_id=transaction_id,
                    currency=data.get("currency") or user_currency(user),
                    pending=False
                )
                db.add(transaction)
                db.commit()
                print(f"[Webhook] Transaction created for {email}: {description} - {amount}")

    return {"status": "ok"}


@router.post("/paystack")
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    """Receive transaction notifications from Paystack"""
    payload = _decode_json_object(await request.body())
    signature = request.headers.get("x-paystack-signature", "")

    event = payload.get("event")
    data = payload.get("data", {})
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

    webhook_secret = settings.PAYSTACK_WEBHOOK_SECRET or settings.PAYSTACK_SECRET_KEY
    if not webhook_secret:
        raise HTTPException(503, "Webhook is not configured")
    if webhook_secret:
        computed = hmac.new(
            webhook_secret.encode('utf-8'),
            (await request.body()),
            hashlib.sha512
        ).hexdigest()
        if not signature or not hmac.compare_digest(computed, signature):
            raise HTTPException(401, "Invalid signature")

    if event == "charge.success":
        customer = data.get("customer", {})
        if not isinstance(customer, dict):
            raise HTTPException(status_code=400, detail="Invalid webhook payload")
        email = customer.get("email")
        if email:
            user = db.query(User).filter_by(email=email).first()
            if user:
                transaction_id = str(data.get("id")) if data.get("id") is not None else None
                if transaction_id and db.query(Transaction.id).filter_by(transaction_id=transaction_id).first():
                    return {"status": "ok"}
                description = data.get("metadata", {}).get("description", "Paystack payment")
                amount = data.get("amount", 0) / 100  # Paystack uses kobo
                category, confidence, category_source = ai_service.categorize_transaction_with_source(description)

                transaction = Transaction(
                    user_id=user.id,
                    description=description,
                    amount=amount,
                    date=datetime.utcnow(),
                    datetime=datetime.utcnow(),
                    category=category,
                    ml_confidence=confidence,
                    category_source=category_source,
                    transaction_id=transaction_id,
                    currency=data.get("currency") or user_currency(user),
                    pending=False
                )
                db.add(transaction)
                db.commit()
                print(f"[Webhook] Transaction created for {email}: {description} - {amount}")

    return {"status": "ok"}

@router.post("/plaid")
async def plaid_webhook(request: Request):
    """Receive transaction updates from Plaid"""
    payload = _decode_json_object(await request.body())

    webhook_type = payload.get("webhook_type")
    webhook_code = payload.get("webhook_code")

    if webhook_type == "TRANSACTIONS" and webhook_code == "DEFAULT_UPDATE":
        item_id = payload.get("item_id")
        # Sync transactions for this item
        # Find user by item_id and trigger sync
        print(f"[Webhook] Plaid transactions update for item: {item_id}")

    return {"status": "ok"}
