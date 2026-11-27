import importlib

from app.services.merchant_category_service import normalize_merchant_key, normalize_provider_category
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.extensions import Base
from app.models.merchant_category_rule import MerchantCategoryRule
from app.models.user import User
from app.services.merchant_category_service import load_user_merchant_rules


def test_merchant_key_normalization_is_stable_and_bounded():
    assert normalize_merchant_key("  Café & Market #102  ") == "caf market 102"
    assert normalize_merchant_key(None) == ""
    assert len(normalize_merchant_key("M" * 300)) == 200


def test_provider_categories_are_safely_extracted_from_common_shapes():
    assert normalize_provider_category(["Food and Drink", "Restaurants"]) == "Restaurants"
    assert normalize_provider_category({"primary": "FOOD_AND_DRINK", "detailed": "RESTAURANT"}) == "RESTAURANT"
    assert normalize_provider_category({"unexpected": "unknown"}) is None


def test_merchant_rules_are_scoped_to_the_user():
    for module in (
        "app.models.country", "app.models.continent", "app.models.language",
        "app.models.task", "app.models.bank_connection", "app.models.bank_account",
        "app.models.activity", "app.models.activity_log", "app.models.bank_provider",
        "app.models.bank_transaction", "app.models.blacklist", "app.models.session",
        "app.models.messages", "app.models.insight", "app.models.finance",
        "app.models.integration_outbox", "app.models.ai_memory",
    ):
        importlib.import_module(module)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__, MerchantCategoryRule.__table__])
    with Session(engine) as db:
        first = User(username="first", email="first@example.com", password_hash="hash")
        second = User(username="second", email="second@example.com", password_hash="hash")
        db.add_all([first, second])
        db.flush()
        db.add(MerchantCategoryRule(
            user_id=first.id,
            merchant_key="uber trip",
            merchant_name="Uber Trip",
            category="Transport",
        ))
        db.commit()

        assert load_user_merchant_rules(db, first.id, ["UBER-TRIP"]) == {"uber trip": "Transport"}
        assert load_user_merchant_rules(db, second.id, ["UBER-TRIP"]) == {}

