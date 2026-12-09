"""Remediation: only fixed actions, approval required, four-eyes for production retries, RBAC, tenant
isolation, audit trail, failure handling and post-action verification. Webhooks and IICS are mocked."""

import json
import socket

import httpx
import pytest
from sqlalchemy import text

from app.services import remediation as svc
from app.services import webhooks

from .conftest import auth_headers, create_tenant, create_user

HOOK = "https://hooks.example.com/services/T000/B000/secret-token"
TICKET_HOOK = "https://tickets.example.com/api/now/import/incident"


@pytest.fixture
def world(client, monkeypatch, fixture_text):
    """Webhooks and IICS simulated; returns what they received."""
    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "k" * 40)
    monkeypatch.setenv("CROSSSIGHT_FRONTEND_URL", "https://app.example.com")
    monkeypatch.setenv("IICS_PW", "not-a-real-secret")
    get_settings.cache_clear()
    sent: list[dict] = []
    state = {"hook_status": 200, "job_status": 200, "run_state": None}

    def resolver(host, port, proto=0):
        ip = "10.0.0.5" if host.endswith(".internal") else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    def hook(request: httpx.Request) -> httpx.Response:
        sent.append({"url": str(request.url), "body": json.loads(request.content)})
        if request.url.host == "tickets.example.com":
            return httpx.Response(201, json={"result": {"number": "INC0012345"}})
        return httpx.Response(state["hook_status"], text="ok" if state["hook_status"] < 300 else "boom")

    def iics(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/ma/api/v2/user/login":
            return httpx.Response(200, json={"icSessionId": "abc", "serverUrl": "https://pod.example.com/saas"})
        if p == "/ma/api/v2/user/logout":
            return httpx.Response(200)
        if p == "/saas/api/v2/job":
            sent.append({"url": str(request.url), "body": json.loads(request.content)})
            if state["job_status"] != 200:
                return httpx.Response(state["job_status"], json={"error": {"message": "Task is already running"}})
            return httpx.Response(200, json={"@type": "job", "taskId": "0100000Z0000000000AB", "taskName": "mt_Load_Orders",
                                             "taskType": "MTT", "runId": 42})
        if p == "/saas/api/v2/activity/activityLog":
            assert request.url.params["taskId"] == "0100000Z0000000000AB" and request.url.params["runId"] == "42"
            if state["run_state"] is None:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{"id": "9001", "objectId": "0100000Z0000000000AB", "runId": 42,
                                              "state": state["run_state"], "endTimeUtc": "2026-12-09T10:00:00Z"}])
        return httpx.Response(404)

    monkeypatch.setattr(webhooks, "resolver", resolver)
    monkeypatch.setattr(webhooks, "transport", httpx.MockTransport(hook))
    monkeypatch.setattr(svc, "iics_transport", httpx.MockTransport(iics))

    # An IICS incident as the connector imports it (task id and type from the activity log).
    conn = client.post("/api/connectors", json={"name": "prod", "login_url": "https://dm-us.informaticacloud.com",
                                                "username": "svc", "secret_env": "IICS_PW"}).json()
    inc = client.post("/api/incidents/paste", json={"text": fixture_text("iics_connection_error.log"), "platform": "iics",
                                                    "analyze": False}).json()
    from app.db import engine
    with engine().begin() as c:
        c.execute(text("UPDATE incidents SET source = 'iics_api', connector_id = :c, severity = 'high', "
                       "facts = facts || CAST(:f AS jsonb) WHERE id = :i"),
                  {"c": conn["id"], "i": inc["id"], "f": json.dumps({"iics_task_id": "0100000Z0000000000AB", "iics_task_type": "MTT"})})
    return {"sent": sent, "state": state, "incident": inc["id"], "connector": conn["id"]}


def audit(action):
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text("SELECT outcome, tenant_id, details FROM audit_logs WHERE action = :a ORDER BY id"),
                            {"a": action}).all()


def headers_for(client, role, email=None):
    return auth_headers(create_user(client.tenant_id, email or f"{role}@acme.example.com", role))


def propose(client, world, action_type, params, headers=None):
    return client.post("/api/remediation/actions", json={"incident_id": world["incident"], "action_type": action_type,
                                                         "params": params, "reason": "test"}, headers=headers or {})


def test_settings_validate_encrypt_and_hide_webhooks(client, world):
    assert client.put("/api/remediation/settings", json={"support_webhook_url": "http://hooks.example.com/x"}).status_code == 422
    r = client.put("/api/remediation/settings", json={"support_webhook_url": "https://metadata.internal/latest"})
    assert r.status_code == 422 and "private" in r.json()["detail"]
    r = client.put("/api/remediation/settings", json={"webhook_format": "slack", "support_webhook_url": HOOK})
    assert r.status_code == 200 and r.json()["support_webhook_set"] and "secret-token" not in r.text
    from app.db import engine
    with engine().begin() as c:
        stored = c.execute(text("SELECT support_webhook_ciphertext FROM remediation_settings")).scalar()
    assert "secret-token" not in stored
    assert "secret-token" not in json.dumps([a.details for a in audit("remediation.settings")])
    assert client.post("/api/remediation/settings/test", params={"channel": "support"}).json()["ok"] is True
    assert world["sent"][-1]["body"]["text"].startswith("*[CrossSight] Test message*")
    op = headers_for(client, "etl_operations_operator")
    assert client.get("/api/remediation/settings", headers=op).status_code == 403


def test_recommendations_are_rule_based(client, world):
    recs = {r["action_type"]: r for r in client.get(f"/api/remediation/incidents/{world['incident']}/recommendations").json()["items"]}
    assert set(recs) == {"notify_support", "create_ticket", "escalate", "verify_configuration", "retry_job"}
    assert recs["notify_support"]["available"] is False and "webhook" in recs["notify_support"]["unavailable_reason"]
    assert recs["create_ticket"]["recommended"] and recs["create_ticket"]["params"]["priority"] == "P2"
    assert recs["retry_job"]["available"] and recs["retry_job"]["params"]["task_type"] == "MTT"
    assert recs["verify_configuration"]["params"]["checks"]


def test_retry_not_offered_where_the_api_does_not_support_it(client, world, fixture_text):
    pc = client.post("/api/incidents/upload", files={"file": ("s.log", fixture_text("pc_session_unique_constraint.log").encode())},
                     data={"analyze": "false"}).json()
    recs = {r["action_type"]: r for r in client.get(f"/api/remediation/incidents/{pc['id']}/recommendations").json()["items"]}
    assert recs["retry_job"]["available"] is False and "PowerCenter" in recs["retry_job"]["unavailable_reason"]
    r = client.post("/api/remediation/actions", json={"incident_id": pc["id"], "action_type": "retry_job",
                                                      "params": {"connector_id": world["connector"], "task_id": "x", "task_type": "MTT"}})
    assert r.status_code == 422
    from app.db import engine
    with engine().begin() as c:
        c.execute(text("UPDATE incidents SET facts = facts || '{\"iics_task_type\": \"TASKFLOW\"}'::jsonb WHERE id = :i"), {"i": world["incident"]})
    recs = {r["action_type"]: r for r in client.get(f"/api/remediation/incidents/{world['incident']}/recommendations").json()["items"]}
    assert recs["retry_job"]["available"] is False and "TASKFLOW" in recs["retry_job"]["unavailable_reason"]


def test_only_fixed_actions_and_parameters(client, world):
    for bad in [("run_sql", {"sql": "DROP TABLE x"}), ("shell", {"cmd": "rm -rf /"})]:
        assert propose(client, world, *bad).status_code == 422
    r = propose(client, world, "create_ticket", {"summary": "x", "priority": "P1", "sql": "DELETE FROM t"})
    assert r.status_code == 422  # unknown parameters are refused
    r = propose(client, world, "retry_job", {"connector_id": world["connector"], "task_id": "SOMETHING_ELSE", "task_type": "MTT"})
    assert r.status_code == 422 and "only re-run the task that failed" in r.json()["detail"]


def test_nothing_runs_without_approval_and_rejection_stops_it(client, world):
    client.put("/api/remediation/settings", json={"support_webhook_url": HOOK})
    a = propose(client, world, "notify_support", {"message": "Please look"}).json()
    assert a["status"] == "proposed" and world["sent"] == []
    assert propose(client, world, "notify_support", {}).status_code == 409  # one pending at a time
    r = client.post(f"/api/remediation/actions/{a['id']}/reject", json={"note": "duplicate"})
    assert r.json()["status"] == "rejected" and world["sent"] == []
    assert client.post(f"/api/remediation/actions/{a['id']}/approve", json={}).status_code == 409
    assert [e["kind"] for e in r.json()["events"]] == ["proposed", "rejected"]
    assert audit("remediation.reject")[0].details["note"] == "duplicate"


def test_notify_approve_execute_and_verify_delivery(client, world):
    client.put("/api/remediation/settings", json={"webhook_format": "teams", "support_webhook_url": HOOK})
    a = propose(client, world, "notify_support", {"message": "Orders load failed"}).json()
    r = client.post(f"/api/remediation/actions/{a['id']}/approve", json={"note": "ok"}).json()
    assert r["status"] == "verified" and r["verification"]["method"] == "delivery_acknowledged"
    card = world["sent"][-1]["body"]["attachments"][0]["content"]
    assert card["actions"][0]["url"].startswith("https://app.example.com/incidents/")
    assert any("Orders load failed" in b["text"] for b in card["body"])
    assert [e["kind"] for e in r["events"]] == ["proposed", "approved", "executing", "executed", "verified"]
    assert [x.details["action_type"] for x in audit("remediation.execute")] == ["notify_support"]


def test_failure_is_recorded_and_can_be_rerun_with_limit(client, world):
    client.put("/api/remediation/settings", json={"support_webhook_url": HOOK})
    world["state"]["hook_status"] = 500
    a = propose(client, world, "notify_support", {}).json()
    r = client.post(f"/api/remediation/actions/{a['id']}/approve", json={}).json()
    assert r["status"] == "failed" and "HTTP 500" in r["error"] and r["attempts"] == 1
    assert audit("remediation.execute")[0].outcome == "failure"
    op = headers_for(client, "etl_operations_operator")
    assert client.post(f"/api/remediation/actions/{a['id']}/rerun", headers=op).status_code == 403
    assert client.post(f"/api/remediation/actions/{a['id']}/rerun").json()["attempts"] == 2
    r = client.post(f"/api/remediation/actions/{a['id']}/rerun").json()
    assert r["attempts"] == 3 and r["status"] == "failed"
    assert client.post(f"/api/remediation/actions/{a['id']}/rerun").status_code == 409
    world["state"]["hook_status"] = 200


def test_ticket_and_escalation(client, world):
    client.put("/api/remediation/settings", json={"ticket_webhook_url": TICKET_HOOK})
    t1 = propose(client, world, "create_ticket", {"summary": "Orders load failing", "priority": "P2"}).json()
    t1 = client.post(f"/api/remediation/actions/{t1['id']}/approve", json={}).json()
    assert t1["ticket"] == "CS-1" and t1["verification"]["external_reference"] == "INC0012345"
    assert world["sent"][-1]["body"]["ticket"] == "CS-1"

    e = propose(client, world, "escalate", {"level": 2, "contact": "Data platform lead"}).json()
    e = client.post(f"/api/remediation/actions/{e['id']}/approve", json={}).json()
    assert e["status"] == "verified" and e["verification"]["escalation_level"] == 2 and e["verification"]["notified"] is False
    from app.db import engine
    with engine().begin() as c:
        assert c.execute(text("SELECT escalation_level FROM incidents WHERE id = :i"), {"i": world["incident"]}).scalar() == 2


def test_retry_needs_a_second_person_then_verifies_from_iics(client, world):
    analyst = headers_for(client, "data_engineering_analyst")
    params = client.get(f"/api/remediation/incidents/{world['incident']}/recommendations").json()["items"]
    params = next(r for r in params if r["action_type"] == "retry_job")["params"]
    a = propose(client, world, "retry_job", params, headers=analyst).json()

    r = client.post(f"/api/remediation/actions/{a['id']}/approve", json={}, headers=analyst)
    assert r.status_code == 403 and not any("/api/v2/job" in s["url"] for s in world["sent"])
    assert audit("remediation.approve")[0].details["reason"] == "same_person_as_requester"

    r = client.post(f"/api/remediation/actions/{a['id']}/approve", json={"note": "run it"}).json()  # tenant admin
    assert r["status"] == "executed" and r["result"]["run_id"] == "42"
    job = next(s for s in world["sent"] if s["url"].endswith("/api/v2/job"))
    assert job["body"] == {"@type": "job", "taskId": "0100000Z0000000000AB", "taskType": "MTT"}

    r = client.post(f"/api/remediation/actions/{a['id']}/verify", json={}).json()
    assert r["status"] == "executed" and r["events"][-1]["kind"] == "verification_pending"
    world["state"]["run_state"] = 3
    r = client.post(f"/api/remediation/actions/{a['id']}/verify", json={}).json()
    assert r["status"] == "verification_failed" and r["verification"]["state"] == 3


def test_retry_rejected_by_iics_is_a_failure(client, world):
    world["state"]["job_status"] = 403
    analyst = headers_for(client, "data_engineering_analyst")
    params = next(r for r in client.get(f"/api/remediation/incidents/{world['incident']}/recommendations").json()["items"]
                  if r["action_type"] == "retry_job")["params"]
    a = propose(client, world, "retry_job", params, headers=analyst).json()
    r = client.post(f"/api/remediation/actions/{a['id']}/approve", json={}).json()
    assert r["status"] == "failed" and "HTTP 403" in r["error"]


def test_configuration_check_is_verified_by_a_person(client, world):
    a = propose(client, world, "verify_configuration", {"checks": ["Check the DB listener"]}).json()
    a = client.post(f"/api/remediation/actions/{a['id']}/approve", json={}).json()
    assert a["status"] == "executed"
    assert client.post(f"/api/remediation/actions/{a['id']}/verify", json={}).status_code == 422
    op = headers_for(client, "etl_operations_operator")
    r = client.post(f"/api/remediation/actions/{a['id']}/verify", json={"outcome": "passed", "note": "listener up"}, headers=op).json()
    assert r["status"] == "verified" and r["verification"]["by"] == "etl_operations_operator@acme.example.com"


def test_rbac(client, world):
    op = headers_for(client, "etl_operations_operator")
    auditor = headers_for(client, "read_only_auditor")
    assert propose(client, world, "create_ticket", {"summary": "x"}, headers=auditor).status_code == 403
    a = propose(client, world, "create_ticket", {"summary": "x"}, headers=op).json()
    assert client.post(f"/api/remediation/actions/{a['id']}/approve", json={}, headers=op).status_code == 403
    assert client.post(f"/api/remediation/actions/{a['id']}/reject", json={}, headers=auditor).status_code == 403
    assert client.get("/api/remediation/actions", headers=auditor).json()["items"][0]["id"] == a["id"]
    other_op = headers_for(client, "etl_operations_operator", "op2@acme.example.com")
    assert client.post(f"/api/remediation/actions/{a['id']}/cancel", headers=other_op).status_code == 403
    assert client.post(f"/api/remediation/actions/{a['id']}/cancel", headers=op).json()["status"] == "cancelled"
    denied = {a.details["permission"] for a in audit("permission.denied")}
    assert {"remediation:propose", "remediation:approve"} <= denied


def test_tenant_isolation(client, world):
    a = propose(client, world, "create_ticket", {"summary": "x"}).json()
    other = create_tenant("Globex", "globex")
    g = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert client.get("/api/remediation/actions", headers=g).json()["items"] == []
    assert client.post(f"/api/remediation/actions/{a['id']}/approve", json={}, headers=g).status_code == 404
    assert client.get(f"/api/remediation/incidents/{world['incident']}/recommendations", headers=g).status_code == 404
    r = client.post("/api/remediation/actions", json={"incident_id": world["incident"], "action_type": "create_ticket",
                                                      "params": {"summary": "x"}}, headers=g)
    assert r.status_code == 404
    # Ticket numbers are per tenant.
    client.post(f"/api/remediation/actions/{a['id']}/approve", json={})
    assert client.get("/api/remediation/actions").json()["items"][0]["ticket"] == "CS-1"


def test_migration_is_reversible(client, world):
    from app.db import downgrade, engine, migrate

    propose(client, world, "create_ticket", {"summary": "x"})
    downgrade("0005_tenant_sso")
    with engine().begin() as c:
        assert not c.execute(text("SELECT to_regclass('remediation_actions')")).scalar()
        cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'incidents'"))}
        assert "escalation_level" not in cols
    migrate()
    assert client.get("/api/remediation/actions").json()["items"] == []
