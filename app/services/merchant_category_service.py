import re

from sqlalchemy.orm import Session

from app.models.merchant_category_rule import MerchantCategoryRule

CATEGORY_REVIEW_THRESHOLD = 0.9


def normalize_provider_category(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("detailed") or value.get("primary") or value.get("name") or value.get("category")
    if isinstance(value, (list, tuple)):
        value = next((item for item in reversed(value) if isinstance(item, str) and item.strip()), None)
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    return normalized[:100] or None


def normalize_merchant_key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()[:200]


def load_user_merchant_rules(db: Session, user_id: int, merchant_values: list[str]) -> dict[str, str]:
    keys = {normalize_merchant_key(value) for value in merchant_values}
    keys.discard("")
    if not keys:
        return {}
    rows = db.query(MerchantCategoryRule).filter(
        MerchantCategoryRule.user_id == user_id,
        MerchantCategoryRule.merchant_key.in_(keys),
    ).all()
    return {row.merchant_key: row.category for row in rows}
