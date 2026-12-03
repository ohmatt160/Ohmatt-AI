from app.config import settings
from app.routes.bank import provider_is_configured


def test_mono_is_not_advertised_until_every_live_path_secret_is_set(monkeypatch):
    monkeypatch.setattr(settings, "MONO_ENABLED", True)
    monkeypatch.setattr(settings, "MONO_SECRET_KEY", "live-secret")
    monkeypatch.setattr(settings, "MONO_PUBLIC_KEY", "live-public")
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", None)
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", "fernet-key")

    assert not provider_is_configured("mono")

    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", "webhook-secret")
    assert provider_is_configured("mono")

    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", None)
    assert not provider_is_configured("mono")


def test_database_provider_config_cannot_override_server_side_mono_secrets(monkeypatch):
    monkeypatch.setattr(settings, "MONO_ENABLED", True)
    monkeypatch.setattr(settings, "MONO_SECRET_KEY", None)
    monkeypatch.setattr(settings, "MONO_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", None)

    assert not provider_is_configured("mono", {
        "secret_key": "must-not-be-used",
        "public_key": "must-not-be-used",
    })
