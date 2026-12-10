"""Notifications after automatic investigations: evidence-first message to the support webhook, sent
once, only when switched on, failures recorded without affecting the investigation."""

import json
import socket

import httpx
import pytest
from sqlalchemy import text

from app.analysis import analyzer
from app.analysis.analyzer import AnalysisError
from app.services import webhooks

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

HOOK = "https://hooks.example.com/services/T000/B000/secret-token"
PUSH = "/api/ingest/v1/logs"


@pytest.fixture
def world(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_ENCRYPTION_KEY", "k" * 40)
    monkeypatch.setenv("CROSSSIGHT_FRONTEND_URL", "https://app.example.com")
    get_settings.cache_clear()
    state = {"sent": [], "hook_status": 200, "claude_error": None}

    def hook(request: httpx.Request) -> httpx.Response:
        state["sent"].append(json.loads(request.content))
        return httpx.Response(state["hook_status"], text="ok")

    def claude(system, user):
        if state["claude_error"]:
            raise state["claude_error"]
        return fake_analysis(), "claude-opus-5-5", 1000, 500

    monkeypatch.setattr(webhooks, "resolver", lambda h, p, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", p))])
    monkeypatch.setattr(webhooks, "transport", httpx.MockTransport(hook))
    monkeypatch.setattr(analyzer, "_claude_call", claude)
    state["token"] = client.post("/api/ingestion/tokens", json={"name": "pc"}).json()["token"]
    return state


def configure(client, fmt="slack", notify=True, repeats=False):
    r = client.put("/api/remediation/settings", json={"webhook_format": fmt, "support_webhook_url": HOOK,
                                                       "notify_auto_investigations": notify, "notify_repeats": repeats})
    assert r.status_code == 200, r.text
    return r.json()


def push(client, world, log, **form):
    return client.post(PUSH, files={"file": ("s.log", log.encode())}, data=form,
                       headers={"Authorization": f"Bearer {world['token']}"}).json()


def job(client):
    return client.get("/api/ingestion/jobs").json()["items"][0]


def test_evidence_first_message_after_analysis(client, world, fixture_text):
    s = configure(client)
    assert s["notify_auto_investigations"] is True and s["notify_repeats"] is False
    r = push(client, world, fixture_text("pc_session_unique_constraint.log"), environment="PROD", run_id="1")
    assert len(world["sent"]) == 1
    msg = world["sent"][0]["text"]
    lines = msg.split("\n")
    assert lines[0].startswith("*[CrossSight] ") and "failed" in lines[0]
    assert "Pipeline: wf_DAILY_CUSTOMER_LOAD" in msg and "PROD" in msg
    assert "Log line 11: " in msg and "ORA-00001" in msg  # the quoted log line comes before the interpretation
    assert msg.index("Log line 11") < msg.index("Root cause (confirmed by the log)")
    assert "First step: Deduplicate in the mapping (risk medium, needs approval)" in msg
    assert f"https://app.example.com/incidents/{r['incident_id']}" in msg
    assert job(client)["notified_at"] and job(client)["notify_error"] is None


def test_teams_and_generic_formats(client, world, fixture_text):
    configure(client, fmt="teams")
    push(client, world, fixture_text("pc_session_unique_constraint.log"), run_id="1")
    card = world["sent"][0]["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard" and any("Root cause" in b["text"] for b in card["body"])

    configure(client, fmt="generic")
    push(client, world, fixture_text("iics_connection_error.log"), run_id="2")
    g = world["sent"][1]
    assert g["event"] == "crosssight.auto_investigation" and g["status"] == "analyzed" and g["evidence_status"]


def test_nothing_is_sent_when_switched_off(client, world, fixture_text):
    configure(client, notify=False)
    push(client, world, fixture_text("pc_session_unique_constraint.log"))
    assert world["sent"] == [] and job(client)["notified_at"] is None


def test_repeats_only_when_asked(client, world, fixture_text):
    configure(client)
    log = fixture_text("pc_session_unique_constraint.log")
    push(client, world, log, run_id="1")
    push(client, world, log, run_id="2")  # same error: linked, not analysed, no message
    assert len(world["sent"]) == 1

    configure(client, repeats=True)
    first = client.get("/api/ingestion/jobs").json()["items"][-1]
    push(client, world, log, run_id="3")
    assert len(world["sent"]) == 2
    msg = world["sent"][1]["text"]
    assert "failed again" in msg and "not analysed again" in msg and "Earlier root cause" in msg
    assert first["incident_id"] in msg


def test_failed_and_budget_exhausted_are_reported(client, world, fixture_text, monkeypatch):
    configure(client)
    world["claude_error"] = AnalysisError("Claude credentials are missing or invalid (set ANTHROPIC_API_KEY).")
    push(client, world, fixture_text("pc_session_unique_constraint.log"), run_id="1")
    assert "The automatic investigation failed: Claude credentials" in world["sent"][0]["text"]

    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_AUTO_ANALYSIS_MONTHLY_TOKENS", "0")
    get_settings.cache_clear()
    push(client, world, fixture_text("iics_connection_error.log"), run_id="2")
    assert "budget is used up" in world["sent"][1]["text"]


def test_transient_retry_is_not_announced_until_final(client, world, fixture_text, monkeypatch):
    from app.config import get_settings
    from app.services import ingestion

    monkeypatch.setenv("CROSSSIGHT_INGEST_RETRY_BASE_SECONDS", "0")
    get_settings.cache_clear()
    configure(client)
    world["claude_error"] = AnalysisError("overloaded", transient=True)
    push(client, world, fixture_text("pc_session_unique_constraint.log"))
    assert world["sent"] == []
    world["claude_error"] = None
    ingestion.run_due()
    assert len(world["sent"]) == 1 and "Root cause" in world["sent"][0]["text"]


def test_webhook_failure_is_recorded_and_investigation_kept(client, world, fixture_text):
    configure(client)
    world["hook_status"] = 500
    r = push(client, world, fixture_text("pc_session_unique_constraint.log"))
    j = job(client)
    assert j["status"] == "analyzed" and j["notified_at"] is None and "HTTP 500" in j["notify_error"]
    assert client.get(f"/api/incidents/{r['incident_id']}").json()["status"] == "analyzed"
    from app.db import engine

    with engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM audit_logs WHERE action = 'ingest.notify_failed'")).scalar() == 1


def test_sent_once_and_again_after_a_retry(client, world, fixture_text):
    from app.services import ingest_notify

    configure(client)
    world["claude_error"] = AnalysisError("Claude API error 400: bad request")
    push(client, world, fixture_text("pc_session_unique_constraint.log"))
    j = job(client)
    ingest_notify.notify_job(j["id"])
    assert len(world["sent"]) == 1 and "failed" in world["sent"][0]["text"]
    world["claude_error"] = None
    assert client.post(f"/api/ingestion/jobs/{j['id']}/retry").status_code == 200
    assert len(world["sent"]) == 2 and "Root cause" in world["sent"][1]["text"]


def test_only_the_tenants_own_webhook_is_used(client, world, fixture_text):
    configure(client, notify=False)
    tb = create_tenant("Beta", "beta")
    hb = auth_headers(create_user(tb, "admin@beta.example.com", "tenant_admin"))
    client.put("/api/remediation/settings", headers=hb, json={"webhook_format": "slack", "support_webhook_url": HOOK.replace("T000", "TBBB"),
                                                              "notify_auto_investigations": True})
    push(client, world, fixture_text("pc_session_unique_constraint.log"))
    assert world["sent"] == []  # tenant A switched it off; B's webhook is never used for A


def test_operator_cannot_change_notification_settings(client, world):
    op = auth_headers(create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator"))
    assert client.put("/api/remediation/settings", json={"notify_auto_investigations": True}, headers=op).status_code == 403


def test_migration_is_reversible(client, world, fixture_text):
    from app.db import downgrade, engine, migrate

    configure(client)
    downgrade("0009_iics_auto_import")
    with engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM information_schema.columns WHERE column_name IN "
                              "('notify_auto_investigations', 'notify_repeats', 'notified_at', 'notify_error')")).scalar() == 0
    migrate()
    assert client.get("/api/remediation/settings").json()["notify_auto_investigations"] is False
