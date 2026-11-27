import hashlib
import json
import logging

from app.config import settings
from app.extensions import SessionLocal
from app.models.web_push_subscription import WebPushSubscription

logger = logging.getLogger(__name__)


def web_push_enabled() -> bool:
    return bool(settings.WEB_PUSH_VAPID_PUBLIC_KEY and settings.WEB_PUSH_VAPID_PRIVATE_KEY)


def endpoint_digest(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def send_category_review_notification(user_id: int) -> None:
    if not web_push_enabled():
        return
    db = SessionLocal()
    try:
        subscriptions = db.query(WebPushSubscription).filter_by(user_id=user_id).all()
        if not subscriptions:
            return
        try:
            from pywebpush import WebPushException, webpush
        except ImportError:
            logger.error("Web Push dependency is unavailable")
            return

        payload = json.dumps({
            "title": "A few transactions need your review",
            "body": "Help Ohmatt AI understand your spending. Review a few categories when you have a moment.",
            "url": "/dashboard?reviewTransactions=1",
        })
        for subscription in subscriptions:
            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
                    },
                    data=payload,
                    vapid_private_key=settings.WEB_PUSH_VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": settings.WEB_PUSH_VAPID_SUBJECT},
                    ttl=86400,
                )
            except WebPushException as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (404, 410):
                    db.delete(subscription)
                else:
                    logger.warning("Category review push delivery failed user_id=%s status=%s", user_id, status_code)
            except Exception:
                logger.exception("Category review push delivery failed user_id=%s", user_id)
        db.commit()
    finally:
        db.close()
