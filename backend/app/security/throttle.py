"""A ceiling on requests per minute, so one account or address can't keep the API busy. Signed-in people are counted each,
everyone else by address. Counted in this process: with several API instances, each has its own count. Sign-in, registration,
password reset and ingestion tokens have stricter limits of their own; the ingestion endpoint isn't counted here."""

from __future__ import annotations

import time

from fastapi import HTTPException, Request

from ..config import get_settings
from .audit import client_ip
from .tokens import decode_access_token

_counts: dict[str, int] = {}
_minute = 0


async def limit(request: Request) -> None:
    global _minute
    allowed = get_settings().api_rate_per_minute
    path = request.url.path
    if allowed <= 0 or path == "/api/health" or path.startswith("/api/ingest/v1/"):
        return
    now = time.time()
    if int(now // 60) != _minute:
        _minute = int(now // 60)
        _counts.clear()
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    claims = decode_access_token(token) if scheme.lower() == "bearer" and token else None
    who = f"user {claims['sub']}" if claims else f"address {client_ip(request)}"
    _counts[who] = _counts.get(who, 0) + 1
    if _counts[who] > allowed:
        raise HTTPException(429, "Too many requests. Wait a minute and try again.", headers={"Retry-After": str(60 - int(now % 60))})
