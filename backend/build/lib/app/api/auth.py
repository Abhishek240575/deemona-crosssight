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
from ..models import Tenant, User
from ..schemas import AuthConfigOut, LoginIn, MeOut, PasswordChangeIn, TenantOut, TokenOut, UserOut
from ..security import audit, oidc
from ..security.deps import AuthContext, current_context
from ..security.passwords import DUMMY_HASH, hash_password, verify_password
from ..security.rbac import PERMISSIONS, ROLE_LABELS, Role
from ..security.tokens import create_access_token, read_state, sign_state

router = APIRouter(prefix="/api/auth", tags=["auth"])
_STATE_COOKIE = "cs_oidc"


def check_password_policy(password: str) -> None:
    n = get_settings().password_min_length
    if len(password) < n:
        raise HTTPException(422, f"Passwords must be at least {n} characters.")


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
def auth_config():
    s = get_settings()
    return AuthConfigOut(local_login=s.local_login_enabled, sso_enabled=s.oidc_enabled, sso_label=s.oidc_display_name)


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
        verify_password(body.password, DUMMY_HASH)  # same timing as a wrong password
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


@router.get("/oidc/login")
def oidc_login(request: Request):
    s = get_settings()
    if not s.oidc_enabled:
        raise HTTPException(404, "Single sign-on is not configured.")
    flow = oidc.new_flow()
    try:
        url = oidc.authorization_url(flow)
    except oidc.OIDCError as exc:
        return _back_to_ui(f"/login?error={quote(str(exc))}")
    r = RedirectResponse(url, status_code=302)
    r.set_cookie(_STATE_COOKIE, sign_state(flow), max_age=600, httponly=True,
                 secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https",
                 samesite="lax", path="/api/auth/oidc")
    return r


@router.get("/oidc/callback")
def oidc_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                  db: Session = Depends(get_db)):
    if not get_settings().oidc_enabled:
        raise HTTPException(404, "Single sign-on is not configured.")
    if error:
        audit.record_now("auth.sso_login", outcome="failure", details={"reason": f"provider: {error}"}, request=request)
        return _back_to_ui(f"/login?error={quote('The sign-in was cancelled or refused by the provider.')}")
    flow = read_state(request.cookies.get(_STATE_COOKIE, ""))
    if not flow or not code or not state or state != flow.get("state"):
        audit.record_now("auth.sso_login", outcome="failure", details={"reason": "state_mismatch"}, request=request)
        return _back_to_ui(f"/login?error={quote('The sign-in expired. Please try again.')}")
    try:
        claims = oidc.exchange_code(code, flow)
    except oidc.OIDCError as exc:
        audit.record_now("auth.sso_login", outcome="failure", details={"reason": str(exc)}, request=request)
        return _back_to_ui(f"/login?error={quote('Single sign-on failed. Ask your administrator to check the SSO settings.')}")

    subject = f"{claims.get('iss')}|{claims['sub']}"
    email = oidc.email_from_claims(claims)
    user = db.scalar(select(User).where(User.oidc_subject == subject))
    if user is None and email:
        user = db.scalar(select(User).where(User.email == email))
        if user is not None and user.oidc_subject and user.oidc_subject != subject:
            user = None  # already linked to a different SSO identity
    if user is None:
        audit.record_now("auth.sso_login", actor_email=email, outcome="denied",
                         details={"reason": "not_provisioned"}, request=request)
        return _back_to_ui(f"/login?error={quote('Your account has not been added to CrossSight yet. Ask your administrator.')}")
    if not user.is_active or (not user.tenant.is_active and user.role != Role.SUPER_ADMIN):
        audit.record_now("auth.sso_login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                         outcome="denied", details={"reason": "inactive"}, request=request)
        return _back_to_ui(f"/login?error={quote('This account is disabled.')}")
    linked = user.oidc_subject is None
    user.oidc_subject = subject
    out = _issue(db, user)
    audit.record_now("auth.sso_login", tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                     details={"method": "oidc", "linked_now": linked}, request=request)
    # The token travels in the URL fragment, which browsers never send to a server.
    return _back_to_ui(f"/auth/callback#token={out.access_token}")
