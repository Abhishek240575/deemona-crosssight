"""Incident Copilot: a conversation about one incident, grounded in that incident's own data."""

import json
import uuid

import pytest
from sqlalchemy import text

from app.api import assistant as assistant_api
from app.connectors.iics import ActivityEntry
from app.services import assistant, copilot

from .conftest import auth_headers, create_tenant, create_user


class FakeClaude:
    def __init__(self):
        self.calls = []
        self.cite = ["INC"]
        self.text = "The session failed on ORA-00001 [INC]."

    def __call__(self, system, messages):
        self.calls.append({"system": system, "messages": messages})
        ans = assistant.AssistantAnswer(answer=self.text, insufficient_evidence=False,
                                        citations=[assistant.Citation(ref=r, claim="x") for r in self.cite])
        return ans, "claude-opus-5-5", 900, 200

    def data(self) -> dict:
        content = self.calls[-1]["messages"][-1]["content"]
        return json.loads(content.split("<data>\n", 1)[1].split("\n</data>", 1)[0])


@pytest.fixture
def fake(monkeypatch):
    f = FakeClaude()
    monkeypatch.setattr(assistant_api, "answer_call", f)
    return f


def upload(client, text_, headers=None):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", text_.encode())}, data={"analyze": "false"},
                    headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def ask(client, question, incident_id=None, conversation_id=None, headers=None):
    return client.post("/api/assistant/ask", json={"question": question, "incident_id": incident_id,
                                                   "conversation_id": conversation_id}, headers=headers or {})


def sql(stmt, **p):
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text(stmt), p)


def test_copilot_conversation_is_about_one_incident(client, fixture_text, fake):
    log = fixture_text("pc_session_unique_constraint.log")
    old = upload(client, log)
    client.post(f"/api/incidents/{old['id']}/resolve", json={"notes": "Deduplicated the staging table."})
    inc = upload(client, log)
    other = upload(client, fixture_text("iics_connection_error.log"))

    r = ask(client, "Why did this job fail?", incident_id=inc["id"])
    assert r.status_code == 200, r.text
    conv = r.json()["conversation"]
    assert conv["incident_id"] == inc["id"] and conv["title"].endswith("Why did this job fail?")
    msg = r.json()["message"]
    assert msg["citations"] == [{"ref": "INC", "incident_id": inc["id"], "title": "This incident", "claim": "x"}]
    assert msg["warnings"] == []
    d = fake.data()
    assert d["incident"]["primary_error"]["code"] and d["incident"]["workflow"] == "wf_DAILY_CUSTOMER_LOAD"
    assert any(e["evidence_id"] == d["incident"]["primary_error"]["evidence_id"] for e in d["incident"]["error_lines_from_log"])
    assert d["sla"]["business_impact"] is None and "No SLA" in d["sla"]["why_unknown"]
    # Similar failures: the earlier, resolved occurrence with its fix; never the unrelated IICS incident.
    assert [s["label"] for s in d["similar_incidents"]] == ["I1"]
    assert d["similar_incidents"][0]["resolution_notes"] == "Deduplicated the staging table."
    assert other["title"] not in json.dumps(d)
    assert "Never infer a successful run" in fake.calls[-1]["system"]
    # The raw log is never sent: an INFO-only line from the log does not appear.
    assert "Initializing session" not in fake.calls[-1]["messages"][-1]["content"]

    # Follow-ups stay on the same incident and carry the history.
    fake.cite = ["I1", "I9"]
    fake.text = "It happened before [I1] [I9]."
    r2 = ask(client, "Show me similar failures.", conversation_id=conv["id"])
    assert r2.status_code == 200
    m2 = r2.json()["message"]
    assert [c["incident_id"] for c in m2["citations"]] == [old["id"]]
    assert any("I9" in w for w in m2["warnings"])
    assert len(fake.calls[-1]["messages"]) == 3  # earlier question, earlier answer, new question

    assert ask(client, "x", incident_id=other["id"], conversation_id=conv["id"]).status_code == 422
    listed = client.get("/api/assistant/conversations", params={"incident_id": inc["id"]}).json()
    assert [c["id"] for c in listed] == [conv["id"]]
    assert client.get("/api/assistant/conversations", params={"incident_id": other["id"]}).json() == []

    # The copilot uses the AI Assistant's token budget.
    used = sql("SELECT sum(input_tokens + output_tokens) FROM ai_usage_events WHERE purpose = 'assistant'").scalar_one()
    assert used == 2200


def test_last_successful_run_unknown_for_powercenter(client, fixture_text, fake):
    inc = upload(client, fixture_text("pc_session_unique_constraint.log"))
    r = ask(client, "What was the last successful run?", incident_id=inc["id"])
    runs = fake.data()["runs"]
    assert runs["last_successful_run"] is None and "only failed PowerCenter runs" in runs["why_unknown"]
    assert r.json()["message"]["run_history"]["last_successful_run"] is None


def _iics_incident(client, fixture_text):
    inc = upload(client, fixture_text("iics_connection_error.log"))
    cid = uuid.uuid4()
    sql("INSERT INTO connectors (id, tenant_id, name, platform, config, secret_env, enabled, auto_import, "
        "poll_interval_minutes, last_poll_imported, created_at) VALUES (:id, :t, 'prod', 'iics', "
        "'{\"login_url\": \"https://dm-us.informaticacloud.com\", \"username\": \"u\"}', 'X', true, false, 10, 0, now())",
        id=cid, t=client.tenant_id)
    sql("UPDATE incidents SET connector_id = :c, platform = 'iics', failed_at = '2026-12-01 03:00+00', "
        "facts = CAST(facts AS jsonb) || '{\"iics_task_id\": \"0123ABC\"}'::jsonb WHERE id = :i", c=cid, i=inc["id"])
    return inc


def entry(i, state, end):
    return ActivityEntry(id=f"log{i}", object_name="mt_x", task_type="MTT", run_id=str(i), state=state,
                         start_time_utc=end, end_time_utc=end, error_msg=None, raw={})


def test_last_successful_run_from_iics_activity_log(client, fixture_text, fake, monkeypatch):
    inc = _iics_incident(client, fixture_text)
    seen = []

    def lookup(conn, task_id):
        seen.append(task_id)
        return [entry(5, 3, "2026-12-01T03:00:00Z"), entry(4, 3, "2026-11-30T03:00:00Z"),
                entry(3, 1, "2026-11-29T03:00:00Z"), entry(2, 1, "2026-11-28T03:00:00Z"),
                entry(6, 1, "2026-12-02T03:00:00Z")]  # after the failure: ignored

    monkeypatch.setattr(copilot, "lookup_iics_runs", lookup)
    ask(client, "Why did it fail?", incident_id=inc["id"])
    assert seen == []  # not looked up unless asked about runs
    assert "Not looked up" in fake.data()["runs"]["why_unknown"]

    ask(client, "What was the last successful run?", incident_id=inc["id"])
    runs = fake.data()["runs"]
    assert seen == ["0123ABC"]
    assert runs["last_successful_run"]["run_id"] == "3" and runs["failed_runs_since_then"] == 2
    assert "IICS activity log" in runs["source"]

    monkeypatch.setattr(copilot, "lookup_iics_runs", lambda c, t: [entry(1, 3, "2026-11-30T03:00:00Z")])
    ask(client, "last successful run?", incident_id=inc["id"])
    assert fake.data()["runs"]["last_successful_run"] is None

    def boom(c, t):
        raise RuntimeError("login failed")

    monkeypatch.setattr(copilot, "lookup_iics_runs", boom)
    r = ask(client, "last successful run?", incident_id=inc["id"])
    assert r.status_code == 200 and "could not be read: login failed" in fake.data()["runs"]["why_unknown"]


def test_copilot_sla_block_and_ticket_prompt(client, fixture_text, fake):
    inc = upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post("/api/sla/policies", json={"platform": "powercenter", "pipeline_name": "wf_DAILY_CUSTOMER_LOAD",
                                           "criticality": "critical", "timezone": "UTC", "deadline": "06:00",
                                           "business_owner": "Finance Ops", "business_service": "Revenue dashboard"})
    fake.cite = ["SLA"]
    ask(client, "Generate ticket update for business team.", incident_id=inc["id"])
    sla = fake.data()["sla"]
    assert sla["business_owner"] == "Finance Ops" and sla["business_service"] == "Revenue dashboard"
    assert sla["sla_status"] in ("breached", "met", "at_risk", "on_track", "unknown")
    assert "non-technical business reader" in fake.calls[-1]["system"]


def test_copilot_is_tenant_scoped_and_role_checked(client, fixture_text, fake):
    inc = upload(client, fixture_text("pc_session_unique_constraint.log"))
    other = create_tenant("Globex", "globex")
    g = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert ask(client, "Why?", incident_id=inc["id"], headers=g).status_code == 404
    assert ask(client, "Why?", incident_id=str(uuid.uuid4())).status_code == 404
    auditor = auth_headers(create_user(client.tenant_id, "aud@acme.example.com", "read_only_auditor"))
    assert ask(client, "Why?", incident_id=inc["id"], headers=auditor).status_code == 200
    assert fake.calls and client.get("/api/assistant/copilot/suggestions").json()["suggestions"][2].startswith("What was the last")


def test_wants_run_history():
    assert copilot.wants_run_history("What was the last successful run?")
    assert copilot.wants_run_history("when did it last run OK? show run history")
    assert not copilot.wants_run_history("Why did this job fail?")
