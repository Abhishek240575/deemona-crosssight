"""Audit trail. `record` adds a row to the caller's transaction, so the audit entry commits
or rolls back together with the change it describes. `record_now` commits on its own session
(for denied requests and failed logins, where there is no change to commit with)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from ..models import AuditLog

log = logging.getLogger(__name__)


def client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else None


def _row(
    action: str,
    *,
    tenant_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    actor_email: str | None,
    outcome: str,
    target_type: str | None,
    target_id: Any,
    details: dict[str, Any] | None,
    request: Request | None,
) -> AuditLog:
    return AuditLog(
        tenant_id=tenant_id,
        actor_user_id=actor_id,
        actor_email=actor_email,
        action=action,
        outcome=outcome,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=details or {},
        ip=client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:400] if request else None,
    )


def record(db: Session, ctx: Any, action: str, *, target_type: str | None = None, target_id: Any = None,
           details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    """Audit an action taken by the signed-in user `ctx` (an AuthContext) in its tenant."""
    db.add(
        _row(
            action, tenant_id=ctx.tenant_id, actor_id=ctx.user.id, actor_email=ctx.user.email, outcome=outcome,
            target_type=target_type, target_id=target_id, details=details, request=ctx.request,
        )
    )


def record_now(action: str, *, tenant_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None,
               actor_email: str | None = None, outcome: str = "success", target_type: str | None = None,
               target_id: Any = None, details: dict[str, Any] | None = None, request: Request | None = None) -> None:
    from ..db import session_factory

    try:
        with session_factory()() as db:
            db.add(
                _row(
                    action, tenant_id=tenant_id, actor_id=actor_id, actor_email=actor_email, outcome=outcome,
                    target_type=target_type, target_id=target_id, details=details, request=request,
                )
            )
            db.commit()
    except Exception:  # auditing must never turn a 401/403 into a 500
        log.exception("Could not write audit entry %s", action)


def record_as(db: Session, action: str, *, tenant_id: uuid.UUID | None, actor: str, request: Request | None = None,
              target_type: str | None = None, target_id: Any = None, details: dict[str, Any] | None = None,
              outcome: str = "success") -> None:
    """Audit an action taken by a non-user actor, such as an ingestion token ("token:<name>"), in the
    caller's transaction."""
    db.add(_row(action, tenant_id=tenant_id, actor_id=None, actor_email=actor[:320], outcome=outcome,
                target_type=target_type, target_id=target_id, details=details, request=request))
