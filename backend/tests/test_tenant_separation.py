"""Every route of the API against another tenant's records, against no sign-in, and against a read-only role.
The routes come from the application itself, so a new one that is not covered here makes a test fail."""

import json

import pytest
from sqlalchemy import text

from app.analysis import analyzer
from app.main import app

from .conftest import auth_headers, create_tenant, create_user
from .test_deployments import ask
from .test_mapping_repair import BASE, api, claude  # noqa: F401
from .test_mapping_validation import export, log, repair, test_ as prove  # noqa: F401

SHA = "0" * 64
MARK = "ACMEONLY"  # in names and texts of the first tenant, and nowhere else


def routes():
    out = []
    for path, ops in app.openapi()["paths"].items():
        out += [(m.upper(), path, {p["name"] for p in op.get("parameters", []) if p["in"] == "query" and p.get("required")}) for m, op in ops.items()]
    return sorted(out, key=lambda r: r[:2])


ROUTES = routes()
FILE = {"files": {"file": ("x.xml", BASE)}}
NOTE = {"json": {"note": "x"}}
REASON = {"json": {"reason": "x"}}


def bodies(w):
    """A request that would be accepted from the owner, so that a refusal can only come from the tenant check."""
    decision = {"json": {"deployment_id": w["deployment_id"], "sha256": SHA, "comment": "x"}}
    sla = {"platform": "powercenter", "pipeline_name": "x", "deadline": "06:00"}
    i, a, m, r, d, c, s = "/api/incidents/{incident_id}", "/api/remediation/actions/{action_id}", "/api/v1/mappings", "/api/v1/repairs/{repair_id}", "/api/v1/deployments/{deployment_id}", \
        "/api/connectors/{connector_id}", "/api/sla"
    return {
        ("POST", f"{i}/analyses/{{analysis_id}}/feedback"): {"json": {"verdict": "wrong", "reason": "x"}},
        ("POST", f"{i}/mapping-definition"): FILE, ("POST", f"{i}/resolve"): {"json": {"notes": "x"}},
        ("POST", f"{i}/validations"): {"json": {"check_key": "x", "outcome": "confirmed"}},
        ("POST", f"{i}/resolution"): {"json": {"confirmed_root_cause": "x", "applied_solution": "x", "outcome": "not_verified"}},
        ("POST", f"{a}/approve"): NOTE, ("POST", f"{a}/reject"): NOTE, ("POST", f"{a}/cancel"): NOTE, ("POST", f"{a}/rerun"): NOTE, ("POST", f"{a}/verify"): {"json": {"outcome": "passed"}},
        ("POST", f"{m}/versions/{{version_id}}/performance"): {"files": {"file": ("x.log", log())}},
        ("POST", f"{m}/{{asset_id}}/regression-cases"): {"json": {"name": "x", "transformation": "EXP_SALES", "port": "TOTAL", "expected_kind": "null"}},
        ("GET", f"{m}/versions/{{version_id}}/lineage"): {"params": {"transformation": "EXP_SALES", "port": "TOTAL"}},
        ("POST", f"{r}/test"): {**FILE, "data": {"kind": "import", "environment": "x", "not_production": "true"}},
        ("POST", f"{r}/approve"): decision, ("POST", f"{r}/reject"): decision,
        ("POST", f"{d}/start"): {**FILE, "data": {"time_zone": "UTC"}}, ("POST", f"{d}/result"): {**FILE, "data": {"time_zone": "UTC", "kind": "export"}},
        ("POST", f"{d}/fail"): REASON, ("POST", f"{d}/cancel"): REASON,
        ("PUT", f"{c}/credential"): {"json": {"password": "x"}}, ("PUT", f"{c}/auto-import"): {"json": {"enabled": True}}, ("POST", f"{c}/import"): {"json": {"log_ids": ["1"]}},
        ("PUT", f"{s}/policies/{{policy_id}}"): {"json": sla}, ("PUT", f"{s}/incidents/{{incident_id}}/timeline"): {"json": {}},
        ("PATCH", "/api/admin/users/{user_id}"): {"json": {"full_name": "x"}}, ("POST", "/api/admin/users/{user_id}/password"): {"json": {"password": "Another-pass-123!"}},
        ("PATCH", "/api/admin/tenants/{tenant_id}"): {"json": {"name": "x"}}, ("PUT", "/api/assistant/limits/{tenant_id}"): {"json": {"monthly_token_limit": 1}},
        ("POST", "/api/admin/registrations/{reg_id}/approve"): {"json": {"tenant_id": w["tenant_id"], "role": "read_only_auditor"}},
        ("POST", "/api/admin/registrations/{reg_id}/reject"): NOTE,
    }


@pytest.fixture
def world(api, repair, monkeypatch):  # noqa: F811
    """One of everything in the first tenant, and an administrator of a second one."""
    from app.db import session_factory
    from app.models import Analysis, AssistantConversation, AssistantMessage, User

    def no_claude(*a):
        raise analyzer.AnalysisError("not in this test")

    monkeypatch.setattr(analyzer, "_claude_call", no_claude)
    monkeypatch.setenv("IICS_X", "not-a-real-secret")
    ok = lambda r: (r.status_code < 300 or pytest.fail(r.text)) and r.json()  # noqa: E731
    w = {"tenant_id": str(api.tenant_id), "repair_id": repair["id"], "version_id": repair["proposed"]["id"], "asset_id": repair["mapping_id"]}
    text_ = log(mapping=f"m_{MARK}", end="completed with failure", extra=f"2027-01-02 10:00:00 : ERROR : (1 | WRITER_1_*_1) : (IS | IS_TEST) : node01 : WRT_8229 : ORA-00001: unique constraint ({MARK}.PK) violated\n").decode()
    w["incident_id"] = ok(api.post("/api/incidents/paste", json={"text": text_, "workflow": f"wf_{MARK}", "analyze": False}))["id"]
    ok(prove(api, repair, "import", export())), ok(prove(api, repair, "run", log()))
    w["deployment_id"] = ok(ask(api, repair, environment=f"{MARK} production"))["id"]
    w["case_id"] = ok(api.post(f"/api/v1/mappings/{w['asset_id']}/regression-cases", json={"name": MARK, "transformation": "EXP_SALES", "port": "TOTAL", "expected_kind": "null",
                                                                                         "inputs": {"AMOUNT_TXT": "1", "QTY": "1"}}))["id"]
    w["connector_id"] = ok(api.post("/api/connectors", json={"name": MARK, "login_url": "https://dm-us.informaticacloud.com", "username": "svc", "secret_env": "IICS_X"}))["id"]
    w["action_id"] = ok(api.post("/api/remediation/actions", json={"incident_id": w["incident_id"], "action_type": "verify_configuration", "params": {"checks": [MARK]}, "reason": MARK}))["id"]
    w["policy_id"] = ok(api.post("/api/sla/policies", json={"platform": "powercenter", "pipeline_name": f"wf_{MARK}", "deadline": "06:00", "business_owner": MARK}))["id"]
    token = ok(api.post("/api/ingestion/tokens", json={"name": MARK}))
    w["token_id"] = token["id"]
    w["job_id"] = ok(api.post("/api/ingest/v1/logs", files={"file": ("s.log", text_)}, headers={"Authorization": f"Bearer {token['token']}"}))["ingestion_id"]
    w["reg_id"] = w["tenant_id"]  # registrations belong to the platform, not to a tenant
    with session_factory()() as db:
        user = db.query(User).filter_by(tenant_id=api.tenant_id).one()
        a = Analysis(incident_id=w["incident_id"], status="failed", model="m", error=MARK)
        c = AssistantConversation(tenant_id=api.tenant_id, user_id=user.id, title=MARK)
        c.messages.append(AssistantMessage(role="user", content=MARK))
        db.add_all([a, c])
        db.commit()
        w |= {"user_id": str(user.id), "analysis_id": str(a.id), "conversation_id": str(c.id)}
    w["other"] = auth_headers(create_user(create_tenant("Other", "other"), "a@other.example.com", "tenant_admin"))
    w["other_token"] = ok(api.post("/api/ingestion/tokens", json={"name": "theirs"}, headers=w["other"]))["token"]
    return w


def snapshot(tenant_id):
    """Every row of the tenant, in every table that has one."""
    from app.db import engine
    from app.models import Base

    where = {"tenant_id": "tenant_id = :t", "incident_id": "incident_id IN (SELECT id FROM incidents WHERE tenant_id = :t)",
             "action_id": "action_id IN (SELECT id FROM remediation_actions WHERE tenant_id = :t)",
             "conversation_id": "conversation_id IN (SELECT id FROM assistant_conversations WHERE tenant_id = :t)", "user_id": "user_id IN (SELECT id FROM users WHERE tenant_id = :t)"}
    out = {}
    with engine().connect() as c:
        for t in Base.metadata.sorted_tables:
            if t.name not in ("audit_logs", "tenants"):
                rule = next(where[k] for k in where if k in t.c)  # a table that belongs to no tenant would fail here
                out[t.name] = sorted(c.execute(text(f"SELECT t::text FROM {t.name} t WHERE {rule}"), {"t": tenant_id}).scalars())  # noqa: S608
    return out


def test_no_record_can_be_read_or_changed_from_another_tenant(api, world):
    before = snapshot(api.tenant_id)
    empty = {k for k, v in before.items() if not v}
    assert empty <= {"analysis_feedback", "assistant_limits", "background_jobs", "deployment_approvals", "incident_resolutions", "password_reset_tokens",
                     "registration_requests", "remediation_settings", "tenant_sso", "rca_validation_results"}, empty
    send, tried, wrong = bodies(world), 0, []
    for method, path, needs in ROUTES:
        if "{" not in path or path == "/api/reports/{report_type}":
            continue
        kw = dict(send.get((method, path), {}))
        assert needs <= set(kw.get("params", {})), f"{method} {path} needs {needs}"
        headers = {"Authorization": f"Bearer {world['other_token']}"} if path.startswith("/api/ingest/v1") else world["other"]
        r = api.request(method, path.format(**world), headers=headers, **kw)
        platform_only = path.startswith(("/api/admin/tenants", "/api/admin/registrations", "/api/assistant/limits"))
        tried += 1
        if r.status_code != (403 if platform_only else 404) or MARK in r.text:
            wrong.append((method, path, r.status_code, r.text[:200]))
    assert wrong == [] and tried >= 65, tried
    assert snapshot(api.tenant_id) == before


def test_no_record_can_be_named_from_another_tenant(api, world):
    """Ids in a body or in a filter."""
    o, before = world["other"], snapshot(api.tenant_id)
    target = {"environment_kind": "non_production", "environment": "x", "repository": "x", "folder": "x", "comment": "x"}
    for path, body in (("/api/v1/repairs", {"version_id": world["version_id"]}), ("/api/v1/repairs/recommendation", {"version_id": world["version_id"]}),
                       ("/api/v1/deployments", {"repair_id": world["repair_id"], **target}), ("/api/v1/deployments", {"rollback_of": world["deployment_id"], "comment": "x"}),
                       ("/api/remediation/actions", {"incident_id": world["incident_id"], "action_type": "verify_configuration"}),
                       ("/api/assistant/ask", {"question": "why", "incident_id": world["incident_id"]}), ("/api/assistant/ask", {"question": "why", "conversation_id": world["conversation_id"]})):
        assert api.post(path, json=body, headers=o).status_code == 404, (path, body)
    for path, name in (("/api/v1/repairs", "mapping_id"), ("/api/v1/repairs", "incident_id"), ("/api/v1/deployments", "repair_id"), ("/api/remediation/actions", "incident_id"),
                       ("/api/assistant/conversations", "incident_id")):
        key = "asset_id" if name == "mapping_id" else name
        got = api.get(path, params={name: world[key]}, headers=o).json()
        assert (got if isinstance(got, list) else got["items"]) == [], path
    assert snapshot(api.tenant_id) == before


def test_lists_and_reports_show_nothing_of_another_tenant(api, world):
    ids = {v for k, v in world.items() if k.endswith("_id")}
    params = {"/api/pipelines/detail": {"platform": "powercenter", "name": f"wf_{MARK}"}, "/api/intelligence/patterns/detail": {"code": "TM_6020"},
              "/api/v1/mappings": {"q": "SALES"}, "/api/reports/{report_type}": {"format": "csv", "incident_id": world["incident_id"]}}
    seen = 0
    for method, path, _ in ROUTES:
        if method != "GET" or ("{" in path and path != "/api/reports/{report_type}") or path.startswith("/api/auth/oidc"):
            continue
        for p in [path] if "{" not in path else [f"/api/reports/{x['key']}" for x in api.get("/api/reports").json()]:
            kw = {"params": params.get(path, {})}
            mine, theirs = api.get(p, **kw), api.get(p, headers=world["other"], **kw)
            leaked = [x for x in {MARK, *ids} if x in theirs.text and x not in json.dumps(kw)]
            assert leaked == [], (p, leaked)
            assert theirs.status_code in (200, 403, 404), (p, theirs.text)
            seen += MARK in mine.text
    assert seen >= 8  # the owner does see the marked records, so their absence above means something


PUBLIC = {("GET", "/api/health"), ("GET", "/api/auth/config"), ("POST", "/api/auth/login"), ("GET", "/api/auth/oidc/login"), ("GET", "/api/auth/oidc/callback"),
          ("POST", "/api/auth/register"), ("POST", "/api/auth/password-reset/request"), ("POST", "/api/auth/password-reset/confirm")}


def test_everything_else_needs_a_sign_in(client):
    one = {k: "00000000-0000-0000-0000-000000000000" for _, p, _ in ROUTES for k in [x.split("}")[0] for x in p.split("{")[1:]]}
    for token in ("", "Bearer nonsense"):
        open_ = {(m, p) for m, p, _ in ROUTES if (m, p) not in PUBLIC and client.request(m, p.format(**one), headers={"Authorization": token}).status_code != 401}
        assert open_ == set()
    assert PUBLIC <= {(m, p) for m, p, _ in ROUTES}


OWN = {("POST", "/api/auth/logout"), ("POST", "/api/auth/logout-everywhere"), ("POST", "/api/auth/password"), ("DELETE", "/api/assistant/conversations/{conversation_id}")}
READS = {("POST", "/api/assistant/ask"), ("POST", "/api/v1/repairs/recommendation"), ("POST", "/api/v1/mappings/versions/{version_id}/performance")}  # store nothing but their own question


def test_a_read_only_user_can_change_nothing(api, world):
    auditor, send = auth_headers(create_user(api.tenant_id, "audit@acme.example.com", "read_only_auditor")), bodies(world)
    before = snapshot(api.tenant_id)
    for method, path, _ in ROUTES:
        if method == "GET" or (method, path) in PUBLIC | OWN | READS or path.startswith("/api/ingest/v1"):
            continue
        r = api.request(method, path.format(**world), headers=auditor, **send.get((method, path), {}))
        # Without a valid body FastAPI may answer 422, which also changes nothing; permissions are checked first.
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
    assert snapshot(api.tenant_id) == before
