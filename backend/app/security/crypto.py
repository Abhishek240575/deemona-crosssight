"""Encryption at rest for connector credentials (Fernet: AES-128-CBC + HMAC-SHA256).

CROSSSIGHT_ENCRYPTION_KEY may be any long random string; each comma-separated value is
stretched to a Fernet key with SHA-256. The first key encrypts; all keys decrypt, so a key can
be rotated by putting the new one first and re-saving credentials."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from ..config import get_settings


class EncryptionUnavailable(Exception):
    pass


def _fernet() -> MultiFernet:
    raw = [k.strip() for k in get_settings().encryption_key.split(",") if k.strip()]
    if not raw:
        raise EncryptionUnavailable(
            "Storing credentials needs CROSSSIGHT_ENCRYPTION_KEY to be set on the API service."
        )
    if any(len(k) < 32 for k in raw):
        raise EncryptionUnavailable("CROSSSIGHT_ENCRYPTION_KEY values must be at least 32 characters.")
    return MultiFernet([Fernet(base64.urlsafe_b64encode(hashlib.sha256(k.encode()).digest())) for k in raw])


def encryption_available() -> bool:
    try:
        _fernet()
    except EncryptionUnavailable:
        return False
    return True


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def encrypt_bytes(data: bytes) -> bytes:
    """For stored files. Kept as raw bytes: Fernet's base64 text would take a third more space."""
    return base64.urlsafe_b64decode(_fernet().encrypt(data))


def decrypt_bytes(token: bytes) -> bytes:
    try:
        return _fernet().decrypt(base64.urlsafe_b64encode(token))
    except InvalidToken as exc:
        raise EncryptionUnavailable(
            "This file cannot be decrypted with the current CROSSSIGHT_ENCRYPTION_KEY. "
            "Add the key it was stored with to the end of the comma-separated list."
        ) from exc


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise EncryptionUnavailable(
            "The stored credential cannot be decrypted with the current CROSSSIGHT_ENCRYPTION_KEY; enter it again."
        ) from exc
