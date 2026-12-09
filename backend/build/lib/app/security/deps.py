"""Request authentication and tenant context.

Every API route except health and sign-in depends on `require(<permission>)`, which
  * reads the bearer token and loads the user (inactive users and stale tokens are rejected),
  * fixes the tenant the request acts in: the user's own tenant; a Super Administrator may
    pick another with the X-Tenant-Id header,
  * checks the permission, auditing refusals.
Routes then filter every query by `ctx.tenant_id`."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Tenant, User
from .audit import record_now
from .rbac import PERMISSIONS, Perm, Role
from .tokens import decode_access_token


@dataclass
class AuthContext:
    user: User
    tenant_id: uuid.UUID
    request: Request | None = None
    permissions: frozenset[Perm] = field(default_factory=frozenset)

    @property
    def role(self) -> str:
        return self.user.role

    def can(self, perm: Perm) -> bool:
        return perm in self.permissions


def _unauthorized(detail: str = "Sign in to continue.") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def current_context(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized()
    claims = decode_access_token(token)
    if not claims:
        raise _unauthorized("Your session has expired. Sign in again.")
    try:
        user = db.get(User, uuid.UUID(claims["sub"]))
    except ValueError:
        user = None
    if user is None or not user.is_active or claims.get("tv") != user.token_version:
        raise _unauthorized("Your session is no longer valid. Sign in again.")

    tenant_id = user.tenant_id
    requested = request.headers.get("x-tenant-id")
    if requested and requested != str(user.tenant_id):
        if user.role != Role.SUPER_ADMIN:
            record_now("tenant.cross_access_denied", tenant_id=user.tenant_id, actor_id=user.id,
                       actor_email=user.email, outcome="denied", target_type="tenant", target_id=requested,
                       request=request)
            raise HTTPException(403, "You can only work in your own tenant.")
        try:
            tenant = db.get(Tenant, uuid.UUID(requested))
        except ValueError:
            tenant = None
        if tenant is None:
            raise HTTPException(404, "Tenant not found.")
        tenant_id = tenant.id
    elif not user.tenant.is_active and user.role != Role.SUPER_ADMIN:
        raise HTTPException(403, "Your organisation's access is suspended.")

    return AuthContext(user=user, tenant_id=tenant_id, request=request, permissions=PERMISSIONS[Role(user.role)])


def require(perm: Perm):
    def dependency(ctx: AuthContext = Depends(current_context)) -> AuthContext:
        if not ctx.can(perm):
            record_now("permission.denied", tenant_id=ctx.tenant_id, actor_id=ctx.user.id,
                       actor_email=ctx.user.email, outcome="denied",
                       details={"permission": perm.value, "path": ctx.request.url.path if ctx.request else None,
                                "method": ctx.request.method if ctx.request else None},
                       request=ctx.request)
            raise HTTPException(403, "Your role does not allow this action.")
        return ctx

    return dependency
