"""Outgoing e-mail, used for password reset links.

Three ways to send, chosen with CROSSSIGHT_EMAIL_PROVIDER:
  * brevo  - Brevo transactional API over HTTPS (free plan: 300 e-mails a day)
  * resend - Resend API over HTTPS (free plan: 100 a day, needs your own domain)
  * smtp   - any SMTP server. Render's free web services block outbound SMTP ports, so use an
             HTTPS provider there.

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

PROVIDERS = ("brevo", "resend", "smtp")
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
    elif not sender or "@" not in sender:
        problem = "Set CROSSSIGHT_EMAIL_FROM to a sender address verified with your e-mail provider."
    elif provider in ("brevo", "resend") and not s.email_api_key:
        problem = f"Set CROSSSIGHT_EMAIL_API_KEY to your {provider.capitalize()} API key."
    elif provider == "smtp" and not s.smtp_host:
        problem = "Set CROSSSIGHT_SMTP_HOST (and usually CROSSSIGHT_SMTP_USERNAME and CROSSSIGHT_SMTP_PASSWORD)."
    return EmailStatus(configured=problem is None, provider=provider, sender=sender, problem=problem)


def send(to: str, subject: str, text: str, html: str) -> None:
    st = status()
    if not st.configured:
        raise EmailError(st.problem)
    s = get_settings()
    if st.provider == "brevo":
        _post("https://api.brevo.com/v3/smtp/email", {"api-key": s.email_api_key, "accept": "application/json"},
              {"sender": {"name": s.email_from_name, "email": st.sender}, "to": [{"email": to}],
               "subject": subject, "textContent": text, "htmlContent": html})
    elif st.provider == "resend":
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
        raise EmailError(f"Could not reach the e-mail service: {type(exc).__name__}") from None
    if r.status_code >= 300:
        # Provider error bodies describe the problem (bad key, unverified sender); they never echo the message.
        raise EmailError(f"The e-mail service refused the message (HTTP {r.status_code}): {r.text[:300]}")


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
