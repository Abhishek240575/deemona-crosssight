"""Tenant and user administration."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Tenant, User
from ..schemas import PasswordSetIn, TenantIn, TenantOut, TenantPatch, UserIn, UserOut, UserPatch
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.passwords import hash_password
from ..security.rbac import Perm, Role
from .auth import check_password_policy

router = APIRouter(prefix="/api/admin", tags=["administration"])


# --- Tenants (Super Administrator only) -------------------------------------------------------

@router.get("/tenants", response_model=list[TenantOut])
def list_tenants(ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    return [TenantOut.model_validate(t) for t in db.scalars(select(Tenant).order_by(Tenant.name))]


@router.post("/tenants", response_model=TenantOut, status_code=201)
def create_tenant(body: TenantIn, ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    if db.scalar(select(Tenant.id).where(Tenant.slug == body.slug)):
        raise HTTPException(409, "A tenant with this short name already exists.")
    t = Tenant(name=body.name, slug=body.slug)
    db.add(t)
    db.flush()
    audit.record(db, ctx, "tenant.create", target_type="tenant", target_id=t.id, details={"name": t.name, "slug": t.slug})
    db.commit()
    return TenantOut.model_validate(t)


@router.patch("/tenants/{tenant_id}", response_model=TenantOut)
def update_tenant(tenant_id: uuid.UUID, body: TenantPatch, ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)),
                  db: Session = Depends(get_db)):
    t = db.get(Tenant, tenant_id)
    if t is None:
        raise HTTPException(404, "Tenant not found.")
    changes = body.model_dump(exclude_none=True)
    if changes.get("is_active") is False and t.id == ctx.user.tenant_id:
        raise HTTPException(422, "You cannot suspend your own tenant.")
    for k, v in changes.items():
        setattr(t, k, v)
    audit.record(db, ctx, "tenant.update", target_type="tenant", target_id=t.id, details=changes)
    db.commit()
    return TenantOut.model_validate(t)


# --- Users (scoped to the tenant the request acts in) -----------------------------------------

def _user_in_tenant(db: Session, ctx: AuthContext, user_id: uuid.UUID) -> User:
    u = db.get(User, user_id)
    if u is None or u.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found.")
    if u.role == Role.SUPER_ADMIN and ctx.role != Role.SUPER_ADMIN:
        raise HTTPException(403, "Only a Super Administrator can change a Super Administrator.")
    return u


@router.get("/users", response_model=list[UserOut])
def list_users(ctx: AuthContext = Depends(require(Perm.USERS_READ)), db: Session = Depends(get_db)):
    rows = db.scalars(select(User).where(User.tenant_id == ctx.tenant_id).order_by(User.email))
    return [UserOut.from_row(u) for u in rows]


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserIn, ctx: AuthContext = Depends(require(Perm.USERS_MANAGE)), db: Session = Depends(get_db)):
    if body.role == Role.SUPER_ADMIN and ctx.role != Role.SUPER_ADMIN:
        raise HTTPException(403, "Only a Super Administrator can create a Super Administrator.")
    email = str(body.email).strip().lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "A user with this e-mail already exists.")
    if body.password:
        check_password_policy(body.password)
    u = User(tenant_id=ctx.tenant_id, email=email, full_name=body.full_name, role=body.role,
             password_hash=hash_password(body.password) if body.password else None)
    db.add(u)
    db.flush()
    audit.record(db, ctx, "user.create", target_type="user", target_id=u.id,
                 details={"email": email, "role": body.role, "password_set": bool(body.password)})
    db.commit()
    return UserOut.from_row(u)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: uuid.UUID, body: UserPatch, ctx: AuthContext = Depends(require(Perm.USERS_MANAGE)),
                db: Session = Depends(get_db)):
    u = _user_in_tenant(db, ctx, user_id)
    changes = body.model_dump(exclude_none=True)
    if u.id == ctx.user.id and ("role" in changes and changes["role"] != u.role or changes.get("is_active") is False):
        raise HTTPException(422, "You cannot change your own role or deactivate yourself.")
    if changes.get("role") == Role.SUPER_ADMIN and ctx.role != Role.SUPER_ADMIN:
        raise HTTPException(403, "Only a Super Administrator can grant that role.")
    before = {k: getattr(u, k) for k in changes}
    for k, v in changes.items():
        setattr(u, k, v)
    if ("role" in changes and before["role"] != u.role) or ("is_active" in changes and not u.is_active):
        u.token_version += 1  # takes effect on the user's next request
    audit.record(db, ctx, "user.update", target_type="user", target_id=u.id,
                 details={"email": u.email, "before": before, "after": changes})
    db.commit()
    return UserOut.from_row(u)


@router.post("/users/{user_id}/password", status_code=204)
def set_user_password(user_id: uuid.UUID, body: PasswordSetIn, ctx: AuthContext = Depends(require(Perm.USERS_MANAGE)),
                      db: Session = Depends(get_db)):
    u = _user_in_tenant(db, ctx, user_id)
    check_password_policy(body.password)
    u.password_hash = hash_password(body.password)
    u.token_version += 1
    u.failed_login_count = 0
    u.locked_until = None
    audit.record(db, ctx, "user.password_reset", target_type="user", target_id=u.id, details={"email": u.email})
    db.commit()
