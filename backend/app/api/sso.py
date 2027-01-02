"""Tenant single sign-on settings (Okta, Microsoft Entra ID, other OpenID Connect providers).
The client secret is write-only and stored encrypted. Every change is audited without secrets."""

from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import TenantSSO
from ..security import audit, oidc, sso
from ..security.crypto import EncryptionUnavailable, encrypt
from ..security.deps import AuthContext, require
from ..security.rbac import Perm

router = APIRouter(prefix="/api/admin/sso", tags=["administration"])

_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_ENTRA_MULTI = ("/common", "/organizations", "/consumers")


class SSOIn(BaseModel):
    provider: Literal["okta", "entra", "oidc"]
    display_name: str = Field("", max_length=100)
    issuer: str = Field(min_length=8, max_length=500)
    client_id: str = Field(min_length=1, max_length=300)
    client_secret: str | None = Field(None, max_length=2000)  # omit to keep the stored one
    scopes: str | None = Field(None, max_length=300)
    email_domains: list[str] = Field(min_length=1, max_length=20)
    groups_claim: str = Field("groups", min_length=1, max_length=100)
    role_mapping: dict[str, Literal["tenant_admin", "data_engineering_analyst", "etl_operations_operator", "change_approver", "read_only_auditor"]] = Field(
        default_factory=dict, max_length=50)
    auto_provision: bool = False
    sso_only: bool = False
    enabled: bool = True

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith("https://"):
            raise ValueError("The issuer must be an https:// URL.")
        return v

    @field_validator("email_domains")
    @classmethod
    def _domains(cls, v: list[str]) -> list[str]:
        out = []
        for d in v:
            d = d.strip().lower().lstrip("@")
            if not _DOMAIN.match(d):
                raise ValueError(f"{d!r} is not a domain name.")
            if d not in out:
                out.append(d)
        return out

    @field_validator("role_mapping")
    @classmethod
    def _mapping(cls, v: dict[str, str]) -> dict[str, str]:
        out = {k.strip(): r for k, r in v.items() if k.strip()}
        if len({k.lower() for k in out}) != len(out):
            raise ValueError("The same group is mapped twice.")
        return out


def _out(cfg: TenantSSO | None, request: Request) -> dict:
    callback = sso.redirect_uri(request)
    if cfg is None:
        return {"configured": False, "redirect_uri": callback}
    return {
        "configured": True, "provider": cfg.provider, "display_name": cfg.display_name, "issuer": cfg.issuer,
        "client_id": cfg.client_id, "client_secret_set": bool(cfg.client_secret_ciphertext), "scopes": cfg.scopes,
        "email_domains": cfg.email_domains, "groups_claim": cfg.groups_claim, "role_mapping": cfg.role_mapping,
        "auto_provision": cfg.auto_provision, "sso_only": cfg.sso_only, "enabled": cfg.enabled,
        "updated_at": cfg.updated_at, "redirect_uri": callback,
    }


def _current(db: Session, ctx: AuthContext) -> TenantSSO | None:
    return db.scalar(select(TenantSSO).where(TenantSSO.tenant_id == ctx.tenant_id))


@router.get("")
def get_sso(request: Request, ctx: AuthContext = Depends(require(Perm.SSO_MANAGE)), db: Session = Depends(get_db)):
    return _out(_current(db, ctx), request)


@router.put("")
def put_sso(body: SSOIn, request: Request, ctx: AuthContext = Depends(require(Perm.SSO_MANAGE)),
            db: Session = Depends(get_db)):
    if body.provider == "entra" and (any(m in body.issuer.lower() for m in _ENTRA_MULTI)
                                     or not body.issuer.lower().startswith("https://login.microsoftonline.com/")):
        raise HTTPException(422, "Use your directory's own issuer: https://login.microsoftonline.com/<tenant id>/v2.0 "
                                 "(not /common or /organizations).")
    for other in db.scalars(select(TenantSSO).where(TenantSSO.tenant_id != ctx.tenant_id)):
        clash = set(other.email_domains or []) & set(body.email_domains)
        if clash:
            raise HTTPException(409, f"{', '.join(sorted(clash))} is already used by another organisation's single sign-on.")
    cfg = _current(db, ctx)
    if cfg is None and not body.client_secret:
        raise HTTPException(422, "Enter the client secret.")
    try:
        secret = encrypt(body.client_secret) if body.client_secret else None
    except EncryptionUnavailable as exc:
        raise HTTPException(422, str(exc)) from exc

    before = _out(cfg, request) if cfg else {}
    if cfg is None:
        cfg = TenantSSO(tenant_id=ctx.tenant_id)
        db.add(cfg)
    cfg.provider = body.provider
    cfg.display_name = body.display_name.strip() or {"okta": "Sign in with Okta", "entra": "Sign in with Microsoft"}.get(
        body.provider, "Single sign-on")
    cfg.issuer = body.issuer
    cfg.client_id = body.client_id.strip()
    if secret:
        cfg.client_secret_ciphertext = secret
    cfg.scopes = (body.scopes or "").strip() or sso.DEFAULT_SCOPES[body.provider]
    cfg.email_domains = body.email_domains
    cfg.groups_claim = body.groups_claim.strip()
    cfg.role_mapping = body.role_mapping
    cfg.auto_provision = body.auto_provision
    cfg.sso_only = body.sso_only
    cfg.enabled = body.enabled
    db.flush()
    after = _out(cfg, request)
    changes = {k: {"from": before.get(k), "to": after[k]} for k in after
               if k not in ("updated_at", "client_secret_set", "redirect_uri") and before.get(k) != after[k]}
    if secret:
        changes["client_secret"] = "replaced" if before else "set"
    audit.record(db, ctx, "sso.configure", target_type="tenant_sso", target_id=cfg.id, details={"changes": changes})
    db.commit()
    db.refresh(cfg)
    return _out(cfg, request)


@router.delete("", status_code=204)
def delete_sso(ctx: AuthContext = Depends(require(Perm.SSO_MANAGE)), db: Session = Depends(get_db)):
    cfg = _current(db, ctx)
    if cfg is None:
        raise HTTPException(404, "Single sign-on is not configured.")
    audit.record(db, ctx, "sso.delete", target_type="tenant_sso", target_id=cfg.id,
                 details={"provider": cfg.provider, "issuer": cfg.issuer})
    db.delete(cfg)
    db.commit()


@router.post("/test")
def test_sso(request: Request, ctx: AuthContext = Depends(require(Perm.SSO_MANAGE)), db: Session = Depends(get_db)):
    """Checks the issuer's discovery document and that the stored secret can be decrypted. It cannot
    check the client secret itself; only a real sign-in does."""
    cfg = _current(db, ctx)
    if cfg is None:
        raise HTTPException(404, "Single sign-on is not configured.")
    try:
        provider = sso.provider_for(cfg, request)
        doc = oidc.discovery(provider)
        ok, error = True, None
    except (oidc.OIDCError, EncryptionUnavailable) as exc:
        ok, error, doc = False, str(exc), {}
    audit.record(db, ctx, "sso.test", target_type="tenant_sso", target_id=cfg.id, outcome="success" if ok else "failure",
                 details={"error": error} if error else {})
    db.commit()
    return {"ok": ok, "error": error, "issuer": doc.get("issuer"),
            "authorization_endpoint": doc.get("authorization_endpoint")}
