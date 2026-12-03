import base64
import hashlib
import hmac

from sqlalchemy import event
from sqlalchemy.types import String, TypeDecorator
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

ENCRYPTED_PREFIX = "enc:v1:"


def _cipher() -> Fernet | None:
    key = settings.BANK_TOKEN_ENCRYPTION_KEY
    return Fernet(key.encode("ascii")) if key else None


def encrypt_bank_token(value: str | None) -> str | None:
    if value is None or value.startswith(ENCRYPTED_PREFIX):
        return value
    cipher = _cipher()
    if not cipher:
        return value
    return ENCRYPTED_PREFIX + cipher.encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_bank_token(value: str | None) -> str | None:
    if value is None or not value.startswith(ENCRYPTED_PREFIX):
        return value
    cipher = _cipher()
    if not cipher:
        raise RuntimeError("BANK_TOKEN_ENCRYPTION_KEY is required to read encrypted bank credentials")
    try:
        return cipher.decrypt(value[len(ENCRYPTED_PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise RuntimeError("Bank credential encryption key is invalid") from exc


def bank_token_hash(value: str | None) -> str | None:
    if value is None:
        return None
    key = settings.BANK_TOKEN_ENCRYPTION_KEY
    if key:
        digest_key = base64.urlsafe_b64decode(key.encode("ascii"))
    else:
        digest_key = b"ohmatt-development-only"
    return hmac.new(digest_key, value.encode("utf-8"), hashlib.sha256).hexdigest()


class EncryptedBankToken(TypeDecorator):
    impl = String(500)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt_bank_token(value)

    def process_result_value(self, value, dialect):
        return decrypt_bank_token(value)


def attach_bank_token_hash(model) -> None:
    @event.listens_for(model.access_token, "set", retval=False)
    def _set_lookup_hash(target, value, _old_value, _initiator):
        target.access_token_hash = bank_token_hash(value)
        target.token_encrypted = bool(settings.BANK_TOKEN_ENCRYPTION_KEY)
