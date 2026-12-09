"""Creates the first Super Administrator from CROSSSIGHT_BOOTSTRAP_ADMIN_EMAIL and
CROSSSIGHT_BOOTSTRAP_ADMIN_PASSWORD, only while no Super Administrator exists. It never
changes an existing account, so the variables can stay set (or be removed after first use)."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AuditLog, Tenant, User
from .passwords import hash_password
from .rbac import Role

log = logging.getLogger(__name__)


def bootstrap_super_admin(db: Session) -> User | None:
    s = get_settings()
    if db.scalar(select(User.id).where(User.role == Role.SUPER_ADMIN).limit(1)):
        return None
    email = s.bootstrap_admin_email.strip().lower()
    if not email or not s.bootstrap_admin_password:
        log.warning(
            "No Super Administrator exists. Set CROSSSIGHT_BOOTSTRAP_ADMIN_EMAIL and "
            "CROSSSIGHT_BOOTSTRAP_ADMIN_PASSWORD on the API service and restart it to create one."
        )
        return None
    if len(s.bootstrap_admin_password) < s.password_min_length:
        log.error("CROSSSIGHT_BOOTSTRAP_ADMIN_PASSWORD must be at least %d characters; no admin created.",
                  s.password_min_length)
        return None
    if db.scalar(select(User.id).where(User.email == email)):
        log.error("A user with e-mail %s exists but is not a Super Administrator; no admin created.", email)
        return None
    tenant = db.scalar(select(Tenant).where(Tenant.slug == "default"))
    if tenant is None:
        tenant = Tenant(name="Default", slug="default")
        db.add(tenant)
        db.flush()
    user = User(tenant_id=tenant.id, email=email, full_name="", role=Role.SUPER_ADMIN,
                password_hash=hash_password(s.bootstrap_admin_password))
    db.add(user)
    db.flush()
    db.add(AuditLog(tenant_id=tenant.id, action="user.bootstrap_super_admin", target_type="user",
                    target_id=str(user.id), details={"email": email}, outcome="success"))
    db.commit()
    log.info("Created Super Administrator %s.", email)
    return user
