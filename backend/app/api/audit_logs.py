from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import AuditLog
from ..schemas import AuditList, AuditOut
from ..security.deps import AuthContext, require
from ..security.rbac import Perm

router = APIRouter(prefix="/api/audit-logs", tags=["audit"])


@router.get("", response_model=AuditList)
def list_audit_logs(
    action: str | None = None,
    actor: str | None = None,
    outcome: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    all_tenants: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    ctx: AuthContext = Depends(require(Perm.AUDIT_READ)),
    db: Session = Depends(get_db),
):
    stmt = select(AuditLog)
    # Platform-level entries (tenant_id NULL, e.g. sign-ins with unknown e-mails) and other
    # tenants' entries are visible to Super Administrators only, on request.
    if not (all_tenants and ctx.can(Perm.TENANTS_MANAGE)):
        stmt = stmt.where(AuditLog.tenant_id == ctx.tenant_id)
    if action:
        stmt = stmt.where(AuditLog.action.startswith(action))
    if actor:
        stmt = stmt.where(AuditLog.actor_email.ilike(f"%{actor}%"))
    if outcome:
        stmt = stmt.where(AuditLog.outcome == outcome)
    if since:
        stmt = stmt.where(AuditLog.created_at >= since)
    if until:
        stmt = stmt.where(AuditLog.created_at < until)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(offset))
    return AuditList(items=[AuditOut.model_validate(r) for r in rows], total=total)
