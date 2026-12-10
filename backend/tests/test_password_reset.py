"""Forgot password: e-mailed single-use links stored as hashes, no account enumeration, the new
password follows the rule, every session is signed out and the user must sign in again, rate
limits per IP and per e-mail, audit trail, and a safe refusal when no e-mail service is set up.
No real e-mail is sent: the provider APIs are replaced by fakes."""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

from .conftest import auth_headers, create_user
from .test_security import audit_rows

OLD = "Old-Password-2025!"
NEW = "Blue-Kettle-2026!"
ANON = {"Authorization": ""}
EMAIL = "pat@acme.example.com"


class Outbox:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 201

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json={"messageId": "x"} if self.status < 300 else {"message": "Key not found"})

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]

    def token(self, i=-1) -> str:
        body = self.bodies()[i]
        content = body["text"]
        return re.search(r"/reset-password#token=([A-Za-z0-9_\-]+)", content).group(1)


def configure(monkeypatch, provider="resend", **extra):
    from app.config import get_settings

    env = {"CROSSSIGHT_EMAIL_PROVIDER": provider, "CROSSSIGHT_EMAIL_API_KEY": "test-key",
           "CROSSSIGHT_EMAIL_FROM": "no-reply@crosssight.example.com",
           "CROSSSIGHT_FRONTEND_URL": "https://ui.example.com", **extra}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


@pytest.fixture
def outbox(client, monkeypatch):
    from app.services import email

    box = Outbox()
    monkeypatch.setattr(email, "transport", httpx.MockTransport(box.handler))
    configure(monkeypatch)
    return box


@pytest.fixture
def pat(client):
    return create_user(client.tenant_id, EMAIL, "data_engineering_analyst", password=OLD)


def ask(client, email=EMAIL, ip=None):
    headers = {**ANON, **({"X-Forwarded-For": ip} if ip else {})}
    return client.post("/api/auth/password-reset/request", json={"email": email}, headers=headers)


def reset(client, token, password=NEW, confirm=None, ip=None):
    headers = {**ANON, **({"X-Forwarded-For": ip} if ip else {})}
    return client.post("/api/auth/password-reset/confirm", headers=headers,
                       json={"token": token, "password": password, "confirm_password": password if confirm is None else confirm})


def login(client, password, email=EMAIL):
    return client.post("/api/auth/login", json={"email": email, "password": password}, headers=ANON)


def test_not_configured_refuses_safely(client, pat):
    assert client.get("/api/auth/config", headers=ANON).json()["password_reset"] is False
    r = ask(client)
    assert r.status_code == 503 and "Ask your administrator" in r.json()["detail"]
    # Administrators see what is missing.
    st = client.get("/api/admin/email-status").json()
    assert st["configured"] is False and "CROSSSIGHT_EMAIL_API_KEY" in st["problem"] and "Resend" in st["problem"]
    assert audit_rows("auth.password_reset_request")[-1].details == {"reason": "email_not_configured"}


def test_status_problems(monkeypatch):
    from app.config import get_settings
    from app.services.email import status

    for env, needle in [({}, "Resend API key"),  # Resend is the default provider
                        ({"CROSSSIGHT_EMAIL_PROVIDER": ""}, "CROSSSIGHT_EMAIL_PROVIDER"),
                        ({"CROSSSIGHT_EMAIL_PROVIDER": "brevo"}, "must be one of resend, smtp"),
                        ({"CROSSSIGHT_EMAIL_API_KEY": "re_x"}, "domain verified in Resend"),
                        ({"CROSSSIGHT_EMAIL_PROVIDER": "smtp", "CROSSSIGHT_EMAIL_FROM": "a@b.co"}, "CROSSSIGHT_SMTP_HOST")]:
        for k in ("CROSSSIGHT_EMAIL_PROVIDER", "CROSSSIGHT_EMAIL_FROM", "CROSSSIGHT_EMAIL_API_KEY", "CROSSSIGHT_SMTP_HOST"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        st = status()
        assert not st.configured and needle in st.problem, env
    get_settings.cache_clear()


def test_full_flow_old_sessions_end_and_user_must_sign_in_again(client, outbox, pat):
    session = auth_headers(pat)
    assert client.get("/api/auth/me", headers=session).status_code == 200
    assert client.get("/api/auth/config", headers=ANON).json()["password_reset"] is True

    r = ask(client, email="  PAT@acme.example.com ")
    assert r.status_code == 202 and "expires in 30 minutes" in r.json()["message"]
    assert len(outbox.requests) == 1
    sent = outbox.bodies()[0]
    assert str(outbox.requests[0].url) == "https://api.resend.com/emails"
    assert outbox.requests[0].headers["authorization"] == "Bearer test-key"
    assert sent["to"] == [EMAIL] and sent["from"] == "CrossSight <no-reply@crosssight.example.com>"
    assert "https://ui.example.com/reset-password#token=" in sent["text"]
    assert "https://ui.example.com/reset-password#token=" in sent["html"]
    raw = outbox.token()
    assert len(raw) >= 40

    # Only the hash is stored; the link is not in the audit log.
    from app.db import engine
    with engine().begin() as conn:
        stored = conn.execute(text("SELECT token_hash FROM password_reset_tokens")).scalars().all()
    assert stored == [hashlib.sha256(raw.encode()).hexdigest()]
    assert raw not in json.dumps([list(map(str, row)) for row in audit_rows()])

    # Weak or mismatched passwords are refused and do not use up the link.
    r = reset(client, raw, password="short1!")
    assert r.status_code == 422 and r.json()["detail"].startswith("The password needs")
    r = reset(client, raw, confirm=NEW + "x")
    assert r.status_code == 422 and "do not match" in r.json()["detail"]

    r = reset(client, raw)
    assert r.status_code == 204 and r.content == b""  # no token: the user is not signed in

    assert client.get("/api/auth/me", headers=session).status_code == 401  # old sessions are gone
    assert login(client, OLD).status_code == 401
    assert login(client, NEW).status_code == 200
    # Single use.
    assert reset(client, raw, password="Another-Pass-77!").status_code == 400

    rows = audit_rows("auth.password_reset")
    assert [(r.outcome, r.details.get("reason")) for r in rows] == [
        ("failure", "weak_password"), ("failure", "password_mismatch"), ("success", None), ("failure", "used_token")]
    assert rows[2].actor_email == EMAIL and rows[2].tenant_id == client.tenant_id
    assert audit_rows("auth.password_reset_request")[0].outcome == "success"
    assert audit_rows("auth.password_reset_email")[0].details == {"step": "email_sent"}


def test_same_answer_for_unknown_and_unusable_accounts(client, outbox, pat):
    known = ask(client)
    create_user(client.tenant_id, "sso.only@acme.example.com", "data_engineering_analyst")  # no password
    for email in ["nobody@acme.example.com", "sso.only@acme.example.com"]:
        r = ask(client, email=email)
        assert (r.status_code, r.json()) == (known.status_code, known.json())
    assert len(outbox.requests) == 1  # only the real password account got mail
    reasons = [r.details.get("reason") for r in audit_rows("auth.password_reset_request")]
    assert reasons == [None, "unknown_email", "sso_only_user"]


def test_deactivated_user_gets_no_link(client, outbox, pat):
    from app.db import engine
    with engine().begin() as conn:
        conn.execute(text("UPDATE users SET is_active = false WHERE email = :e"), {"e": EMAIL})
    assert ask(client).status_code == 202
    assert outbox.requests == []


def test_expired_and_replaced_links_do_not_work(client, outbox, pat):
    ask(client)
    first = outbox.token()
    ask(client)
    second = outbox.token()
    assert first != second
    r = reset(client, first)
    assert r.status_code == 400 and "not valid any more" in r.json()["detail"]

    from app.db import engine
    with engine().begin() as conn:
        conn.execute(text("UPDATE password_reset_tokens SET expires_at = :t"),
                     {"t": datetime.now(timezone.utc) - timedelta(seconds=1)})
    assert reset(client, second).status_code == 400
    assert reset(client, "x" * 43).status_code == 400
    assert login(client, OLD).status_code == 200
    reasons = [r.details.get("reason") for r in audit_rows("auth.password_reset")]
    assert reasons == ["used_token", "expired_token", "unknown_token"]


def test_reset_unlocks_a_locked_account(client, outbox, pat):
    for _ in range(5):
        login(client, "Wrong-Password-1!")
    assert login(client, OLD).status_code == 429
    ask(client)
    assert reset(client, outbox.token()).status_code == 204
    assert login(client, NEW).status_code == 200


def test_request_limits_per_email_and_per_ip(client, outbox, pat):
    for i in range(3):
        assert ask(client, ip=f"198.51.100.{i}").status_code == 202
    r = ask(client, ip="198.51.100.9")
    assert r.status_code == 429  # fourth request for one address in an hour
    # Per IP: five requests from one address, for any e-mails.
    for i in range(5):
        assert ask(client, email=f"someone{i}@x.example.com", ip="203.0.113.7").status_code == 202
    assert ask(client, email="other@x.example.com", ip="203.0.113.7").status_code == 429
    assert ask(client, email="other@x.example.com", ip="203.0.113.8").status_code == 202
    assert len(outbox.requests) == 3
    assert audit_rows("auth.password_reset_request")[-2].details == {"reason": "rate_limited"}


def test_overall_request_limit(client, outbox, monkeypatch):
    configure(monkeypatch, CROSSSIGHT_PASSWORD_RESET_PER_HOUR="2")
    assert ask(client, email="a@x.example.com", ip="192.0.2.1").status_code == 202
    assert ask(client, email="b@x.example.com", ip="192.0.2.2").status_code == 202
    assert ask(client, email="c@x.example.com", ip="192.0.2.3").status_code == 429


def test_reset_attempt_limits_per_ip_and_per_email(client, outbox, pat):
    for _ in range(10):
        assert reset(client, "y" * 43, ip="198.51.100.50").status_code == 400
    assert reset(client, "y" * 43, ip="198.51.100.50").status_code == 429

    ask(client)
    raw = outbox.token()
    for i in range(5):  # weak passwords from changing addresses still count against the account
        assert reset(client, raw, password="weak", ip=f"192.0.2.{i}").status_code == 422
    r = reset(client, raw, ip="192.0.2.99")
    assert r.status_code == 429
    assert login(client, OLD).status_code == 200


def test_send_failure_answers_the_same_and_is_audited(client, outbox, pat):
    outbox.status = 401
    r = ask(client)
    assert r.status_code == 202 and "we have sent it a link" in r.json()["message"]
    row = audit_rows("auth.password_reset_email")[-1]
    assert row.outcome == "failure" and row.details["reason"] == "send_failed" and "HTTP 401" in row.details["error"]
    assert "token=" not in row.details["error"]


def test_resend_test_sender_is_flagged_and_403_explained(client, outbox, monkeypatch):
    configure(monkeypatch, CROSSSIGHT_EMAIL_FROM="onboarding@resend.dev")
    st = client.get("/api/admin/email-status").json()
    assert st["configured"] is True and "only e-mail the address that owns the Resend account" in st["warning"]
    root = auth_headers(create_user(client.tenant_id, "root@platform.example.com", "super_admin"))
    outbox.status = 403
    r = client.post("/api/admin/email-test", headers=root)
    assert r.status_code == 502 and "HTTP 403" in r.json()["detail"] and "resend.com/domains" in r.json()["detail"]


def test_smtp_provider(client, pat, monkeypatch):
    from app.services import email

    sent = []

    class FakeSMTP:
        def __init__(self, host, port):
            sent.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            sent.append(("starttls",))

        def login(self, u, p):
            sent.append(("login", u, p))

        def send_message(self, msg):
            sent.append(("send", msg["To"], msg.get_body(("plain",)).get_content()))

    monkeypatch.setattr(email, "smtp_factory", FakeSMTP)
    configure(monkeypatch, provider="smtp", CROSSSIGHT_SMTP_HOST="smtp.example.com",
              CROSSSIGHT_SMTP_USERNAME="user", CROSSSIGHT_SMTP_PASSWORD="pw")
    assert ask(client).status_code == 202
    assert sent[:3] == [("connect", "smtp.example.com", 587), ("starttls",), ("login", "user", "pw")]
    assert sent[3][1] == EMAIL and "/reset-password#token=" in sent[3][2]


def test_admin_email_status_and_test_message(client, outbox):
    st = client.get("/api/admin/email-status").json()
    assert st == {"configured": True, "provider": "resend", "sender": "no-reply@crosssight.example.com",
                  "problem": None, "warning": None, "reset_link_minutes": 30}
    assert client.post("/api/admin/email-test").status_code == 403  # tenant admins can look, not send
    root = auth_headers(create_user(client.tenant_id, "root@platform.example.com", "super_admin"))
    r = client.post("/api/admin/email-test", headers=root)
    assert r.status_code == 200
    assert outbox.bodies()[-1]["to"] == ["root@platform.example.com"]
    outbox.status = 400
    r = client.post("/api/admin/email-test", headers=root)
    assert r.status_code == 502 and "HTTP 400" in r.json()["detail"]
    viewer = auth_headers(create_user(client.tenant_id, "viewer@acme.example.com", "read_only_auditor"))
    assert client.get("/api/admin/email-status", headers=viewer).status_code == 403
