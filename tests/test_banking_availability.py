from app.services.banking_availability import (
    financial_data_providers_for_country,
    financial_data_supported_country_codes,
    supports_financial_data,
)
from app.config import settings


def test_financial_data_markets_require_a_fully_configured_live_provider(monkeypatch):
    monkeypatch.setattr(settings, "MONO_ENABLED", True)
    monkeypatch.setattr(settings, "MONO_SECRET_KEY", "secret")
    monkeypatch.setattr(settings, "MONO_PUBLIC_KEY", "public")
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", "webhook")
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", "encryption")

    assert financial_data_providers_for_country("ng") == ["mono"]
    assert supports_financial_data("NG")
    assert not supports_financial_data("GH")
    assert financial_data_supported_country_codes() == {"NG"}


def test_incomplete_provider_credentials_do_not_advertise_supported_countries(monkeypatch):
    monkeypatch.setattr(settings, "MONO_ENABLED", True)
    monkeypatch.setattr(settings, "MONO_SECRET_KEY", "secret")
    monkeypatch.setattr(settings, "MONO_PUBLIC_KEY", "public")
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", None)
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", None)

    assert financial_data_supported_country_codes() == set()
