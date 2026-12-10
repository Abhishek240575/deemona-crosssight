"""Outgoing e-mail, used for password reset links.

Two ways to send, chosen with CROSSSIGHT_EMAIL_PROVIDER:
  * resend (default) - Resend API over HTTPS, which works on Render's free plan. To e-mail anyone
             other than the Resend account owner, the sender must be on a domain verified in Resend.
  * smtp   - any SMTP server. Render's free web services block outbound SMTP ports, so this is
             only for paid instances or your own server.

Nothing here logs message bodies: they hold reset links, which work like a password until used."""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

PROVIDERS = ("resend", "smtp")
# Resend's shared test sender: it can only e-mail the address that owns the Resend account.
RESEND_TEST_DOMAIN = "resend.dev"
_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
# Tests replace these.
transport: httpx.BaseTransport | None = None
smtp_factory = None


class EmailError(Exception):
    pass


@dataclass
class EmailStatus:
    configured: bool
    provider: str
    sender: str
    problem: str | None
    warning: str | None = None


def status() -> EmailStatus:
    """Whether e-mail can be sent, and if not, what an administrator must set. Never includes secrets."""
    s = get_settings()
    provider = s.email_provider.strip().lower()
    sender = s.email_from.strip()
    problem = None
    if not provider:
        problem = ("No e-mail service is set up, so \"Forgot password\" cannot send reset links. "
                   "Set CROSSSIGHT_EMAIL_PROVIDER and its settings (see docs/password-reset.md).")
    elif provider not in PROVIDERS:
        problem = f"CROSSSIGHT_EMAIL_PROVIDER must be one of {', '.join(PROVIDERS)}, not \"{provider}\"."
    elif provider == "resend" and not s.email_api_key:
        problem = ("No e-mail service is set up, so \"Forgot password\" cannot send reset links. Set "
                   "CROSSSIGHT_EMAIL_API_KEY to your Resend API key and CROSSSIGHT_EMAIL_FROM to a sender "
                   "on your Resend-verified domain (see docs/password-reset.md).")
    elif not sender or "@" not in sender:
        problem = ("Set CROSSSIGHT_EMAIL_FROM to a sender address on a domain verified in Resend, "
                   "for example no-reply@yourcompany.com." if provider == "resend"
                   else "Set CROSSSIGHT_EMAIL_FROM to the sender address your SMTP server accepts.")
    elif provider == "smtp" and not s.smtp_host:
        problem = "Set CROSSSIGHT_SMTP_HOST (and usually CROSSSIGHT_SMTP_USERNAME and CROSSSIGHT_SMTP_PASSWORD)."
    warning = None
    if problem is None and provider == "resend" and sender.lower().endswith("@" + RESEND_TEST_DOMAIN):
        warning = (f"{sender} is Resend's test sender: it can only e-mail the address that owns the Resend "
                   "account, so other people will not receive reset links. Verify your own domain in Resend "
                   "and change CROSSSIGHT_EMAIL_FROM to an address on it.")
    return EmailStatus(configured=problem is None, provider=provider, sender=sender, problem=problem, warning=warning)


def send(to: str, subject: str, text: str, html: str) -> None:
    st = status()
    if not st.configured:
        raise EmailError(st.problem)
    s = get_settings()
    if st.provider == "resend":
        _post("https://api.resend.com/emails", {"Authorization": f"Bearer {s.email_api_key}"},
              {"from": formataddr((s.email_from_name, st.sender)), "to": [to], "subject": subject,
               "text": text, "html": html})
    else:
        _smtp(to, subject, text, html)


def _post(url: str, headers: dict[str, str], body: dict) -> None:
    try:
        with httpx.Client(timeout=_TIMEOUT, transport=transport, follow_redirects=False) as c:
            r = c.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise EmailError(f"Could not reach Resend: {type(exc).__name__}") from None
    if r.status_code >= 300:
        # Provider error bodies describe the problem (bad key, unverified sender); they never echo the message.
        hint = ""
        if r.status_code == 403:
            hint = (" Resend only delivers to people other than the account owner from a sender on a domain "
                    "verified at resend.com/domains; check CROSSSIGHT_EMAIL_FROM.")
        elif r.status_code == 401:
            hint = " Check CROSSSIGHT_EMAIL_API_KEY."
        raise EmailError(f"Resend refused the message (HTTP {r.status_code}): {r.text[:300]}{hint}")


def _smtp(to: str, subject: str, text: str, html: str) -> None:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = formataddr((s.email_from_name, s.email_from.strip()))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    security = s.smtp_security.strip().lower()
    try:
        if smtp_factory is not None:
            server = smtp_factory(s.smtp_host, s.smtp_port)
        elif security == "ssl":
            server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=15, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15)
        with server:
            if security == "starttls":
                server.starttls(context=ssl.create_default_context())
            if s.smtp_username:
                server.login(s.smtp_username, s.smtp_password)
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailError(f"Could not send through the SMTP server: {type(exc).__name__}: {str(exc)[:200]}") from None
