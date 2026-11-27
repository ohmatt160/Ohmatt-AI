# app/routes/transactions.py
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timedelta
import logging
from urllib.parse import urlparse


from app.extensions import get_db
from app.config import settings
from app.models.user import User
from app.models.transaction import Transaction
from app.models.merchant_category_rule import MerchantCategoryRule
from app.models.web_push_subscription import WebPushSubscription
from app.schemas.transactions import TransactionCreate, TransactionResponse
from app.services.ai_service import ai_service
from app.services.merchant_category_service import CATEGORY_REVIEW_THRESHOLD, normalize_merchant_key
from app.services.web_push_service import endpoint_digest, web_push_enabled
from app.utils.auth import get_current_user
from app.utils.i18n import t, user_language
# Add this after transaction is saved
from app.services.insight_service import InsightService
from app.models.insight import Insight
from app.middleware.activity import log_activity


router = APIRouter(prefix="/transactions", tags=["transactions"])
logger = logging.getLogger(__name__)


class TransactionUpdate(BaseModel):
    description: Optional[str] = None
    amount: Optional[float] = None
    date: Optional[str] = None
    category: Optional[str] = None


class CategoryCorrection(BaseModel):
    category: str = Field(..., min_length=1, max_length=100)
    apply_to_merchant: bool = False


class PushSubscriptionPayload(BaseModel):
    endpoint: str = Field(..., min_length=20, max_length=2048)
    p256dh: str = Field(..., min_length=20, max_length=200)
    auth: str = Field(..., min_length=8, max_length=100)


class PushUnsubscribePayload(BaseModel):
    endpoint: str = Field(..., min_length=20, max_length=2048)



@router.post("", response_model=dict)
async def create_transaction(
    data: TransactionCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Create a transaction with AI categorization"""
    # Parse date
    transaction_date = None
    if data.date:
        try:
            transaction_date = datetime.strptime(data.date, "%Y-%m-%d %H:%M")
        except ValueError:
            raise HTTPException(400, "Invalid date format. Use YYYY-MM-DD HH:MM")
    else:
        transaction_date = datetime.utcnow()

    # AI categorization
    category, confidence, category_source = ai_service.categorize_transaction_with_source(data.description)

    # Create transaction
    transaction = Transaction(
        user_id=current_user.id,
        description=data.description,
        amount=data.amount,
        date=transaction_date,
        datetime=transaction_date,
        category=category,
        ml_confidence=confidence,
        category_source=category_source,
        currency=(current_user.preferences or {}).get("currency", "USD"),
        pending=False
    )

    db.add(transaction)
    db.commit()
    db.refresh(transaction)
    try:
        InsightService.generate_insights(db, current_user)
    except Exception:
        # Insight generation is an enhancement and must not turn a committed
        # transaction into an apparent failure that users may retry.
        db.rollback()
        logger.exception("Insight generation failed user_id=%s", current_user.id)
    log_activity(db,
        request,
        current_user.id,
        "transaction_create",
        entity_type="transaction",
        entity_id=transaction.id,
        description=f"Created transaction: {transaction.description}",
        metadata={"amount": transaction.amount, "category": transaction.category},
    )
    log_activity(db,
        request,
        current_user.id,
        "insight_generation",
        entity_type="insight",
        description="Generated insights after transaction creation",
    )

    insights = ai_service.analyze_spending(
        db,
        current_user.id,
        (current_user.preferences or {}).get("currency", "USD"),
    )


    return {
        "message": t("transaction_added", lang=user_language(current_user)),
        "transaction": {
            "id": transaction.id,
            "description": transaction.description,
            "amount": transaction.amount,
            "date": transaction.date.isoformat() if transaction.date else None,
            "category": transaction.category,
            "confidence": transaction.ml_confidence,
        },
        "insights": insights,
    }


@router.get("", response_model=List[TransactionResponse])
async def list_transactions(
    days: int = Query(30, ge=1, le=365),
    category: Optional[str] = Query(None, max_length=100),
    search: Optional[str] = Query(None, max_length=100),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get user's transactions with optional filtering"""
    start_date = datetime.utcnow() - timedelta(days=days)

    query = db.query(Transaction).filter(
        Transaction.user_id == current_user.id,
        Transaction.date >= start_date
    )

    if category:
        query = query.filter_by(category=category)
    if search:
        query = query.filter(Transaction.description.ilike(f"%{search}%"))

    transactions = query.order_by(Transaction.date.desc()).offset(offset).limit(limit).all()

    return [
        {
            "id": t.id,
            "description": t.description,
            "amount": t.amount,
            "date": t.date.isoformat() if t.date else None,
            "category": t.category,
            "user_category": t.user_category,
            "category_source": "user" if t.user_category else t.category_source,
            "ml_confidence": t.ml_confidence,
            "currency": t.currency or "USD",
            "pending": t.pending or False,
            "merchant_name": t.merchant_name,
        }
        for t in transactions
    ]

@router.get("/categories")
async def get_categories(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get user's spending by category"""
    category_rows = (
        db.query(
            Transaction.category,
            func.coalesce(func.sum(Transaction.amount), 0),
            func.count(Transaction.id),
        )
        .filter(Transaction.user_id == current_user.id)
        .group_by(Transaction.category)
        .all()
    )

    return {
        "categories": [
            {
                "name": category or "Uncategorized",
                "total": round(float(total or 0), 2),
                "count": count,
            }
            for category, total, count in sorted(
                category_rows,
                key=lambda row: float(row[1] or 0),
                reverse=True,
            )
        ]
    }


@router.get("/review")
async def get_category_review_queue(
    limit: int = Query(5, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    needs_review = db.query(Transaction).filter(
        Transaction.user_id == current_user.id,
        Transaction.user_category.is_(None),
        (Transaction.ml_confidence < CATEGORY_REVIEW_THRESHOLD) | (Transaction.ml_confidence.is_(None)) | (Transaction.category.in_(("Other", "Uncategorized"))) | (Transaction.category.is_(None)),
    )
    count = needs_review.count()
    rows = needs_review.order_by(Transaction.date.desc(), Transaction.id.desc()).offset(offset).limit(limit).all()
    return {
        "count": count,
        "transactions": [
            {
                "id": item.id,
                "description": item.description,
                "merchant_name": item.merchant_name,
                "category": item.category,
                "ml_confidence": item.ml_confidence,
                "category_source": item.category_source,
                "amount": item.amount,
                "currency": item.currency,
                "date": item.date.isoformat() if item.date else None,
            }
            for item in rows
        ],
    }


@router.get("/push/public-key")
async def get_web_push_public_key(current_user: User = Depends(get_current_user)):
    return {"enabled": web_push_enabled(), "public_key": settings.WEB_PUSH_VAPID_PUBLIC_KEY or None}


@router.get("/push/subscription/status")
async def get_web_push_subscription_status(
    endpoint_hash: str = Query(..., min_length=64, max_length=64),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if any(character not in "0123456789abcdef" for character in endpoint_hash):
        raise HTTPException(400, "Invalid browser notification identifier")
    exists = db.query(WebPushSubscription.id).filter_by(
        endpoint_hash=endpoint_hash,
        user_id=current_user.id,
    ).limit(1).first()
    return {"enabled": bool(exists)}


@router.post("/push/subscription")
async def save_web_push_subscription(
    data: PushSubscriptionPayload,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not web_push_enabled():
        raise HTTPException(503, "Browser notifications are not configured")
    parsed = urlparse(data.endpoint)
    hostname = (parsed.hostname or "").lower()
    supported_hosts = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    if parsed.scheme != "https" or not valid_port or not any(hostname == host or hostname.endswith(f".{host}") for host in supported_hosts):
        raise HTTPException(400, "Unsupported browser notification endpoint")

    digest = endpoint_digest(data.endpoint)
    subscription = db.query(WebPushSubscription).filter_by(endpoint_hash=digest).first()
    if subscription and subscription.user_id != current_user.id:
        raise HTTPException(409, "This browser is already registered to another account")
    if not subscription:
        subscription = WebPushSubscription(user_id=current_user.id, endpoint_hash=digest, endpoint=data.endpoint)
        db.add(subscription)
    subscription.p256dh = data.p256dh
    subscription.auth = data.auth
    preferences = dict(current_user.preferences or {})
    preferences["transaction_review_push"] = True
    current_user.preferences = preferences
    db.commit()
    return {"enabled": True}


@router.delete("/push/subscription")
async def delete_web_push_subscription(
    data: PushUnsubscribePayload,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    subscription = db.query(WebPushSubscription).filter_by(
        endpoint_hash=endpoint_digest(data.endpoint),
        user_id=current_user.id,
    ).first()
    if subscription:
        db.delete(subscription)
        remaining = db.query(WebPushSubscription.id).filter_by(user_id=current_user.id).limit(1).first()
        if not remaining:
            preferences = dict(current_user.preferences or {})
            preferences["transaction_review_push"] = False
            current_user.preferences = preferences
        db.commit()
    return {"enabled": False}


# app/routes/transactions.py - add
@router.get("/insights")
async def get_insights(
        days: int = Query(30, ge=1, le=365),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    """Get stored AI insights"""

    start_date = datetime.utcnow() - timedelta(days=days)

    insights = db.query(Insight).filter(
        Insight.user_id == current_user.id,
        Insight.created_at >= start_date
    ).order_by(Insight.created_at.desc()).limit(100).all()

    return [
        {
            "id": i.id,
            "type": i.type,
            "title": i.title,
            "description": i.description,
            "category": i.category,
            "amount": i.amount,
            "severity": i.severity,
            "is_read": i.is_read,
            "created_at": i.created_at.isoformat()
        }
        for i in insights
    ]


@router.put("/{transaction_id}", response_model=dict)
async def update_transaction(
        transaction_id: int,
        data: TransactionUpdate,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    transaction = db.query(Transaction).filter_by(id=transaction_id, user_id=current_user.id).first()
    if not transaction:
        raise HTTPException(404, "Transaction not found")

    update_data = data.dict(exclude_unset=True)
    if "date" in update_data and update_data["date"]:
        try:
            update_data["date"] = datetime.strptime(update_data["date"], "%Y-%m-%d %H:%M")
            transaction.datetime = update_data["date"]
        except ValueError:
            raise HTTPException(400, "Invalid date format. Use YYYY-MM-DD HH:MM")

    for field, value in update_data.items():
        setattr(transaction, field, value)

    db.commit()
    db.refresh(transaction)
    log_activity(db,
        request,
        current_user.id,
        "transaction_update",
        entity_type="transaction",
        entity_id=transaction.id,
        description=f"Updated transaction: {transaction.description}",
        metadata={"fields": list(update_data.keys())},
    )
    return {"message": t("transaction_updated", lang=user_language(current_user)), "transaction": {"id": transaction.id, "category": transaction.category}}


@router.delete("/{transaction_id}")
async def delete_transaction(
        transaction_id: int,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    transaction = db.query(Transaction).filter_by(id=transaction_id, user_id=current_user.id).first()
    if not transaction:
        raise HTTPException(404, "Transaction not found")
    description = transaction.description
    db.delete(transaction)
    db.commit()
    log_activity(db,
        request,
        current_user.id,
        "transaction_delete",
        entity_type="transaction",
        entity_id=transaction_id,
        description=f"Deleted transaction: {description}",
    )
    return {"message": t("transaction_deleted", lang=user_language(current_user))}


@router.put("/{transaction_id}/category")
async def correct_transaction_category(
        transaction_id: int,
        data: CategoryCorrection,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    transaction = db.query(Transaction).filter_by(id=transaction_id, user_id=current_user.id).first()
    if not transaction:
        raise HTTPException(404, "Transaction not found")
    previous = transaction.category
    transaction.user_category = data.category
    transaction.category = data.category
    transaction.category_source = "user"
    merchant_key = normalize_merchant_key(transaction.merchant_name)
    rule_saved = False
    if data.apply_to_merchant and merchant_key:
        rule = db.query(MerchantCategoryRule).filter_by(
            user_id=current_user.id,
            merchant_key=merchant_key,
        ).first()
        if rule:
            rule.category = data.category
            rule.merchant_name = transaction.merchant_name[:200]
        else:
            db.add(MerchantCategoryRule(
                user_id=current_user.id,
                merchant_key=merchant_key,
                merchant_name=transaction.merchant_name[:200],
                category=data.category,
            ))
        rule_saved = True
    db.commit()
    log_activity(db,
        request,
        current_user.id,
        "ai_category_correction",
        entity_type="transaction",
        entity_id=transaction.id,
        description=f"Corrected AI category from {previous or t('uncategorized', lang=user_language(current_user))} to {data.category}",
        metadata={"previous_category": previous, "corrected_category": data.category},
    )
    return {
        "message": t("category_correction_saved", lang=user_language(current_user)),
        "id": transaction.id,
        "category": transaction.category,
        "user_category": transaction.user_category,
        "category_source": transaction.category_source,
        "merchant_rule_saved": rule_saved,
    }


@router.put("/insights/{insight_id}/read")
async def mark_insight_read(
        insight_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
):
    """Mark an AI insight as read"""

    insight = db.query(Insight).filter(
        Insight.id == insight_id,
        Insight.user_id == current_user.id
    ).first()

    if not insight:
        raise HTTPException(404, "Insight not found")

    insight.is_read = True
    db.commit()

    return {"success": True}
