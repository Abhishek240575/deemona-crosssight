"""Self-registration: password rules enforced by the server, no account enumeration, rate limits,
audit trail, and approval by a Super Administrator before the person can see anything."""

import pytest

from .conftest import auth_headers, create_user
from .test_security import audit_rows

GOOD = "Blue-Kettle-2026!"
ANON = {"Authorization": ""}


def reg(client, email="new@person.example.com", password=GOOD, confirm=None, **extra):
    body = {"email": email, "full_name": "New Person", "organisation": "Initech", "password": password,
            "confirm_password": password if confirm is None else confirm, **extra}
    return client.post("/api/auth/register", json=body, headers=ANON)


def login(client, email="new@person.example.com", password=GOOD):
    return client.post("/api/auth/login", json={"email": email, "password": password}, headers=ANON)


@pytest.fixture
def root(client):
    """A Super Administrator's headers."""
    return auth_headers(create_user(client.tenant_id, "root@platform.example.com", "super_admin"))


def pending(client, root):
    return client.get("/api/admin/registrations", headers=root).json()


def test_password_policy_unit():
    from app.security.password_policy import password_problems

    assert password_problems(GOOD) == []
    assert password_problems("Short1!") == ["at least 12 characters"]
    assert password_problems("abcdefghijklmn") == ["at least one number", "at least one symbol, such as ! @ # $ %"]
    assert password_problems("123456789012!") == ["at least one letter"]
    assert password_problems("abcdefghij12") == ["at least one symbol, such as ! @ # $ %"]
    # A space is not a symbol; non-ASCII letters count as letters.
    assert password_problems("abc defghij12") == ["at least one symbol, such as ! @ # $ %"]
    assert password_problems("Ünïcödé-pass-9") == []


def test_config_advertises_registration(client):
    cfg = client.get("/api/auth/config", headers=ANON).json()
    assert cfg["self_registration"] is True and cfg["password_min_length"] == 12


def test_server_enforces_password_rules_and_confirmation(client):
    for weak in ["Short1!", "onlyletterslong", "lettersand12345", "letters-no-digits!"]:
        r = reg(client, password=weak)
        assert r.status_code == 422, weak
        assert r.json()["detail"].startswith("The password needs")
    r = reg(client, confirm=GOOD + "x")
    assert r.status_code == 422 and "do not match" in r.json()["detail"]
    # confirm_password is required.
    r = client.post("/api/auth/register", headers=ANON,
                    json={"email": "a@b.example.com", "full_name": "A", "password": GOOD})
    assert r.status_code == 422


def test_register_then_approve_then_sign_in(client, root):
    r = reg(client)
    assert r.status_code == 202 and r.json()["status"] == "received"

    # Waiting: the right password says so, a wrong one looks like any unknown address.
    r = login(client)
    assert r.status_code == 403 and "waiting" in r.json()["detail"]
    assert login(client, password="Wrong-pass-123!").status_code == 401

    rows = pending(client, root)
    assert [x["email"] for x in rows] == ["new@person.example.com"] and rows[0]["organisation"] == "Initech"
    assert "password_hash" not in rows[0]

    r = client.post(f"/api/admin/registrations/{rows[0]['id']}/approve", headers=root,
                    json={"new_tenant": {"name": "Initech", "slug": "initech"}, "role": "tenant_admin"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"

    r = login(client)
    assert r.status_code == 200, r.text
    me = r.json()["me"]
    assert me["tenant"]["slug"] == "initech" and me["user"]["role"] == "tenant_admin"
    # A brand-new tenant: nothing from Acme is visible.
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    client.post("/api/incidents/paste", json={"text": "ERROR: ORA-12541: TNS:no listener", "analyze": False})
    assert client.get("/api/incidents", headers=h).json()["total"] == 0

    assert pending(client, root) == []
    actions = {(a.action, a.outcome) for a in audit_rows()}
    assert {("auth.register", "success"), ("registration.approve", "success"), ("user.create", "success"),
            ("tenant.create", "success")} <= actions
    created = audit_rows("user.create")[-1]
    assert created.details["via"] == "self_registration"


def test_approve_into_existing_tenant_with_least_privilege(client, root):
    reg(client, email="joiner@acme.example.com")
    rid = pending(client, root)[0]["id"]
    # Super Administrator cannot be granted through a registration.
    r = client.post(f"/api/admin/registrations/{rid}/approve", headers=root,
                    json={"tenant_id": str(client.tenant_id), "role": "super_admin"})
    assert r.status_code == 422
    # Exactly one tenant choice.
    r = client.post(f"/api/admin/registrations/{rid}/approve", headers=root, json={"role": "read_only_auditor"})
    assert r.status_code == 422
    r = client.post(f"/api/admin/registrations/{rid}/approve", headers=root,
                    json={"tenant_id": str(client.tenant_id), "role": "read_only_auditor"})
    assert r.status_code == 200
    me = login(client, email="joiner@acme.example.com").json()["me"]
    assert me["tenant"]["slug"] == "acme" and me["user"]["role"] == "read_only_auditor"
    # Already decided.
    r = client.post(f"/api/admin/registrations/{rid}/reject", headers=root, json={})
    assert r.status_code == 409


def test_reject(client, root):
    reg(client)
    rid = pending(client, root)[0]["id"]
    assert client.post(f"/api/admin/registrations/{rid}/reject", headers=root, json={"note": "unknown"}).status_code == 200
    r = login(client)
    assert r.status_code == 403 and "not approved" in r.json()["detail"]
    # They may ask again later.
    assert reg(client).status_code == 202
    assert len(pending(client, root)) == 1


def test_only_super_admin_reviews(client, root):
    reg(client)
    rid = pending(client, root)[0]["id"]
    # The fixture client is a Tenant Administrator.
    assert client.get("/api/admin/registrations").status_code == 403
    r = client.post(f"/api/admin/registrations/{rid}/approve",
                    json={"tenant_id": str(client.tenant_id), "role": "tenant_admin"})
    assert r.status_code == 403
    assert client.get("/api/admin/registrations", headers=ANON).status_code == 401


def test_no_account_enumeration(client, root):
    create_user(client.tenant_id, "taken@acme.example.com", "read_only_auditor", "Existing-pass-1!")
    fresh = reg(client, email="fresh@acme.example.com")
    taken = reg(client, email="taken@acme.example.com")
    again = reg(client, email="fresh@acme.example.com")
    assert fresh.status_code == taken.status_code == again.status_code == 202
    assert fresh.json() == taken.json() == again.json()
    # Only one request was stored, and the existing account was not touched.
    assert [x["email"] for x in pending(client, root)] == ["fresh@acme.example.com"]
    assert login(client, "taken@acme.example.com", "Existing-pass-1!").status_code == 200
    reasons = [a.details.get("reason") for a in audit_rows("auth.register")]
    assert "email_registered" in reasons and "already_pending" in reasons


def test_rate_limit_per_address_and_in_total(client, monkeypatch):
    from app.config import get_settings

    for i in range(5):
        assert reg(client, email=f"p{i}@x.example.com").status_code == 202
    r = reg(client, email="p5@x.example.com")
    assert r.status_code == 429
    # Another address still gets through until the total cap.
    other = {"X-Forwarded-For": "203.0.113.9"}
    body = {"email": "q@x.example.com", "full_name": "Q", "password": GOOD, "confirm_password": GOOD}
    assert client.post("/api/auth/register", json=body, headers={**ANON, **other}).status_code == 202
    monkeypatch.setenv("CROSSSIGHT_REGISTRATION_PER_HOUR", "3")
    get_settings.cache_clear()
    body["email"] = "q2@x.example.com"
    assert client.post("/api/auth/register", json=body, headers={**ANON, "X-Forwarded-For": "198.51.100.7"}).status_code == 429
    assert ("denied", "rate_limited") in [(a.outcome, a.details.get("reason")) for a in audit_rows("auth.register")]


def test_pending_cap_and_switch_off(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_REGISTRATION_MAX_PENDING", "1")
    get_settings.cache_clear()
    assert reg(client, email="one@x.example.com").status_code == 202
    assert reg(client, email="two@x.example.com").status_code == 503

    monkeypatch.setenv("CROSSSIGHT_SELF_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()
    assert reg(client, email="three@x.example.com").status_code == 404
    assert client.get("/api/auth/config", headers=ANON).json()["self_registration"] is False


def test_approval_refuses_when_email_became_a_user(client, root):
    reg(client, email="late@acme.example.com")
    rid = pending(client, root)[0]["id"]
    create_user(client.tenant_id, "late@acme.example.com", "read_only_auditor")
    r = client.post(f"/api/admin/registrations/{rid}/approve", headers=root,
                    json={"tenant_id": str(client.tenant_id), "role": "read_only_auditor"})
    assert r.status_code == 409


def test_admin_created_passwords_follow_the_same_rule(client):
    r = client.post("/api/admin/users", json={"email": "w@acme.example.com", "role": "read_only_auditor",
                                              "password": "longbutnodigits"})
    assert r.status_code == 422
