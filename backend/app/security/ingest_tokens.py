"""Ingestion tokens: the credential an ETL server uses to push failure logs.

A token is 32 random bytes (`cs_ing_` + 43 URL-safe characters). Only its SHA-256 hash is stored:
the token has far more entropy than a password, so a fast hash is enough and lets every request
be checked with one indexed lookup. The token is shown once, at creation. Revoked tokens, tokens
of a suspended tenant and unknown tokens are all answered with the same 401."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import IngestionJob, IngestionToken, Tenant
from .audit import record_now

PREFIX = "cs_ing_"


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def display_prefix(token: str) -> str:
    return token[: len(PREFIX) + 6]


@dataclass
class IngestContext:
    token: IngestionToken
    tenant_id: uuid.UUID
    request: Request | None = None


def _read_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    return (request.headers.get("x-crosssight-token") or "").strip()


def ingest_context(request: Request, db: Session = Depends(get_db)) -> IngestContext:
    raw = _read_token(request)
    unauthorized = HTTPException(401, "Missing, unknown or revoked ingestion token.", headers={"WWW-Authenticate": "Bearer"})
    if not raw.startswith(PREFIX) or len(raw) > 200:
        record_now("ingest.auth_failed", outcome="denied", details={"reason": "malformed"}, request=request)
        raise unauthorized
    token = db.scalar(select(IngestionToken).where(IngestionToken.token_hash == hash_token(raw)))
    tenant = db.get(Tenant, token.tenant_id) if token else None
    if token is None or token.revoked_at is not None or tenant is None or not tenant.is_active:
        reason = "unknown" if token is None else ("revoked" if token.revoked_at else "tenant_inactive")
        record_now("ingest.auth_failed", tenant_id=token.tenant_id if token else None, outcome="denied",
                   target_type="ingestion_token", target_id=token.id if token else None,
                   details={"reason": reason, "prefix": display_prefix(raw)}, request=request)
        raise unauthorized

    limit = get_settings().ingest_rate_per_minute
    since = datetime.now(timezone.utc) - timedelta(minutes=1)
    recent = db.scalar(select(func.count()).select_from(IngestionJob).where(
        IngestionJob.token_id == token.id, IngestionJob.created_at >= since)) or 0
    if limit > 0 and recent >= limit:
        record_now("ingest.rate_limited", tenant_id=token.tenant_id, outcome="denied", target_type="ingestion_token",
                   target_id=token.id, details={"limit_per_minute": limit}, request=request)
        raise HTTPException(429, f"More than {limit} logs per minute from this token; slow down.", headers={"Retry-After": "60"})

    token.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return IngestContext(token=token, tenant_id=token.tenant_id, request=request)
