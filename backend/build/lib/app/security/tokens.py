"""Signed access tokens (JWT, HS256). A token names the user and the user's token_version;
bumping token_version (deactivation, role or password change) invalidates every token."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import jwt

from ..config import get_settings

log = logging.getLogger(__name__)
ISSUER = "crosssight"


@lru_cache
def _ephemeral_key() -> str:
    log.warning(
        "CROSSSIGHT_SECRET_KEY is not set: using a random key, so every restart signs everyone out."
    )
    return secrets.token_urlsafe(48)


def signing_key() -> str:
    return get_settings().secret_key or _ephemeral_key()


def create_access_token(user_id: uuid.UUID, token_version: int) -> tuple[str, int]:
    minutes = get_settings().access_token_minutes
    now = datetime.now(timezone.utc)
    claims = {
        "iss": ISSUER,
        "sub": str(user_id),
        "tv": token_version,
        "iat": now,
        "exp": now + timedelta(minutes=minutes),
        "typ": "access",
    }
    return jwt.encode(claims, signing_key(), algorithm="HS256"), minutes * 60


def decode_access_token(token: str) -> dict[str, Any] | None:
    try:
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"], issuer=ISSUER, options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        return None
    return claims if claims.get("typ") == "access" else None


def sign_state(data: dict[str, Any], minutes: int = 10) -> str:
    """Short-lived signed blob (used for the SSO round trip)."""
    payload = {**data, "typ": "oidc_state", "exp": datetime.now(timezone.utc) + timedelta(minutes=minutes)}
    return jwt.encode(payload, signing_key(), algorithm="HS256")


def read_state(token: str) -> dict[str, Any] | None:
    try:
        data = jwt.decode(token, signing_key(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return data if data.get("typ") == "oidc_state" else None
