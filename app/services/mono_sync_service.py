import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import or_

from app.config import settings
from app.extensions import SessionLocal, database_url
from app.models.bank_connection import BankConnection
from app.models.bank_provider import BankProvider
from app.models.mono_webhook_event import MonoWebhookEvent
from app.models.user import User
from app.providers.mono_provider import MonoProvider
from app.utils.field_encryption import bank_token_hash

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 12
LOCK_TIMEOUT = timedelta(minutes=5)


def _claim_batch(limit: int = 20) -> list[int]:
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        query = db.query(MonoWebhookEvent).filter(
            or_(
                (MonoWebhookEvent.status == "pending")
                & (MonoWebhookEvent.available_at <= now),
                (MonoWebhookEvent.status == "processing")
                & (MonoWebhookEvent.locked_at < now - LOCK_TIMEOUT),
            )
        ).order_by(MonoWebhookEvent.created_at.asc()).limit(limit)
        if not database_url.startswith("sqlite"):
            query = query.with_for_update(skip_locked=True)
        events = query.all()
        for event in events:
            event.status = "processing"
            event.locked_at = now
            event.attempts += 1
        db.commit()
        return [event.id for event in events]
    finally:
        db.close()


def _retry_or_fail(db, event: MonoWebhookEvent, error_code: str) -> None:
    event.last_error_code = error_code[:100]
    event.locked_at = None
    if event.attempts >= MAX_ATTEMPTS:
        event.status = "failed"
        logger.error("Mono webhook processing exhausted retries event_id=%s", event.event_id)
    else:
        event.status = "pending"
        event.available_at = datetime.utcnow() + timedelta(
            seconds=min(300, 2 ** min(event.attempts, 8))
        )
    db.commit()


def _process_event(event_id: int) -> None:
    db = SessionLocal()
    try:
        event = db.query(MonoWebhookEvent).filter_by(id=event_id).first()
        if not event or event.status != "processing":
            return

        if event.event_type == "internal.account_unlink" and event.connection_id:
            connection = db.query(BankConnection).filter_by(id=event.connection_id).first()
        else:
            connection = (
                db.query(BankConnection)
                .join(BankProvider, BankProvider.id == BankConnection.provider_id)
                .filter(
                    BankProvider.api_name == "mono",
                    BankConnection.access_token_hash == bank_token_hash(event.account_id),
                )
                .first()
            )
            if not connection and event.event_type == "mono.events.account_unlinked":
                from app.models.bank_account import BankAccount

                connection_row = (
                    db.query(BankAccount.connection_id)
                    .join(BankConnection, BankConnection.id == BankAccount.connection_id)
                    .join(BankProvider, BankProvider.id == BankConnection.provider_id)
                    .filter(
                        BankProvider.api_name == "mono",
                        BankAccount.account_id == event.account_id,
                    )
                    .first()
                )
                connection_id = connection_row[0] if connection_row else None
                if connection_id:
                    connection = db.query(BankConnection).filter_by(id=connection_id).first()
        if not connection:
            _retry_or_fail(db, event, "connection_not_found")
            return

        now = datetime.utcnow()
        if event.event_type in {"internal.account_unlink", "mono.events.account_unlinked"}:
            provider = MonoProvider({
                "secret_key": settings.MONO_SECRET_KEY,
                "base_url": settings.MONO_BASE_URL,
            })
            provider.unlink_account(event.account_id)
            connection.is_active = False
            connection.sync_status = "disconnected"
            connection.access_token = None
            for account in connection.accounts:
                account.is_active = False
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            event.last_error_code = None
            db.commit()
            return

        if event.event_type == "mono.events.account_connected" and event.data_status == "PROCESSING":
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if event.sync_status == "REAUTHORISATION_REQUIRED":
            connection.sync_status = "reauthorization_required"
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if event.sync_status == "FAILED" or event.data_status == "FAILED":
            connection.sync_status = "error"
            connection.sync_requested_at = now
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if event.data_status == "PROCESSING":
            connection.sync_status = "syncing"
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if event.data_status == "UNAVAILABLE":
            connection.sync_status = "unavailable"
            connection.sync_requested_at = now
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if event.has_new_data is False:
            connection.sync_status = "synced"
            connection.last_sync = now
            connection.sync_requested_at = now
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        if not connection.is_active:
            event.status = "processed"
            event.processed_at = now
            event.locked_at = None
            db.commit()
            return

        user = db.query(User).filter_by(id=connection.user_id).first()
        if not user:
            _retry_or_fail(db, event, "user_not_found")
            return

        connection.sync_status = "syncing"
        db.commit()

        country = getattr(user, "country", None)
        default_currency = (
            country.currency if country and country.currency
            else (user.preferences or {}).get("currency", "USD")
        )
        provider = MonoProvider({
            "secret_key": settings.MONO_SECRET_KEY,
            "public_key": settings.MONO_PUBLIC_KEY,
            "base_url": settings.MONO_BASE_URL,
            "default_currency": default_currency,
            "realtime_enabled": False,
        })

        from app.routes.bank import sync_provider_transactions, upsert_provider_accounts

        accounts_data = provider.get_accounts(connection.access_token)
        accounts = upsert_provider_accounts(db, user, connection, accounts_data)
        sync_provider_transactions(
            db,
            user,
            connection,
            provider,
            accounts,
            full_history=connection.last_sync is None,
        )
        connection.sync_status = (
            "partial" if event.data_status == "PARTIAL" else "synced"
        )
        connection.last_sync = datetime.utcnow()
        connection.sync_requested_at = connection.last_sync
        event.status = "processed"
        event.processed_at = datetime.utcnow()
        event.locked_at = None
        event.last_error_code = None
        db.commit()
    except Exception as exc:
        db.rollback()
        event = db.query(MonoWebhookEvent).filter_by(id=event_id).first()
        if event:
            _retry_or_fail(db, event, type(exc).__name__)
        logger.warning(
            "Mono webhook processing failed event_row=%s error_type=%s",
            event_id,
            type(exc).__name__,
        )
    finally:
        db.close()


def process_webhook_batch() -> int:
    event_ids = _claim_batch()
    for event_id in event_ids:
        _process_event(event_id)
    return len(event_ids)


def trigger_due_refreshes(limit: int = 10) -> int:
    """Start spaced real-time refreshes; Mono enforces a five-minute account limit."""
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        cutoff = now - timedelta(minutes=settings.MONO_AUTO_SYNC_INTERVAL_MINUTES)
        query = (
            db.query(BankConnection)
            .join(BankProvider, BankProvider.id == BankConnection.provider_id)
            .filter(
                BankProvider.api_name == "mono",
                BankConnection.is_active.is_(True),
                or_(BankConnection.last_sync.is_(None), BankConnection.last_sync <= cutoff),
                or_(BankConnection.sync_requested_at.is_(None), BankConnection.sync_requested_at <= cutoff),
            )
            .order_by(BankConnection.last_sync.asc().nullsfirst())
            .limit(limit)
        )
        if not database_url.startswith("sqlite"):
            query = query.with_for_update(skip_locked=True)
        connections = query.all()
        scheduled = [(item.id, item.access_token) for item in connections if item.access_token]
        for item in connections:
            item.sync_requested_at = now
            item.sync_status = "syncing"
        db.commit()
    finally:
        db.close()

    for connection_id, account_id in scheduled:
        provider = MonoProvider({
            "secret_key": settings.MONO_SECRET_KEY,
            "public_key": settings.MONO_PUBLIC_KEY,
            "base_url": settings.MONO_BASE_URL,
        })
        try:
            provider.request_realtime_sync(account_id)
        except Exception as exc:
            retry_db = SessionLocal()
            try:
                connection = retry_db.query(BankConnection).filter_by(id=connection_id).first()
                if connection and connection.is_active:
                    connection.sync_status = "error"
                    connection.sync_requested_at = datetime.utcnow() - timedelta(
                        minutes=max(0, settings.MONO_AUTO_SYNC_INTERVAL_MINUTES - 5)
                    )
                    retry_db.commit()
            finally:
                retry_db.close()
            logger.warning(
                "Mono refresh request failed connection_id=%s error_type=%s",
                connection_id,
                type(exc).__name__,
            )
    return len(scheduled)


def run_mono_sync_iteration() -> None:
    process_webhook_batch()
    trigger_due_refreshes()


async def run_mono_sync_worker(stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(run_mono_sync_iteration)
        except Exception:
            logger.exception("Mono sync worker iteration failed")
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=settings.MONO_SYNC_WORKER_INTERVAL_SECONDS
            )
        except asyncio.TimeoutError:
            pass
