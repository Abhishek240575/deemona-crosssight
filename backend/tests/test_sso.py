"""Per-tenant SSO with Okta and Microsoft Entra ID: settings, routing by e-mail domain, group-to-role
mapping, auto-provisioning, SSO-only, tenant isolation and audit. The identity providers are
simulated with signed ID tokens; no real Okta or Entra tenant is contacted."""

import json
import time
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import jwt
import pytest
from sqlalchemy import text

from .conftest import auth_headers, create_tenant, create_user

OKTA = "https://acme.okta.example.com/oauth2/default"
ENTRA = "https://login.microsoftonline.com/11111111-2222-3333-4444-555555555555/v2.0"
PASSWORD = "a-long-test-password-123"


@pytest.fixture
def idps(client, monkeypatch):
    """Two simulated providers. `state[issuer]` holds the claims the next token will carry."""
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.config import get_settings
    from app.security import oidc

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
    state = {"claims": {}, "reported_issuer": {}}
    by_host = {urlparse(i).netloc: i for i in (OKTA, ENTRA)}

    def handler(request: httpx.Request) -> httpx.Response:
        issuer = by_host[request.url.host]
        path = request.url.path[len(urlparse(issuer).path):]
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": state["reported_issuer"].get(issuer, issuer),
                                             "authorization_endpoint": f"{issuer}/authorize",
                                             "token_endpoint": f"{issuer}/token", "jwks_uri": f"{issuer}/keys"})
        if path == "/keys":
            return httpx.Response(200, json={"keys": [jwk]})
        if path == "/token":
            client_id = request.headers["authorization"]
            assert client_id.startswith("Basic ")
            now = int(time.time())
            aud = "okta-client" if issuer == OKTA else "entra-client"
            claims = {"iss": issuer, "aud": aud, "iat": now, "exp": now + 300, **state["claims"]}
            return httpx.Response(200, json={"id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})})
        return httpx.Response(404)

    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "k" * 40)
    monkeypatch.setenv("CROSSSIGHT_FRONTEND_URL", "https://app.example.com")
    get_settings.cache_clear()
    oidc._discovery_cache.clear()
    monkeypatch.setattr(oidc, "transport", httpx.MockTransport(handler))
    return state


OKTA_CFG = {"provider": "okta", "issuer": OKTA, "client_id": "okta-client", "client_secret": "okta-secret-value",
            "email_domains": ["acme.example.com"],
            "role_mapping": {"CrossSight-Analysts": "data_engineering_analyst", "CrossSight-Ops": "etl_operations_operator",
                             "CrossSight-Admins": "tenant_admin"}}
ENTRA_CFG = {"provider": "entra", "issuer": ENTRA, "client_id": "entra-client", "client_secret": "entra-secret-value",
             "email_domains": ["globex.example.com"],
             "role_mapping": {"aaaaaaaa-0000-0000-0000-000000000001": "read_only_auditor"}}


def audit(action):
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text("SELECT outcome, tenant_id, details FROM audit_logs WHERE action = :a ORDER BY id"),
                            {"a": action}).all()


def sso(client, idps, email, claims, tamper_nonce=False):
    r = client.get("/api/auth/oidc/login", params={"email": email}, follow_redirects=False)
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    if "/login?error=" in loc:
        return loc
    q = parse_qs(urlparse(loc).query)
    idps["claims"] = {"nonce": "wrong" if tamper_nonce else q["nonce"][0], **claims}
    r = client.get("/api/auth/oidc/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    return r.headers["location"]


def token_of(loc):
    assert "#token=" in loc, unquote(loc)
    return loc.split("#token=")[1]


@pytest.fixture
def globex(client):
    t = create_tenant("Globex", "globex")
    return {"tenant": t, "admin": auth_headers(create_user(t, "admin@globex.example.com", "tenant_admin"))}


# --- Settings -------------------------------------------------------------------------------------

def test_settings_secret_is_encrypted_write_only_and_audited(client, idps):
    r = client.put("/api/admin/sso", json=OKTA_CFG)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["client_secret_set"] and "client_secret" not in body and "okta-secret-value" not in r.text
    assert body["scopes"] == "openid email profile groups" and body["display_name"] == "Sign in with Okta"
    assert body["redirect_uri"].endswith("/api/auth/oidc/callback")
    from app.db import engine
    with engine().begin() as conn:
        stored = conn.execute(text("SELECT client_secret_ciphertext FROM tenant_sso")).scalar()
    assert stored and "okta-secret-value" not in stored

    # Updating without a secret keeps the stored one.
    r = client.put("/api/admin/sso", json={**OKTA_CFG, "client_secret": None, "sso_only": True})
    assert r.status_code == 200 and r.json()["sso_only"] is True
    with engine().begin() as conn:
        assert conn.execute(text("SELECT client_secret_ciphertext FROM tenant_sso")).scalar() == stored

    logs = audit("sso.configure")
    assert len(logs) == 2 and logs[0].details["changes"]["client_secret"] == "set"
    assert "okta-secret-value" not in json.dumps([l.details for l in logs])
    assert client.post("/api/admin/sso/test").json()["ok"] is True
    assert client.get("/api/auth/config").json()["sso_by_email"] is True


def test_settings_validation(client, idps, globex):
    bad = [
        {**ENTRA_CFG, "issuer": "https://login.microsoftonline.com/common/v2.0"},
        {**OKTA_CFG, "issuer": "http://acme.okta.example.com"},
        {**OKTA_CFG, "email_domains": ["not a domain"]},
        {**OKTA_CFG, "role_mapping": {"Everyone": "super_admin"}},  # SSO can never grant Super Administrator
        {**OKTA_CFG, "role_mapping": {"Ops": "etl_operations_operator", "ops": "read_only_auditor"}},
    ]
    for b in bad:
        assert client.put("/api/admin/sso", json=b).status_code == 422, b
    assert client.put("/api/admin/sso", json={**OKTA_CFG, "client_secret": None}).status_code == 422  # first save needs it
    assert client.put("/api/admin/sso", json=OKTA_CFG).status_code == 200
    # Another tenant cannot claim the same e-mail domain.
    r = client.put("/api/admin/sso", json={**ENTRA_CFG, "email_domains": ["acme.example.com"]}, headers=globex["admin"])
    assert r.status_code == 409


def test_settings_need_an_encryption_key(client, idps, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "")
    get_settings.cache_clear()
    r = client.put("/api/admin/sso", json=OKTA_CFG)
    assert r.status_code == 422 and "ENCRYPTION_KEY" in r.json()["detail"]


def test_only_admins_manage_sso(client, idps):
    client.put("/api/admin/sso", json=OKTA_CFG)
    for role in ("data_engineering_analyst", "etl_operations_operator", "read_only_auditor"):
        h = auth_headers(create_user(client.tenant_id, f"{role}@acme.example.com", role))
        assert client.get("/api/admin/sso", headers=h).status_code == 403
        assert client.put("/api/admin/sso", json=OKTA_CFG, headers=h).status_code == 403
        assert client.delete("/api/admin/sso", headers=h).status_code == 403
    assert len([a for a in audit("permission.denied") if a.details["permission"] == "sso:manage"]) == 9


def test_settings_are_tenant_scoped(client, idps, globex):
    client.put("/api/admin/sso", json=OKTA_CFG)
    assert client.get("/api/admin/sso", headers=globex["admin"]).json() == {
        "configured": False, "redirect_uri": client.get("/api/admin/sso").json()["redirect_uri"]}
    assert client.delete("/api/admin/sso", headers=globex["admin"]).status_code == 404
    assert client.get("/api/admin/sso").json()["configured"] is True


# --- Sign-in --------------------------------------------------------------------------------------

def test_okta_sign_in_maps_groups_to_roles_and_syncs_them(client, idps):
    client.put("/api/admin/sso", json=OKTA_CFG)
    uid = create_user(client.tenant_id, "dev@acme.example.com", "etl_operations_operator")
    old = auth_headers(uid)

    loc = sso(client, idps, "dev@acme.example.com", {"sub": "okta-1", "email": "dev@acme.example.com",
                                                     "groups": ["Everyone", "crosssight-analysts"]})
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_of(loc)}"}).json()
    assert me["user"]["role"] == "data_engineering_analyst" and me["user"]["sso_linked"]
    assert client.get("/api/auth/me", headers=old).status_code == 401  # role changed: old sessions revoked
    synced = audit("user.role_synced")
    assert synced[0].details == {"from": "etl_operations_operator", "to": "data_engineering_analyst", "via": "sso_groups"}

    # Most privileged mapped role wins.
    loc = sso(client, idps, "dev@acme.example.com", {"sub": "okta-1", "groups": ["CrossSight-Ops", "CrossSight-Admins"]})
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_of(loc)}"}).json()
    assert me["user"]["role"] == "tenant_admin"

    # Removed from every mapped group in Okta: refused on the next sign-in.
    loc = sso(client, idps, "dev@acme.example.com", {"sub": "okta-1", "groups": ["Everyone"]})
    assert "not in a group" in unquote(loc)
    assert ("denied", "no_mapped_group") in [(a.outcome, a.details.get("reason")) for a in audit("auth.sso_login")]
    ok = [a for a in audit("auth.sso_login") if a.outcome == "success"]
    assert ok[0].details["provider"] == "okta"


def test_entra_group_ids_overage_and_auto_provision(client, idps, globex):
    client.put("/api/admin/sso", json={**ENTRA_CFG, "auto_provision": True}, headers=globex["admin"])
    gid = "AAAAAAAA-0000-0000-0000-000000000001"  # Entra sends object ids; compared case-insensitively

    # Not provisioned, but in a mapped group and auto-provisioning is on: created as Read-only Auditor.
    loc = sso(client, idps, "new.person@globex.example.com",
              {"sub": "entra-oid-1", "preferred_username": "New.Person@globex.example.com", "name": "New Person", "groups": [gid]})
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_of(loc)}"}).json()
    assert me["user"]["email"] == "new.person@globex.example.com" and me["user"]["role"] == "read_only_auditor"
    assert me["tenant"]["id"] == str(globex["tenant"])
    assert audit("user.create")[-1].details == {"via": "sso_auto_provision", "role": "read_only_auditor"}

    # More than 200 groups: Entra omits them and points at Graph. Refused with a clear reason.
    loc = sso(client, idps, "new.person@globex.example.com",
              {"sub": "entra-oid-1", "_claim_names": {"groups": "src1"}, "_claim_sources": {"src1": {"endpoint": "x"}}})
    assert "too many groups" in unquote(loc)

    # Without a mapped group nobody is auto-created.
    loc = sso(client, idps, "other@globex.example.com", {"sub": "entra-oid-2", "email": "other@globex.example.com", "groups": []})
    assert "/login?error=" in loc


def test_without_auto_provision_users_must_exist(client, idps):
    client.put("/api/admin/sso", json={**OKTA_CFG, "role_mapping": {}})
    loc = sso(client, idps, "ghost@acme.example.com", {"sub": "okta-9", "email": "ghost@acme.example.com"})
    assert "not been added" in unquote(loc)
    # With no mapping, roles stay as set in CrossSight.
    create_user(client.tenant_id, "kept@acme.example.com", "read_only_auditor")
    loc = sso(client, idps, "kept@acme.example.com", {"sub": "okta-8", "email": "kept@acme.example.com", "groups": ["CrossSight-Admins"]})
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_of(loc)}"}).json()
    assert me["user"]["role"] == "read_only_auditor"


def test_a_tenant_idp_cannot_sign_in_another_tenants_user(client, idps, globex):
    client.put("/api/admin/sso", json=OKTA_CFG)
    client.put("/api/admin/sso", json={**ENTRA_CFG, "role_mapping": {}}, headers=globex["admin"])
    create_user(client.tenant_id, "victim@acme.example.com", "tenant_admin")
    # Globex's Entra asserts an Acme address: refused, Acme's user is untouched.
    loc = sso(client, idps, "someone@globex.example.com", {"sub": "evil", "email": "victim@acme.example.com"})
    assert "/login?error=" in loc
    assert ("denied", "other_tenant") in [(a.outcome, a.details.get("reason")) for a in audit("auth.sso_login")]


def test_sso_only_blocks_passwords_except_super_admin(client, idps):
    create_user(client.tenant_id, "pw@acme.example.com", "etl_operations_operator", PASSWORD)
    create_user(client.tenant_id, "root@acme.example.com", "super_admin", PASSWORD)
    assert client.post("/api/auth/login", json={"email": "pw@acme.example.com", "password": PASSWORD}).status_code == 200
    client.put("/api/admin/sso", json={**OKTA_CFG, "sso_only": True})
    r = client.post("/api/auth/login", json={"email": "pw@acme.example.com", "password": PASSWORD})
    assert r.status_code == 403 and "single sign-on" in r.json()["detail"]
    assert client.post("/api/auth/login", json={"email": "root@acme.example.com", "password": PASSWORD}).status_code == 200
    # A wrong password is still just a wrong password (SSO-only is not revealed).
    assert client.post("/api/auth/login", json={"email": "pw@acme.example.com", "password": "nope-nope-nope"}).status_code == 401
    client.put("/api/admin/sso", json={**OKTA_CFG, "client_secret": None, "enabled": False, "sso_only": True})
    assert client.post("/api/auth/login", json={"email": "pw@acme.example.com", "password": PASSWORD}).status_code == 200


def test_super_admin_role_is_never_changed_by_groups(client, idps):
    client.put("/api/admin/sso", json=OKTA_CFG)
    create_user(client.tenant_id, "root@acme.example.com", "super_admin")
    loc = sso(client, idps, "root@acme.example.com", {"sub": "okta-root", "email": "root@acme.example.com", "groups": []})
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_of(loc)}"}).json()
    assert me["user"]["role"] == "super_admin"


def test_unknown_domain_disabled_config_and_issuer_mismatch(client, idps):
    loc = client.get("/api/auth/oidc/login", params={"email": "a@nowhere.example.com"}, follow_redirects=False).headers["location"]
    assert "No single sign-on" in unquote(loc)
    client.put("/api/admin/sso", json=OKTA_CFG)
    idps["reported_issuer"][OKTA] = "https://attacker.example.com"
    from app.security import oidc
    oidc._discovery_cache.clear()
    loc = client.get("/api/auth/oidc/login", params={"email": "a@acme.example.com"}, follow_redirects=False).headers["location"]
    assert "/login?error=" in loc and "issuer" in unquote(loc)
    assert client.post("/api/admin/sso/test").json()["ok"] is False
    idps["reported_issuer"].clear()
    oidc._discovery_cache.clear()
    create_user(client.tenant_id, "n@acme.example.com", "read_only_auditor")
    loc = sso(client, idps, "n@acme.example.com", {"sub": "x", "email": "n@acme.example.com", "groups": ["CrossSight-Ops"]},
              tamper_nonce=True)
    assert "/login?error=" in loc


def test_migration_is_reversible(client, idps):
    from app.db import downgrade, engine, migrate

    client.put("/api/admin/sso", json=OKTA_CFG)
    downgrade("0004_sla_business_impact")
    with engine().begin() as conn:
        assert not conn.execute(text("SELECT to_regclass('tenant_sso')")).scalar()
    migrate()
    assert client.get("/api/admin/sso").json()["configured"] is False
