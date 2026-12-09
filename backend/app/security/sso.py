"""Per-tenant single sign-on: provider lookup by e-mail domain, and group-to-role mapping.

Role mapping rules (applied at every SSO sign-in when the tenant has a mapping):
  * the user's groups come from the configured ID-token claim (Okta: a "groups" claim added to the
    app; Entra ID: "groups" with group object ids, or "roles" for app roles);
  * the most privileged mapped role wins; Super Administrator can never be granted through SSO and
    Super Administrator accounts are never changed by it;
  * no mapped group means sign-in is refused, so removing someone from the groups in Okta or Entra
    removes their access here on their next sign-in;
  * when the role changes, earlier sessions are revoked.
With an empty mapping, roles are managed in CrossSight only."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Tenant, TenantSSO
from .crypto import decrypt
from .oidc import Provider
from .rbac import Role

ASSIGNABLE_ROLES = [r.value for r in Role if r != Role.SUPER_ADMIN]  # most privileged first

DEFAULT_SCOPES = {
    "okta": "openid email profile groups",
    "entra": "openid email profile",
    "oidc": "openid email profile",
}


def redirect_uri(request: Request | None) -> str:
    configured = get_settings().oidc_redirect_uri
    if configured or request is None:
        return configured
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.url.netloc
    return f"{proto}://{host}/api/auth/oidc/callback"


def provider_for(cfg: TenantSSO, request: Request | None) -> Provider:
    return Provider(str(cfg.id), cfg.issuer, cfg.client_id, decrypt(cfg.client_secret_ciphertext), cfg.scopes,
                    redirect_uri(request))


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower() if "@" in email else ""


def find_by_email(db: Session, email: str) -> TenantSSO | None:
    domain = domain_of(email)
    if not domain:
        return None
    for cfg in db.scalars(select(TenantSSO).join(Tenant, Tenant.id == TenantSSO.tenant_id)
                          .where(TenantSSO.enabled.is_(True), Tenant.is_active.is_(True))):
        if domain in (cfg.email_domains or []):
            return cfg
    return None


def find_by_slug(db: Session, slug: str) -> TenantSSO | None:
    return db.scalar(select(TenantSSO).join(Tenant, Tenant.id == TenantSSO.tenant_id)
                     .where(Tenant.slug == slug.strip().lower(), TenantSSO.enabled.is_(True), Tenant.is_active.is_(True)))


def sso_only_for(db: Session, tenant_id: Any) -> bool:
    cfg = db.scalar(select(TenantSSO).where(TenantSSO.tenant_id == tenant_id))
    return bool(cfg and cfg.enabled and cfg.sso_only)


def mapped_role(mapping: dict[str, str], groups: list[str]) -> str | None:
    """The most privileged role any of `groups` maps to. Group names compare case-insensitively."""
    lowered = {k.strip().lower(): v for k, v in (mapping or {}).items()}
    roles = {lowered[g.strip().lower()] for g in groups if g.strip().lower() in lowered}
    for r in ASSIGNABLE_ROLES:
        if r in roles:
            return r
    return None
