import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text

from app.config import settings
from app.utils.field_encryption import (
    ENCRYPTED_PREFIX,
    EncryptedBankToken,
    bank_token_hash,
    decrypt_bank_token,
)


def test_bank_token_is_encrypted_and_has_stable_keyed_lookup(monkeypatch):
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    token_type = EncryptedBankToken()

    stored_a = token_type.process_bind_param("mono-account-id", None)
    stored_b = token_type.process_bind_param("mono-account-id", None)

    assert stored_a.startswith(ENCRYPTED_PREFIX)
    assert stored_a != stored_b
    assert token_type.process_result_value(stored_a, None) == "mono-account-id"
    assert bank_token_hash("mono-account-id") == bank_token_hash("mono-account-id")
    assert bank_token_hash("mono-account-id") != bank_token_hash("another-account")


def test_encrypted_tokens_fail_closed_when_key_is_missing(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", key)
    encrypted = EncryptedBankToken().process_bind_param("mono-account-id", None)
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", None)

    with pytest.raises(RuntimeError, match="required"):
        decrypt_bank_token(encrypted)


def test_wrong_key_cannot_read_encrypted_bank_token(monkeypatch):
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    encrypted = EncryptedBankToken().process_bind_param("mono-account-id", None)
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

    with pytest.raises(RuntimeError, match="invalid"):
        decrypt_bank_token(encrypted)


def test_legacy_bank_tokens_are_backfilled_once(monkeypatch):
    import app.extensions as extensions

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "BANK_TOKEN_ENCRYPTION_KEY", key)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE bank_connections (id INTEGER PRIMARY KEY, access_token VARCHAR(500), "
            "token_encrypted BOOLEAN NOT NULL DEFAULT false, access_token_hash VARCHAR(64))"
        ))
        connection.execute(text(
            "INSERT INTO bank_connections (id, access_token) VALUES (1, 'legacy-token')"
        ))

    monkeypatch.setattr(extensions, "engine", engine)
    extensions.encrypt_legacy_bank_tokens()

    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT access_token, token_encrypted, access_token_hash FROM bank_connections WHERE id = 1"
        )).one()
    assert row.access_token.startswith(ENCRYPTED_PREFIX)
    assert bool(row.token_encrypted)
    assert row.access_token_hash == bank_token_hash("legacy-token")
    engine.dispose()
