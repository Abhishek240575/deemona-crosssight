"""Self-registration.

Anyone can ask for an account from the sign-in page. The request never becomes a user by
itself: it has no tenant, no role and cannot sign in until a Super Administrator approves it
and chooses where the person belongs. That keeps strangers away from every tenant's data and
from spending the platform's Claude budget.

Abuse controls: the reply is the same whether or not the e-mail address is already known (no
account enumeration), every attempt is audit-logged, attempts are limited per address and in
total per hour (counted from the audit log, so the limits hold across restarts), and new
requests stop being accepted while too many wait for a decision."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import AuditLog, RegistrationRequest, Tenant, User
from ..schemas import RegisterIn, RegisterOut, RegistrationApproveIn, RegistrationOut, RegistrationRejectIn
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.password_policy import password_problems, policy_message
from ..security.passwords import hash_password
from ..security.rbac import Perm

router = APIRouter(tags=["registration"])

RECEIVED = ("Thank you. If this e-mail address can be registered, your request is now waiting for an "
            "administrator. You can sign in with this e-mail and password once it is approved.")


def _attempts_since(db: Session, since: datetime, ip: str | None = None) -> int:
    stmt = select(func.count()).select_from(AuditLog).where(AuditLog.action == "auth.register",
                                                            AuditLog.created_at >= since)
    if ip is not None:
        stmt = stmt.where(AuditLog.ip == ip)
    return db.scalar(stmt) or 0


@router.post("/api/auth/register", response_model=RegisterOut, status_code=202)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    if not (s.self_registration_enabled and s.local_login_enabled):
        raise HTTPException(404, "Self-registration is turned off. Ask your administrator for an account.")
    email = str(body.email).strip().lower()
    ip = audit.client_ip(request)

    def log(outcome: str, reason: str | None = None, **extra) -> None:
        audit.record_now("auth.register", actor_email=email, outcome=outcome,
                         details={**({"reason": reason} if reason else {}), **extra}, request=request)

    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    if (ip and _attempts_since(db, hour_ago, ip) >= s.registration_per_ip_per_hour) or \
            _attempts_since(db, hour_ago) >= s.registration_per_hour:
        log("denied", "rate_limited")
        raise HTTPException(429, "Too many registration attempts. Please try again in an hour.")
    pending = db.scalar(select(func.count()).select_from(RegistrationRequest)
                        .where(RegistrationRequest.status == "pending")) or 0
    if pending >= s.registration_max_pending:
        log("denied", "too_many_pending")
        raise HTTPException(503, "New registrations are paused for now. Please try again later.")

    problems = password_problems(body.password)
    if problems:
        log("failure", "weak_password")
        raise HTTPException(422, policy_message(problems))
    if body.password != body.confirm_password:
        log("failure", "password_mismatch")
        raise HTTPException(422, "The two passwords do not match.")

    # Hash before looking anything up so a known address answers no faster than a new one.
    password_hash = hash_password(body.password)
    if db.scalar(select(User.id).where(User.email == email)):
        log("denied", "email_registered")
        return RegisterOut(message=RECEIVED)
    if db.scalar(select(RegistrationRequest.id).where(RegistrationRequest.email == email,
                                                      RegistrationRequest.status == "pending")):
        log("denied", "already_pending")
        return RegisterOut(message=RECEIVED)

    reg = RegistrationRequest(email=email, full_name=body.full_name.strip(), organisation=body.organisation.strip(),
                              password_hash=password_hash, ip=ip,
                              user_agent=(request.headers.get("user-agent") or "")[:400] or None)
    db.add(reg)
    try:
        db.commit()
    except IntegrityError:  # the same address registered at the same moment
        db.rollback()
        log("denied", "already_pending")
        return RegisterOut(message=RECEIVED)
    audit.record_now("auth.register", actor_email=email, target_type="registration", target_id=reg.id,
                     details={"organisation": reg.organisation}, request=request)
    return RegisterOut(message=RECEIVED)


# --- Review (Super Administrator) -------------------------------------------------------------

def _audit(db: Session, ctx: AuthContext, tenant_id: uuid.UUID | None, action: str, target_type: str,
           target_id, details: dict) -> None:
    """Like audit.record, but filed under the tenant the decision concerns rather than the tenant
    the administrator happens to be acting in."""
    db.add(AuditLog(tenant_id=tenant_id, actor_user_id=ctx.user.id, actor_email=ctx.user.email, action=action,
                    outcome="success", target_type=target_type, target_id=str(target_id), details=details,
                    ip=audit.client_ip(ctx.request),
                    user_agent=(ctx.request.headers.get("user-agent") or "")[:400] if ctx.request else None))


def _pending(db: Session, reg_id: uuid.UUID) -> RegistrationRequest:
    reg = db.get(RegistrationRequest, reg_id)
    if reg is None:
        raise HTTPException(404, "Registration request not found.")
    if reg.status != "pending":
        raise HTTPException(409, f"This request was already {reg.status}.")
    return reg


@router.get("/api/admin/registrations", response_model=list[RegistrationOut])
def list_registrations(status: str = "pending", ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)),
                       db: Session = Depends(get_db)):
    stmt = select(RegistrationRequest)
    if status != "all":
        stmt = stmt.where(RegistrationRequest.status == status)
    rows = db.scalars(stmt.order_by(RegistrationRequest.created_at.desc()).limit(200))
    return [RegistrationOut.model_validate(r) for r in rows]


@router.post("/api/admin/registrations/{reg_id}/approve", response_model=RegistrationOut)
def approve_registration(reg_id: uuid.UUID, body: RegistrationApproveIn,
                         ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    reg = _pending(db, reg_id)
    if db.scalar(select(User.id).where(User.email == reg.email)):
        raise HTTPException(409, "A user with this e-mail already exists. Reject this request instead.")
    if body.new_tenant is not None:
        if db.scalar(select(Tenant.id).where(Tenant.slug == body.new_tenant.slug)):
            raise HTTPException(409, "A tenant with this short name already exists.")
        tenant = Tenant(name=body.new_tenant.name, slug=body.new_tenant.slug)
        db.add(tenant)
        db.flush()
        _audit(db, ctx, tenant.id, "tenant.create", "tenant", tenant.id,
               {"name": tenant.name, "slug": tenant.slug, "via": "registration"})
    else:
        tenant = db.get(Tenant, body.tenant_id)
        if tenant is None:
            raise HTTPException(404, "Tenant not found.")
    user = User(tenant_id=tenant.id, email=reg.email, full_name=reg.full_name, role=body.role,
                password_hash=reg.password_hash)
    db.add(user)
    db.flush()
    reg.status = "approved"
    reg.decided_at = datetime.now(timezone.utc)
    reg.decided_by_email = ctx.user.email
    reg.tenant_id = tenant.id
    reg.user_id = user.id
    # Filed under the new user's tenant, so its own administrators can see who joined and how.
    _audit(db, ctx, tenant.id, "registration.approve", "registration", reg.id,
           {"email": reg.email, "tenant": tenant.slug, "role": body.role})
    _audit(db, ctx, tenant.id, "user.create", "user", user.id,
           {"email": reg.email, "role": body.role, "via": "self_registration", "password_set": True})
    db.commit()
    return RegistrationOut.model_validate(reg)


@router.post("/api/admin/registrations/{reg_id}/reject", response_model=RegistrationOut)
def reject_registration(reg_id: uuid.UUID, body: RegistrationRejectIn,
                        ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    reg = _pending(db, reg_id)
    reg.status = "rejected"
    reg.decided_at = datetime.now(timezone.utc)
    reg.decided_by_email = ctx.user.email
    reg.decision_note = body.note.strip()
    _audit(db, ctx, None, "registration.reject", "registration", reg.id, {"email": reg.email})
    db.commit()
    return RegistrationOut.model_validate(reg)

