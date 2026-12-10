"""Foundation for the enterprise layers: authentication, tenant isolation, RBAC, audit trail,
credential encryption, SSO and migrations."""

import base64
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from sqlalchemy import text

from app.analysis import analyzer
from app.connectors.iics import IICSClient

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

PASSWORD = "correct horse battery staple 42!"


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), "claude-opus-5-5", 1000, 500))


def upload(client, text, headers=None, name="s.log"):
    return client.post("/api/incidents/upload", files={"file": (name, text.encode())}, headers=headers or {})


def audit_rows(action=None):
    from app.db import engine

    with engine().begin() as conn:
        sql = "SELECT action, outcome, actor_email, tenant_id, details FROM audit_logs"
        if action:
            return conn.execute(text(sql + " WHERE action = :a ORDER BY id"), {"a": action}).all()
        return conn.execute(text(sql + " ORDER BY id")).all()


@pytest.fixture
def other(client):
    """A second tenant with one user per role."""
    t = create_tenant("Globex", "globex")
    roles = ["tenant_admin", "data_engineering_analyst", "etl_operations_operator", "read_only_auditor"]
    return {"tenant": t, **{r: auth_headers(create_user(t, f"{r}@globex.example.com", r)) for r in roles}}


# --- Authentication ---------------------------------------------------------------------------

def test_every_data_route_requires_sign_in(client):
    anon = {"Authorization": ""}
    for method, path in [
        ("get", "/api/incidents"), ("post", "/api/incidents/paste"), ("get", "/api/connectors"),
        ("get", "/api/admin/users"), ("get", "/api/audit-logs"), ("get", "/api/auth/me"),
    ]:
        r = getattr(client, method)(path, headers=anon)
        assert r.status_code == 401, (path, r.status_code)
    assert client.get("/api/incidents", headers={"Authorization": "Bearer not-a-token"}).status_code == 401
    assert client.get("/api/health", headers=anon).status_code == 200
    assert client.get("/api/auth/config", headers=anon).json()["local_login"] is True


def test_password_login_me_and_lockout(client):
    create_user(client.tenant_id, "ana@acme.example.com", "data_engineering_analyst", PASSWORD)
    r = client.post("/api/auth/login", json={"email": "ANA@acme.example.com", "password": PASSWORD}, headers={"Authorization": ""})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["me"]["role_label"] == "Data Engineering Analyst"
    assert "incidents:analyze" in body["me"]["permissions"] and "users:manage" not in body["me"]["permissions"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}).json()
    assert me["user"]["email"] == "ana@acme.example.com" and me["user"]["has_password"]

    assert client.post("/api/auth/login", json={"email": "nobody@acme.example.com", "password": "x"}).status_code == 401
    for _ in range(5):
        assert client.post("/api/auth/login", json={"email": "ana@acme.example.com", "password": "wrong"}).status_code == 401
    # Locked now, even with the right password.
    assert client.post("/api/auth/login", json={"email": "ana@acme.example.com", "password": PASSWORD}).status_code == 429

    outcomes = [(a.outcome, a.details.get("reason")) for a in audit_rows("auth.login")]
    assert outcomes[0] == ("success", None)
    assert ("failure", "unknown_user") in outcomes and ("failure", "bad_password+locked") in outcomes
    assert outcomes[-1] == ("denied", "locked")


def test_deactivation_and_role_change_revoke_tokens(client):
    uid = create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator")
    h = auth_headers(uid)
    assert client.get("/api/incidents", headers=h).status_code == 200
    client.patch(f"/api/admin/users/{uid}", json={"role": "read_only_auditor"})
    assert client.get("/api/incidents", headers=h).status_code == 401
    h = auth_headers(uid)
    client.patch(f"/api/admin/users/{uid}", json={"is_active": False})
    assert client.get("/api/incidents", headers=h).status_code == 401


def test_change_password(client):
    uid = create_user(client.tenant_id, "pw@acme.example.com", "read_only_auditor", PASSWORD)
    h = auth_headers(uid)
    assert client.post("/api/auth/password", json={"current_password": "nope", "new_password": "x" * 12}, headers=h).status_code == 403
    assert client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "short"}, headers=h).status_code == 422
    # Long enough but no number or symbol: the same rule as self-registration applies.
    r = client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "n" * 14}, headers=h)
    assert r.status_code == 422 and "number" in r.json()["detail"] and "symbol" in r.json()["detail"]
    new = "new-Password-2026"
    assert client.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": new}, headers=h).status_code == 204
    assert client.get("/api/auth/me", headers=h).status_code == 401  # old token revoked
    assert client.post("/api/auth/login", json={"email": "pw@acme.example.com", "password": new}).status_code == 200


# --- Tenant isolation ---------------------------------------------------------------------------

def test_incidents_are_invisible_to_other_tenants(client, other, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    mine = upload(client, log).json()
    b = other["tenant_admin"]

    assert client.get("/api/incidents").json()["total"] == 1
    assert client.get("/api/incidents", headers=b).json()["total"] == 0
    for method, path in [
        ("get", f"/api/incidents/{mine['id']}"), ("get", f"/api/incidents/{mine['id']}/log"),
        ("get", f"/api/incidents/{mine['id']}/analyses"), ("post", f"/api/incidents/{mine['id']}/analyze"),
        ("delete", f"/api/incidents/{mine['id']}"),
    ]:
        assert getattr(client, method)(path, headers=b).status_code == 404, path
    assert client.post(f"/api/incidents/{mine['id']}/resolve", json={"notes": "x"}, headers=b).status_code == 404

    # The same failure in another tenant is not "recurring" and other tenants' fixes never leak.
    client.post(f"/api/incidents/{mine['id']}/resolve", json={"notes": "Acme's private fix"})
    theirs = upload(client, log, headers=b).json()
    detail = client.get(f"/api/incidents/{theirs['id']}", headers=b).json()
    assert detail["fingerprint"] == mine["fingerprint"]
    assert detail["recurrence_count"] == 0 and detail["similar"] == []
    again = upload(client, log).json()
    assert client.get(f"/api/incidents/{again['id']}").json()["recurrence_count"] == 1


def test_connectors_are_tenant_scoped(client, other):
    body = {"name": "prod", "login_url": "https://dm-us.informaticacloud.com", "username": "svc", "secret_env": "IICS_X"}
    mine = client.post("/api/connectors", json=body).json()
    assert client.post("/api/connectors", json=body, headers=other["tenant_admin"]).status_code == 201  # same name, other tenant
    assert [c["id"] for c in client.get("/api/connectors").json()] == [mine["id"]]
    for method, path in [("post", f"/api/connectors/{mine['id']}/test"), ("get", f"/api/connectors/{mine['id']}/activity"),
                         ("delete", f"/api/connectors/{mine['id']}")]:
        assert getattr(client, method)(path, headers=other["tenant_admin"]).status_code == 404, path
    r = client.post(f"/api/connectors/{mine['id']}/import", json={"log_ids": ["1"]}, headers=other["tenant_admin"])
    assert r.status_code == 404


def test_tenant_switch_only_for_super_admin(client, other):
    upload(client, "ERROR: ORA-01017: invalid username/password; logon denied")
    assert client.get("/api/incidents", headers={**other["tenant_admin"], "X-Tenant-Id": str(client.tenant_id)}).status_code == 403
    assert audit_rows("tenant.cross_access_denied")[0].outcome == "denied"

    sa = auth_headers(create_user(other["tenant"], "root@platform.example.com", "super_admin"))
    assert client.get("/api/incidents", headers=sa).json()["total"] == 0
    assert client.get("/api/incidents", headers={**sa, "X-Tenant-Id": str(client.tenant_id)}).json()["total"] == 1


def test_users_and_audit_logs_are_tenant_scoped(client, other):
    emails = {u["email"] for u in client.get("/api/admin/users").json()}
    assert emails == {"admin@acme.example.com"}
    client.post("/api/incidents/paste", json={"text": "ERROR boom", "analyze": False})
    client.post("/api/incidents/paste", json={"text": "ERROR boom", "analyze": False}, headers=other["tenant_admin"])
    mine = client.get("/api/audit-logs").json()["items"]
    assert {e["actor_email"] for e in mine} == {"admin@acme.example.com"}
    # all_tenants is ignored for anyone but a Super Administrator
    assert client.get("/api/audit-logs", params={"all_tenants": True}).json()["total"] == len(mine)


# --- Role-based access ------------------------------------------------------------------------

def test_role_permissions(client, other):
    a = other
    paste = {"text": "ERROR: ORA-01017: invalid username/password; logon denied", "analyze": False}
    conn = {"name": "c", "login_url": "https://dm-us.informaticacloud.com", "username": "u", "secret_env": "IICS_X"}
    user = {"email": "new@globex.example.com", "role": "read_only_auditor"}

    # Read-only Auditor: reads, audit log; no changes.
    assert client.get("/api/incidents", headers=a["read_only_auditor"]).status_code == 200
    assert client.get("/api/audit-logs", headers=a["read_only_auditor"]).status_code == 200
    assert client.post("/api/incidents/paste", json=paste, headers=a["read_only_auditor"]).status_code == 403
    assert client.post("/api/connectors", json=conn, headers=a["read_only_auditor"]).status_code == 403

    # ETL Operations Operator: ingests and resolves; no connector setup, no deletes, no audit log.
    inc = client.post("/api/incidents/paste", json=paste, headers=a["etl_operations_operator"])
    assert inc.status_code == 201
    iid = inc.json()["id"]
    assert client.post(f"/api/incidents/{iid}/resolve", json={"notes": "fixed"}, headers=a["etl_operations_operator"]).status_code == 200
    assert client.delete(f"/api/incidents/{iid}", headers=a["etl_operations_operator"]).status_code == 403
    assert client.post("/api/connectors", json=conn, headers=a["etl_operations_operator"]).status_code == 403
    assert client.get("/api/audit-logs", headers=a["etl_operations_operator"]).status_code == 403

    # Data Engineering Analyst: also sets up connectors; no user management.
    assert client.post("/api/connectors", json=conn, headers=a["data_engineering_analyst"]).status_code == 201
    assert client.post("/api/admin/users", json=user, headers=a["data_engineering_analyst"]).status_code == 403
    assert client.delete(f"/api/incidents/{iid}", headers=a["data_engineering_analyst"]).status_code == 403

    # Tenant Administrator: users and deletes in its tenant; no tenants, no super admins.
    assert client.post("/api/admin/users", json=user, headers=a["tenant_admin"]).status_code == 201
    assert client.post("/api/admin/users", json={**user, "email": "x@globex.example.com", "role": "super_admin"},
                       headers=a["tenant_admin"]).status_code == 403
    assert client.get("/api/admin/tenants", headers=a["tenant_admin"]).status_code == 403
    assert client.post("/api/admin/tenants", json={"name": "X", "slug": "x"}, headers=a["tenant_admin"]).status_code == 403
    assert client.delete(f"/api/incidents/{iid}", headers=a["tenant_admin"]).status_code == 204

    denied = audit_rows("permission.denied")
    assert len(denied) >= 8 and all(d.outcome == "denied" for d in denied)
    assert {d.details["permission"] for d in denied} >= {"incidents:create", "connectors:manage", "users:manage", "tenants:manage"}


def test_admin_cannot_lock_themselves_out(client):
    me = client.get("/api/auth/me").json()["user"]["id"]
    assert client.patch(f"/api/admin/users/{me}", json={"is_active": False}).status_code == 422
    assert client.patch(f"/api/admin/users/{me}", json={"role": "read_only_auditor"}).status_code == 422


def test_super_admin_manages_tenants(client):
    sa = auth_headers(create_user(client.tenant_id, "root@platform.example.com", "super_admin"))
    t = client.post("/api/admin/tenants", json={"name": "Initech", "slug": "initech"}, headers=sa)
    assert t.status_code == 201
    tid = t.json()["id"]
    assert client.post("/api/admin/tenants", json={"name": "Dup", "slug": "initech"}, headers=sa).status_code == 409
    # Create the new tenant's admin by acting in that tenant.
    r = client.post("/api/admin/users", json={"email": "boss@initech.example.com", "role": "tenant_admin", "password": PASSWORD},
                    headers={**sa, "X-Tenant-Id": tid})
    assert r.status_code == 201 and r.json()["tenant_id"] == tid
    client.patch(f"/api/admin/tenants/{tid}", json={"is_active": False}, headers=sa)
    assert client.post("/api/auth/login", json={"email": "boss@initech.example.com", "password": PASSWORD}).status_code == 403
    actions = [r.action for r in audit_rows()]
    assert "tenant.create" in actions and "user.create" in actions and "tenant.update" in actions


# --- Audit trail ------------------------------------------------------------------------------

def test_changes_are_audited_and_audit_log_is_append_only(client, fixture_text):
    inc = upload(client, fixture_text("pc_workflow.log")).json()
    client.post(f"/api/incidents/{inc['id']}/resolve", json={"notes": "done"})
    client.delete(f"/api/incidents/{inc['id']}")
    entries = client.get("/api/audit-logs").json()["items"]
    actions = [e["action"] for e in entries]
    assert actions[:3] == ["incident.delete", "incident.resolve", "incident.create"]
    assert all(e["actor_email"] == "admin@acme.example.com" for e in entries[:3])
    assert entries[2]["target_id"] == inc["id"]

    from app.db import engine

    for stmt in ("UPDATE audit_logs SET action = 'x'", "DELETE FROM audit_logs"):
        with pytest.raises(Exception, match="append-only"):
            with engine().begin() as conn:
                conn.execute(text(stmt))


# --- Credential encryption ----------------------------------------------------------------------

def test_connector_password_is_encrypted_at_rest(client, fixture_text, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "k" * 40)
    get_settings.cache_clear()
    secret = "S3cret-IICS-password!"
    body = {"name": "enc", "login_url": "https://dm-us.informaticacloud.com", "username": "svc", "password": secret}
    r = client.post("/api/connectors", json=body)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["credential_source"] == "encrypted" and c["secret_env"] is None
    assert secret not in r.text and secret not in client.get("/api/connectors").text

    from app.db import engine

    with engine().begin() as conn:
        stored = conn.execute(text("SELECT secret_ciphertext, config::text FROM connectors WHERE id = :i"), {"i": c["id"]}).one()
    assert stored[0] and secret not in stored[0] and secret not in stored[1]
    assert secret not in json.dumps([list(r) for r in audit_rows()], default=str)

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ma/api/v2/user/login":
            seen.append(json.loads(request.content)["password"])
            return httpx.Response(200, json={"icSessionId": "abc", "serverUrl": "https://usw3.dm-us.informaticacloud.com/saas"})
        return httpx.Response(200)

    original = IICSClient.from_connector.__func__
    monkeypatch.setattr(IICSClient, "from_connector", classmethod(
        lambda cls, cfg, env, password=None: original(cls, cfg, env, transport=httpx.MockTransport(handler), password=password)))
    assert client.post(f"/api/connectors/{c['id']}/test").json()["ok"] is True
    assert seen == [secret]

    # Rotation: a new key first, the old one still decrypts.
    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "n" * 40 + "," + "k" * 40)
    get_settings.cache_clear()
    assert client.post(f"/api/connectors/{c['id']}/test").json()["ok"] is True
    # A wrong key fails clearly instead of sending garbage.
    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "z" * 40)
    get_settings.cache_clear()
    r = client.post(f"/api/connectors/{c['id']}/test")
    assert r.status_code == 422 and "enter it again" in r.json()["detail"]


def test_password_storage_needs_an_encryption_key(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.delenv("CROSSSIGHT_ENCRYPTION_KEY", raising=False)
    get_settings.cache_clear()
    body = {"name": "enc", "login_url": "https://x.example.com", "username": "svc", "password": "p"}
    r = client.post("/api/connectors", json=body)
    assert r.status_code == 422 and "CROSSSIGHT_ENCRYPTION_KEY" in r.json()["detail"]
    both = {**body, "secret_env": "IICS_X"}
    assert client.post("/api/connectors", json=both).status_code == 422


def test_security_headers(client):
    r = client.get("/api/health", headers={"x-forwarded-proto": "https"})
    assert r.headers["strict-transport-security"].startswith("max-age=")
    assert r.headers["x-content-type-options"] == "nosniff"


# --- Single sign-on -----------------------------------------------------------------------------

ISSUER = "https://idp.example.com"


@pytest.fixture
def idp(client, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.config import get_settings
    from app.security import oidc

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
    state = {"claims": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                                             "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks"})
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path == "/token":
            assert request.headers["authorization"].startswith("Basic ")
            form = parse_qs(request.content.decode())
            assert form["code"] == ["the-code"] and form["code_verifier"]
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": "crosssight", "iat": now, "exp": now + 300, **state["claims"]}
            return httpx.Response(200, json={"id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})})
        return httpx.Response(404)

    for k, v in {"OIDC_ISSUER": ISSUER, "OIDC_CLIENT_ID": "crosssight", "OIDC_CLIENT_SECRET": "s",
                 "OIDC_REDIRECT_URI": "https://api.example.com/api/auth/oidc/callback",
                 "FRONTEND_URL": "https://app.example.com"}.items():
        monkeypatch.setenv(f"CROSSSIGHT_{k}", v)
    get_settings.cache_clear()
    oidc._discovery_cache.clear()
    monkeypatch.setattr(oidc, "transport", httpx.MockTransport(handler))
    return state


def _sso(client, idp, claims, tamper_nonce=False):
    r = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["crosssight"]
    idp["claims"] = {"nonce": "wrong" if tamper_nonce else q["nonce"][0], **claims}
    return client.get("/api/auth/oidc/callback", params={"code": "the-code", "state": q["state"][0]}, follow_redirects=False)


def test_sso_signs_in_provisioned_users_only(client, idp):
    assert client.get("/api/auth/config").json()["sso_enabled"] is True
    uid = create_user(client.tenant_id, "sso.user@acme.example.com", "etl_operations_operator")

    r = _sso(client, idp, {"sub": "abc-123", "email": "SSO.User@acme.example.com", "email_verified": True})
    loc = r.headers["location"]
    assert loc.startswith("https://app.example.com/auth/callback#token=")
    token = loc.split("#token=")[1]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["user"]["id"] == str(uid) and me["user"]["sso_linked"]

    # Matched by subject afterwards, even if the e-mail changes at the provider.
    r = _sso(client, idp, {"sub": "abc-123", "email": "renamed@acme.example.com"})
    assert "#token=" in r.headers["location"]

    r = _sso(client, idp, {"sub": "zzz", "email": "stranger@acme.example.com"})
    assert "/login?error=" in r.headers["location"] and "not been added" in r.headers["location"].replace("%20", " ")
    r = _sso(client, idp, {"sub": "abc-123", "email": "sso.user@acme.example.com"}, tamper_nonce=True)
    assert "/login?error=" in r.headers["location"]
    r = client.get("/api/auth/oidc/callback", params={"code": "the-code", "state": "forged"}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"]

    outcomes = [(a.outcome, a.details.get("reason")) for a in audit_rows("auth.sso_login")]
    assert outcomes[0] == ("success", None) and ("denied", "not_provisioned") in outcomes
    assert ("failure", "state_mismatch") in outcomes


def test_sso_disabled_by_default(client):
    assert client.get("/api/auth/config").json()["sso_enabled"] is False
    r = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 302 and "/login?error=" in r.headers["location"]


# --- Bootstrap and migrations -------------------------------------------------------------------

def test_bootstrap_super_admin(client, monkeypatch):
    from app.config import get_settings
    from app.db import session_factory
    from app.security.bootstrap import bootstrap_super_admin

    monkeypatch.setenv("CROSSSIGHT_BOOTSTRAP_ADMIN_EMAIL", "Owner@Platform.example.com")
    monkeypatch.setenv("CROSSSIGHT_BOOTSTRAP_ADMIN_PASSWORD", PASSWORD)
    get_settings.cache_clear()
    with session_factory()() as db:
        assert bootstrap_super_admin(db) is not None
        assert bootstrap_super_admin(db) is None  # only while no Super Administrator exists
    r = client.post("/api/auth/login", json={"email": "owner@platform.example.com", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["me"]["user"]["role"] == "super_admin"
    assert r.json()["me"]["tenant"]["slug"] == "default"


def test_migration_downgrade_and_upgrade_keep_data(client):
    from app.db import downgrade, engine, migrate

    inc = client.post("/api/incidents/paste", json={"text": "ERROR: ORA-01017: invalid username/password", "analyze": False}).json()
    downgrade("0001_baseline")
    with engine().begin() as conn:
        cols = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'incidents'"))}
        assert "tenant_id" not in cols
        assert not conn.execute(text("SELECT to_regclass('tenants')")).scalar()
    migrate()
    with engine().begin() as conn:
        tenant = conn.execute(text("SELECT t.slug FROM incidents i JOIN tenants t ON t.id = i.tenant_id WHERE i.id = :i"), {"i": inc["id"]}).scalar()
    assert tenant == "default"  # pre-tenancy data lands in the Default tenant


def test_password_hashing():
    from app.security.passwords import hash_password, verify_password

    h = hash_password(PASSWORD)
    assert h.startswith("scrypt$") and PASSWORD not in h
    assert verify_password(PASSWORD, h) and not verify_password("nope", h)
    assert not verify_password(PASSWORD, None) and not verify_password(PASSWORD, "garbage")
    assert hash_password(PASSWORD) != h  # salted
    base64.b64decode(h.split("$")[-1])
