"""Forgot password.

1. POST /api/auth/password-reset/request {email}: if the address belongs to an active user who
   signs in with a password, a reset link is e-mailed. The reply is the same whether or not the
   address is known (no account enumeration), and the e-mail is sent after the reply so timing
   does not tell either.
2. POST /api/auth/password-reset/confirm {token, password, confirm_password}: sets the new
   password (same rule as everywhere: 12+ characters with a letter, a number and a symbol), uses
   up the link and every other open link for that user, and signs the user out everywhere. The
   user is not signed in: they sign in again with the new password.

Links hold 32 random bytes; only their SHA-256 is stored. They work once and expire after
CROSSSIGHT_PASSWORD_RESET_MINUTES. Requests and attempts are limited per IP address, per e-mail
and overall, counted from the audit log so the limits survive restarts. Links are never logged,
shown or returned by the API: they only travel by e-mail."""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from html import escape

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import AuditLog, PasswordResetToken, User
from ..schemas import EmailStatusOut, ForgotPasswordIn, ForgotPasswordOut, ResetPasswordIn
from ..security import audit, sso
from ..security.deps import AuthContext, require
from ..security.password_policy import password_problems, policy_message
from ..security.passwords import hash_password
from ..security.rbac import Perm, Role
from ..services import email as email_service

log = logging.getLogger(__name__)
router = APIRouter(tags=["password-reset"])

REQUEST_ACTION = "auth.password_reset_request"
RESET_ACTION = "auth.password_reset"
TEST_ACTION = "email.test"
SENT = ("If an account with this e-mail address can use a password, we have sent it a link to choose a new "
        "password. The link works once and expires in {minutes} minutes. Check your spam folder if it does not arrive.")
NOT_AVAILABLE = ("Password reset by e-mail is not available on this CrossSight yet. "
                 "Ask your administrator to set a new password for you.")
BAD_LINK = "This reset link is not valid any more. It may have been used already or expired. Ask for a new one."


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _count(db: Session, action: str, since: datetime, *, ip: str | None = None, email: str | None = None) -> int:
    stmt = select(func.count()).select_from(AuditLog).where(AuditLog.action == action, AuditLog.created_at >= since)
    if ip is not None:
        stmt = stmt.where(AuditLog.ip == ip)
    if email is not None:
        stmt = stmt.where(AuditLog.actor_email == email)
    return db.scalar(stmt) or 0


def warn_if_unconfigured() -> None:
    st = email_service.status()
    if not st.configured and get_settings().local_login_enabled:
        log.warning("Forgot password is unavailable: %s", st.problem)
    elif st.warning:
        log.warning("Forgot password: %s", st.warning)


def _message(link: str, minutes: int) -> tuple[str, str, str]:
    subject = "Reset your CrossSight password"
    text = (f"Someone (hopefully you) asked to reset the password of your CrossSight account.\n\n"
            f"Choose a new password here:\n{link}\n\n"
            f"The link works once and expires in {minutes} minutes. After the reset, sign in with your new "
            f"password; every existing session is signed out.\n\n"
            f"If you did not ask for this, ignore this e-mail: your password stays as it is.\n")
    html = (f"<p>Someone (hopefully you) asked to reset the password of your CrossSight account.</p>"
            f"<p><a href=\"{escape(link)}\">Choose a new password</a></p>"
            f"<p>The link works once and expires in {minutes} minutes. After the reset, sign in with your new "
            f"password; every existing session is signed out.</p>"
            f"<p>If you did not ask for this, ignore this e-mail: your password stays as it is.</p>")
    return subject, text, html


def _send_link(to: str, link: str, minutes: int, user_id, tenant_id, ip: str | None, ua: str | None) -> None:
    """Runs after the reply has been sent."""
    subject, text, html = _message(link, minutes)
    try:
        email_service.send(to, subject, text, html)
    except email_service.EmailError as exc:
        log.warning("Password reset e-mail could not be sent: %s", exc)
        _audit_bg("failure", to, user_id, tenant_id, ip, ua, {"reason": "send_failed", "error": str(exc)[:300]})
        return
    except Exception:  # never let a provider bug escape a background task unrecorded
        log.exception("Password reset e-mail could not be sent")
        _audit_bg("failure", to, user_id, tenant_id, ip, ua, {"reason": "send_failed"})
        return
    _audit_bg("success", to, user_id, tenant_id, ip, ua, {"step": "email_sent"})


def _audit_bg(outcome, email, user_id, tenant_id, ip, ua, details) -> None:
    # A separate action so these rows do not count against the request limits.
    from ..db import session_factory

    try:
        with session_factory()() as db:
            db.add(AuditLog(tenant_id=tenant_id, actor_user_id=user_id, actor_email=email,
                            action="auth.password_reset_email", outcome=outcome, target_type="user",
                            target_id=str(user_id), details=details, ip=ip, user_agent=ua))
            db.commit()
    except Exception:
        log.exception("Could not write audit entry auth.password_reset_email")


@router.post("/api/auth/password-reset/request", response_model=ForgotPasswordOut, status_code=202)
def request_reset(body: ForgotPasswordIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    s = get_settings()
    if not s.local_login_enabled:
        raise HTTPException(404, "Password sign-in is turned off; use single sign-on.")
    email = str(body.email).strip().lower()
    ip = audit.client_ip(request)
    reply = ForgotPasswordOut(message=SENT.format(minutes=s.password_reset_minutes))

    def log_attempt(outcome: str, reason: str | None = None, user: User | None = None) -> None:
        audit.record_now(REQUEST_ACTION, tenant_id=user.tenant_id if user else None, actor_id=user.id if user else None,
                         actor_email=email, outcome=outcome, target_type="user" if user else None,
                         target_id=user.id if user else None, details={"reason": reason} if reason else {},
                         request=request)

    if not email_service.status().configured:
        log_attempt("failure", "email_not_configured")
        raise HTTPException(503, NOT_AVAILABLE)

    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    if (ip and _count(db, REQUEST_ACTION, hour_ago, ip=ip) >= s.password_reset_per_ip_per_hour) or \
            _count(db, REQUEST_ACTION, hour_ago, email=email) >= s.password_reset_per_email_per_hour or \
            _count(db, REQUEST_ACTION, hour_ago) >= s.password_reset_per_hour:
        log_attempt("denied", "rate_limited")
        raise HTTPException(429, "Too many password reset requests. Please try again in an hour.")

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        log_attempt("denied", "unknown_email")
        return reply
    if not user.is_active or (not user.tenant.is_active and user.role != Role.SUPER_ADMIN):
        log_attempt("denied", "inactive", user)
        return reply
    if not user.password_hash:
        log_attempt("denied", "sso_only_user", user)
        return reply
    if user.role != Role.SUPER_ADMIN and sso.sso_only_for(db, user.tenant_id):
        log_attempt("denied", "sso_only_tenant", user)
        return reply

    now = datetime.now(timezone.utc)
    # One open link per user: asking again replaces the previous link. Old rows are cleared out.
    db.execute(update(PasswordResetToken).where(PasswordResetToken.user_id == user.id,
                                                PasswordResetToken.used_at.is_(None)).values(used_at=now))
    db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id,
                                        PasswordResetToken.created_at < now - timedelta(days=7)).delete()
    raw = secrets.token_urlsafe(32)
    db.add(PasswordResetToken(user_id=user.id, token_hash=token_hash(raw), ip=ip,
                              expires_at=now + timedelta(minutes=s.password_reset_minutes)))
    db.commit()
    log_attempt("success", None, user)
    # The token is in the URL fragment, which browsers never send to a server or in a Referer header.
    link = f"{s.ui_url}/reset-password#token={raw}"
    background.add_task(_send_link, user.email, link, s.password_reset_minutes, user.id, user.tenant_id, ip,
                        (request.headers.get("user-agent") or "")[:400] or None)
    return reply


@router.post("/api/auth/password-reset/confirm", status_code=204)
def confirm_reset(body: ResetPasswordIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    if not s.local_login_enabled:
        raise HTTPException(404, "Password sign-in is turned off; use single sign-on.")
    ip = audit.client_ip(request)
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    if ip and _count(db, RESET_ACTION, hour_ago, ip=ip) >= s.password_reset_attempts_per_ip_per_hour:
        audit.record_now(RESET_ACTION, outcome="denied", details={"reason": "rate_limited"}, request=request)
        raise HTTPException(429, "Too many attempts. Please try again in an hour.")

    now = datetime.now(timezone.utc)
    row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash(body.token))
                    .with_for_update())
    user = db.get(User, row.user_id) if row else None
    if row is None or user is None or row.used_at is not None or row.expires_at <= now:
        reason = "unknown_token" if row is None else ("used_token" if row.used_at else "expired_token")
        db.rollback()
        audit.record_now(RESET_ACTION, tenant_id=user.tenant_id if user else None, actor_id=user.id if user else None,
                         actor_email=user.email if user else None, outcome="failure", details={"reason": reason},
                         request=request)
        raise HTTPException(400, BAD_LINK)

    def fail(status: int, reason: str, message: str):
        db.rollback()
        audit.record_now(RESET_ACTION, tenant_id=user.tenant_id, actor_id=user.id, actor_email=user.email,
                         outcome="failure" if status != 429 else "denied", target_type="user", target_id=user.id,
                         details={"reason": reason}, request=request)
        return HTTPException(status, message)

    if _count(db, RESET_ACTION, hour_ago, email=user.email) >= s.password_reset_attempts_per_email_per_hour:
        raise fail(429, "rate_limited", "Too many attempts. Please try again in an hour.")
    if not user.is_active or (not user.tenant.is_active and user.role != Role.SUPER_ADMIN):
        raise fail(400, "inactive", BAD_LINK)
    # The link stays usable for another try when only the new password is at fault.
    problems = password_problems(body.password)
    if problems:
        raise fail(422, "weak_password", policy_message(problems))
    if body.password != body.confirm_password:
        raise fail(422, "password_mismatch", "The two passwords do not match.")

    user.password_hash = hash_password(body.password)
    user.token_version += 1  # every existing session stops working; the user signs in again
    user.failed_login_count = 0
    user.locked_until = None
    db.execute(update(PasswordResetToken).where(PasswordResetToken.user_id == user.id,
                                                PasswordResetToken.used_at.is_(None)).values(used_at=now))
    audit.record_as(db, RESET_ACTION, tenant_id=user.tenant_id, actor=user.email, request=request,
                    target_type="user", target_id=user.id, details={"sessions_revoked": True})
    db.commit()


# --- Administrators: is e-mail working? ---------------------------------------------------------

def _status_out() -> EmailStatusOut:
    st = email_service.status()
    return EmailStatusOut(configured=st.configured, provider=st.provider, sender=st.sender, problem=st.problem,
                          warning=st.warning,
                          reset_link_minutes=get_settings().password_reset_minutes)


@router.get("/api/admin/email-status", response_model=EmailStatusOut)
def email_status(ctx: AuthContext = Depends(require(Perm.USERS_MANAGE))):
    return _status_out()


@router.post("/api/admin/email-test", response_model=EmailStatusOut)
def email_test(ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    """Sends a test message to the signed-in Super Administrator's own address."""
    out = _status_out()
    if not out.configured:
        raise HTTPException(409, out.problem)
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    if _count(db, TEST_ACTION, hour_ago, email=ctx.user.email) >= 5:
        raise HTTPException(429, "Five test e-mails an hour is the limit. Please try again later.")
    try:
        email_service.send(ctx.user.email, "CrossSight test e-mail",
                           "This is a test from CrossSight. Password reset e-mails will be sent the same way.\n",
                           "<p>This is a test from CrossSight. Password reset e-mails will be sent the same way.</p>")
    except email_service.EmailError as exc:
        audit.record_now(TEST_ACTION, tenant_id=ctx.tenant_id, actor_id=ctx.user.id, actor_email=ctx.user.email,
                         outcome="failure", details={"error": str(exc)[:300]}, request=ctx.request)
        raise HTTPException(502, str(exc))
    audit.record(db, ctx, TEST_ACTION, details={"provider": out.provider})
    db.commit()
    return out
