from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import RegistrationRequest, Tenant, TenantSSO, User
from ..schemas import AuthConfigOut, LoginIn, MeOut, PasswordChangeIn, TenantOut, TokenOut, UserOut
from ..security import audit, oidc, sso
from ..security.crypto import EncryptionUnavailable
from ..security.deps import AuthContext, current_context
from ..security.password_policy import password_problems, policy_message
from ..security.passwords import DUMMY_HASH, hash_password, verify_password
from ..security.rbac import PERMISSIONS, ROLE_LABELS, Role
from ..security.tokens import create_access_token, read_state, sign_state
from ..services import email as email_service

router = APIRouter(prefix="/api/auth", tags=["auth"])
_STATE_COOKIE = "cs_oidc"


def check_password_policy(password: str) -> None:
    problems = password_problems(password)
    if problems:
        raise HTTPException(422, policy_message(problems))


def me_for(user: User, tenant: Tenant) -> MeOut:
    role = Role(user.role)
    return MeOut(
        user=UserOut.from_row(user),
        tenant=TenantOut.model_validate(tenant),
        home_tenant_id=user.tenant_id,
        role_label=ROLE_LABELS[role],
        permissions=sorted(p.value for p in PERMISSIONS[role]),
    )


def _issue(db: Session, user: User) -> TokenOut:
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    token, expires = create_access_token(user.id, user.token_version)
    return TokenOut(access_token=token, expires_in=expires, me=me_for(user, user.tenant))


@router.get("/config", response_model=AuthConfigOut)
def auth_config(db: Session = Depends(get_db)):
    s = get_settings()
    tenant_sso = db.scalar(select(TenantSSO.id).where(TenantSSO.enabled.is_(True)).limit(1)) is not None
    return AuthConfigOut(local_login=s.local_login_enabled, sso_enabled=s.oidc_enabled or tenant_sso,
                         sso_label=s.oidc_display_name if s.oidc_enabled else "Single sign-on", sso_by_email=tenant_sso,
                         self_registration=s.self_registration_enabled and s.local_login_enabled,
                         password_min_length=s.password_min_length,
                         password_reset=s.local_login_enabled and email_service.status().configured)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    if not s.local_login_enabled:
        raise HTTPException(403, "Password sign-in is turned off; use single sign-on.")
    email = body.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    now = datetime.now(timezone.utc)
    generic = HTTPException(401, "Incorrect e-mail or password.")

    if user is None:
        # A self-registration may be waiting for approval. Its status is only revealed to someone who
        # knows the password chosen at registration, so this does not tell strangers which e-mails exist.
        reg = db.scalar(select(RegistrationRequest).where(RegistrationRequest.email == email)
                        .order_by(RegistrationRequest.created_at.desc()).limit(1))
        # Same timing as a wrong password whether or not a registration exists.
        if verify_password(body.password, reg.password_hash if reg else DUMMY_HASH) and reg and reg.status != "approved":
            audit.record_now("auth.login", actor_email=email, outcome="denied",
                             details={"reason": f"registration_{reg.status}"}, request=request)
            if reg.status == "pending":
                raise HTTPException(403, "Your registration is waiting for an administrator to approve it. "
                                         "You can sign in once it is approved.")
            raise HTTPException(403, "Your registration was not approved. Contact your administrator.")
        audit.record_now("auth.login", actor_email=email, outcome="failure", details={"reason": "unknown_user"},
                         request=request)
        raise generic
    if user.locked_until and user.locked_until > now:
        audit.record_now("auth.login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=email,
                         outcome="denied", details={"reason": "locked"}, request=request)
        raise HTTPException(429, "Too many failed attempts. Try again later.")
    if not verify_password(body.password, user.password_hash):
        user.failed_login_count += 1
        reason = "bad_password" if user.password_hash else "no_password_sso_only"
        if user.failed_login_count >= s.login_max_failures:
            user.locked_until = now + timedelta(minutes=s.login_lockout_minutes)
            user.failed_login_count = 0
            reason += "+locked"
        db.commit()
        audit.record_now("auth.login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=email,
                         outcome="failure", details={"reason": reason}, request=request)
        raise generic
    if not user.is_active or (not user.tenant.is_active and user.role != Role.SUPER_ADMIN):
        audit.record_now("auth.login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=email,
                         outcome="denied", details={"reason": "inactive"}, request=request)
        raise HTTPException(403, "This account is disabled.")
    if user.role != Role.SUPER_ADMIN and sso.sso_only_for(db, user.tenant_id):
        audit.record_now("auth.login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=email,
                         outcome="denied", details={"reason": "sso_only"}, request=request)
        raise HTTPException(403, "Your organisation requires single sign-on. Use the single sign-on button.")

    out = _issue(db, user)
    audit.record_now("auth.login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=email,
                     details={"method": "password"}, request=request)
    return out


@router.get("/me", response_model=MeOut)
def me(ctx: AuthContext = Depends(current_context), db: Session = Depends(get_db)):
    return me_for(ctx.user, db.get(Tenant, ctx.tenant_id))


@router.post("/logout", status_code=204)
def logout(ctx: AuthContext = Depends(current_context), db: Session = Depends(get_db)):
    """Tokens are stateless; the browser discards its copy. Recorded for the audit trail."""
    audit.record(db, ctx, "auth.logout")
    db.commit()


@router.post("/logout-everywhere", status_code=204)
def logout_everywhere(ctx: AuthContext = Depends(current_context), db: Session = Depends(get_db)):
    ctx.user.token_version += 1
    audit.record(db, ctx, "auth.logout_everywhere")
    db.commit()


@router.post("/password", status_code=204)
def change_password(body: PasswordChangeIn, ctx: AuthContext = Depends(current_context), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, ctx.user.password_hash):
        audit.record_now("auth.password_change", tenant_id=ctx.tenant_id, actor_id=ctx.user.id,
                         actor_email=ctx.user.email, outcome="failure", request=ctx.request)
        raise HTTPException(403, "The current password is not correct.")
    check_password_policy(body.new_password)
    ctx.user.password_hash = hash_password(body.new_password)
    ctx.user.token_version += 1
    audit.record(db, ctx, "auth.password_change", target_type="user", target_id=ctx.user.id)
    db.commit()


# --- Single sign-on (OpenID Connect) -------------------------------------------------------------

def _back_to_ui(path: str) -> RedirectResponse:
    r = RedirectResponse(f"{get_settings().ui_url}{path}", status_code=302)
    r.delete_cookie(_STATE_COOKIE, path="/api/auth/oidc")
    return r


def _provider_from_request(db: Session, request: Request, email: str | None, org: str | None):
    """(provider, tenant SSO config or None) for a sign-in request, or an error message."""
    cfg = None
    if email:
        cfg = sso.find_by_email(db, email)
    elif org:
        cfg = sso.find_by_slug(db, org)
    if cfg is not None:
        try:
            return sso.provider_for(cfg, request), cfg, None
        except EncryptionUnavailable:
            return None, None, "Single sign-on for your organisation cannot be used right now. Ask your administrator."
    if get_settings().oidc_enabled:
        return oidc.platform_provider(), None, None
    if email or org:
        return None, None, "No single sign-on is set up for this e-mail domain. Sign in with your password."
    return None, None, "Single sign-on is not configured."


@router.get("/oidc/login")
def oidc_login(request: Request, email: str | None = None, org: str | None = None, db: Session = Depends(get_db)):
    provider, _, problem = _provider_from_request(db, request, email, org)
    if problem:
        return _back_to_ui(f"/login?error={quote(problem)}")
    flow = oidc.new_flow()
    try:
        url = oidc.authorization_url(provider, flow)
    except oidc.OIDCError as exc:
        return _back_to_ui(f"/login?error={quote(str(exc))}")
    flow["p"] = provider.key
    r = RedirectResponse(url, status_code=302)
    r.set_cookie(_STATE_COOKIE, sign_state(flow), max_age=600, httponly=True,
                 secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https",
                 samesite="lax", path="/api/auth/oidc")
    return r


def _deny(request: Request, reason: str, message: str, *, tenant_id=None, user: User | None = None,
          email: str | None = None, outcome: str = "denied", details: dict | None = None) -> RedirectResponse:
    audit.record_now("auth.sso_login", tenant_id=user.tenant_id if user else tenant_id, actor_id=user.id if user else None,
                     actor_email=user.email if user else email, outcome=outcome,
                     details={"reason": reason, **(details or {})}, request=request)
    return _back_to_ui(f"/login?error={quote(message)}")


@router.get("/oidc/callback")
def oidc_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                  db: Session = Depends(get_db)):
    if error:
        return _deny(request, f"provider: {error}", "The sign-in was cancelled or refused by the provider.", outcome="failure")
    flow = read_state(request.cookies.get(_STATE_COOKIE, ""))
    if not flow or not code or not state or state != flow.get("state"):
        return _deny(request, "state_mismatch", "The sign-in expired. Please try again.", outcome="failure")

    cfg: TenantSSO | None = None
    key = flow.get("p", "platform")
    if key == "platform":
        if not get_settings().oidc_enabled:
            raise HTTPException(404, "Single sign-on is not configured.")
        provider = oidc.platform_provider()
    else:
        try:
            cfg = db.get(TenantSSO, uuid.UUID(key))
        except ValueError:
            cfg = None
        if cfg is None or not cfg.enabled:
            return _deny(request, "sso_disabled", "Single sign-on for your organisation is turned off.", outcome="failure")
        try:
            provider = sso.provider_for(cfg, request)
        except EncryptionUnavailable:
            return _deny(request, "secret_unreadable", "Single sign-on failed. Ask your administrator to check the SSO settings.",
                         tenant_id=cfg.tenant_id, outcome="failure")
    try:
        claims = oidc.exchange_code(provider, code, flow)
    except oidc.OIDCError as exc:
        return _deny(request, str(exc), "Single sign-on failed. Ask your administrator to check the SSO settings.",
                     tenant_id=cfg.tenant_id if cfg else None, outcome="failure")

    subject = f"{claims.get('iss')}|{claims['sub']}"
    email = oidc.email_from_claims(claims)
    user = db.scalar(select(User).where(User.oidc_subject == subject))
    if user is None and email:
        user = db.scalar(select(User).where(User.email == email))
        if user is not None and user.oidc_subject and user.oidc_subject != subject:
            user = None  # already linked to a different SSO identity
    tid = cfg.tenant_id if cfg else None
    if cfg is not None and user is not None and user.tenant_id != cfg.tenant_id:
        # A tenant's identity provider can only sign in that tenant's users.
        return _deny(request, "other_tenant", "Your account has not been added to CrossSight yet. Ask your administrator.",
                     tenant_id=tid, email=email)

    role: str | None = None
    if cfg is not None and cfg.role_mapping and not (user and user.role == Role.SUPER_ADMIN):
        groups = oidc.groups_from_claims(claims, cfg.groups_claim)
        if groups is None:
            return _deny(request, "groups_overage", "You are in too many groups for the sign-in token to list them. "
                         "Ask your administrator to use app roles or filter the groups sent to CrossSight.", tenant_id=tid, email=email)
        role = sso.mapped_role(cfg.role_mapping, groups)
        if role is None:
            return _deny(request, "no_mapped_group", "You are not in a group that has access to CrossSight. Ask your administrator.",
                         tenant_id=tid, user=user, email=email)

    created = False
    if user is None:
        if not (cfg and cfg.auto_provision and role and email and sso.domain_of(email) in (cfg.email_domains or [])):
            return _deny(request, "not_provisioned", "Your account has not been added to CrossSight yet. Ask your administrator.",
                         tenant_id=tid, email=email)
        user = User(tenant_id=cfg.tenant_id, email=email, full_name=str(claims.get("name") or "")[:200], role=role)
        db.add(user)
        db.flush()
        db.refresh(user)
        created = True
    if not user.is_active or (not user.tenant.is_active and user.role != Role.SUPER_ADMIN):
        return _deny(request, "inactive", "This account is disabled.", user=user)

    role_change = None
    if role and role != user.role and not created:
        role_change = {"from": user.role, "to": role}
        user.role = role
        user.token_version += 1  # sessions issued under the old role stop working
    linked = user.oidc_subject is None
    user.oidc_subject = subject
    out = _issue(db, user)
    if created:
        audit.record_now("user.create", tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                         target_type="user", target_id=user.id, details={"via": "sso_auto_provision", "role": role},
                         request=request)
    if role_change:
        audit.record_now("user.role_synced", tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                         target_type="user", target_id=user.id, details={**role_change, "via": "sso_groups"}, request=request)
    audit.record_now("auth.sso_login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                     details={"method": "oidc", "provider": cfg.provider if cfg else "platform", "linked_now": linked},
                     request=request)
    # The token travels in the URL fragment, which browsers never send to a server.
    return _back_to_ui(f"/auth/callback#token={out.access_token}")
