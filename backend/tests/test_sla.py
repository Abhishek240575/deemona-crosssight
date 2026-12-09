"""SLA & Business Impact: deterministic calculations, RBAC, tenant isolation, audit, AI usage."""

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.analysis import analyzer
from app.services import impact, sla

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

UTC = timezone.utc
WF = "wf_DAILY_CUSTOMER_LOAD"  # named in pc_session_unique_constraint.log; primary error at 2024-03-15 02:15:01


def policy(**kw):
    base = dict(id=uuid.uuid4(), platform="powercenter", pipeline_name=WF, criticality="high", tz="Asia/Kolkata",
                window_start="02:00", window_end="03:00", deadline="06:00", at_risk_minutes=60, business_owner="Finance",
                business_owner_email=None, business_service="Daily revenue dashboard", escalation_rules=[])
    return sla.Policy(**{**base, **kw})


def row(**kw):
    base = dict(failed_at=None, recovered_at=None, resolved_at=None, created_at=datetime(2024, 3, 15, 0, 0, tzinfo=UTC),
                facts={}, primary_ts="2024-03-15 02:15:01")
    return {**base, **kw}


# --- pure calculations -----------------------------------------------------------------------------

def test_log_time_parsing():
    ist = ZoneInfo("Asia/Kolkata")
    assert sla.parse_log_time("2024-03-15 02:15:01", ist) == datetime(2024, 3, 14, 20, 45, 1, tzinfo=UTC)
    assert sla.parse_log_time("2024-06-02 04:00:12.104", ZoneInfo("UTC")).microsecond == 104000
    assert sla.parse_log_time("2024-06-02T04:00:12Z", ist) == datetime(2024, 6, 2, 4, 0, 12, tzinfo=UTC)
    assert sla.parse_log_time("Fri Mar 15 02:14:33 2024", ZoneInfo("UTC")).day == 15
    assert sla.parse_log_time("not a time", ist) is None and sla.parse_log_time(None, ist) is None


def test_deadline_same_day_and_overnight_window():
    p = policy()
    failed = sla.parse_log_time("2024-03-15 02:15:01", p.zone)
    start, dl = sla.deadline_for(p, failed)
    assert start.astimezone(p.zone).strftime("%Y-%m-%d %H:%M") == "2024-03-15 02:00"
    assert dl.astimezone(p.zone).strftime("%Y-%m-%d %H:%M") == "2024-03-15 06:00"

    night = policy(window_start="23:00", window_end="01:00", deadline="06:00")
    # Failed after midnight: run started 23:00 the previous day, deadline is 06:00 this morning.
    s, d = sla.deadline_for(night, sla.parse_log_time("2024-03-15 00:30:00", night.zone))
    assert s.astimezone(night.zone).strftime("%m-%d %H:%M") == "03-14 23:00"
    assert d.astimezone(night.zone).strftime("%m-%d %H:%M") == "03-15 06:00"
    # Failed before midnight: deadline is the next morning.
    _, d = sla.deadline_for(night, sla.parse_log_time("2024-03-14 23:40:00", night.zone))
    assert d.astimezone(night.zone).strftime("%m-%d %H:%M") == "03-15 06:00"

    no_window = policy(window_start=None, window_end=None, deadline="09:30")
    _, d = sla.deadline_for(no_window, sla.parse_log_time("2024-03-15 08:00:00", no_window.zone))
    assert d.astimezone(no_window.zone).strftime("%m-%d %H:%M") == "03-15 09:30"


def test_status_met_breached_at_risk_on_track_unknown():
    p = policy()
    deadline = datetime(2024, 3, 15, 0, 30, tzinfo=UTC)  # 06:00 IST
    assert sla.evaluate(row(recovered_at=deadline - timedelta(minutes=1)), p, deadline).status == "met"
    late = sla.evaluate(row(recovered_at=deadline + timedelta(minutes=45)), p, deadline)
    assert late.status == "breached" and late.minutes_late == 45
    assert sla.evaluate(row(), p, deadline - timedelta(minutes=30)).status == "at_risk"
    assert sla.evaluate(row(), p, deadline - timedelta(hours=2)).status == "on_track"
    assert sla.evaluate(row(), p, deadline + timedelta(minutes=1)).status == "breached"
    assert sla.evaluate(row(primary_ts=None), p, deadline).status == "unknown"
    assert sla.evaluate(row(), None, deadline).status is None  # no SLA, no status


def test_failure_time_preference_and_recovery_fallback():
    p = policy()
    recorded = datetime(2024, 3, 14, 20, 0, tzinfo=UTC)
    assert sla.evaluate(row(failed_at=recorded, facts={"failed_at_utc": "2024-03-14T21:00:00Z"}), p, recorded).failed_at_source == "recorded"
    ev = sla.evaluate(row(facts={"failed_at_utc": "2024-03-14T21:00:00Z"}), p, recorded)
    assert ev.failed_at_source == "iics_activity" and ev.failed_at == datetime(2024, 3, 14, 21, 0, tzinfo=UTC)
    ev = sla.evaluate(row(), p, recorded)
    assert ev.failed_at_source == "log" and ev.failed_at == datetime(2024, 3, 14, 20, 45, 1, tzinfo=UTC)
    resolved = datetime(2024, 3, 15, 1, 0, tzinfo=UTC)
    ev = sla.evaluate(row(resolved_at=resolved), p, resolved)
    assert ev.recovered_at_source == "resolved" and ev.ttr_minutes == pytest.approx(255 - 1 / 60)


def test_escalations_due():
    rules = [{"trigger": "minutes_after_failure", "minutes": 30, "notify": "ETL on-call"},
             {"trigger": "minutes_before_deadline", "minutes": 60, "notify": "Data platform lead"},
             {"trigger": "on_breach", "minutes": 0, "notify": "Finance owner"}]
    p = policy(escalation_rules=rules)
    failed = datetime(2024, 3, 14, 20, 45, 1, tzinfo=UTC)
    assert sla.evaluate(row(), p, failed + timedelta(minutes=10)).escalations_due == []
    due = sla.evaluate(row(), p, failed + timedelta(minutes=31)).escalations_due
    assert [e["notify"] for e in due] == ["ETL on-call"]
    due = sla.evaluate(row(), p, datetime(2024, 3, 15, 0, 0, tzinfo=UTC)).escalations_due  # 30 min before deadline
    assert [e["level"] for e in due] == [1, 2]
    due = sla.evaluate(row(), p, datetime(2024, 3, 15, 1, 0, tzinfo=UTC)).escalations_due
    assert [e["level"] for e in due] == [1, 2, 3]
    assert sla.evaluate(row(recovered_at=failed + timedelta(hours=1)), p, failed + timedelta(hours=5)).escalations_due == []


# --- API ------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), "claude-opus-5-5", 1000, 500))
    calls = []

    def fake_impact(system, user):
        calls.append(user)
        return (impact.ImpactExplanation(summary="The daily revenue dashboard is late.", affected=["Finance"],
                                         message_for_business_owner="Data is late.", unknowns=[]),
                "claude-opus-5-5", 800, 200)

    monkeypatch.setattr(impact, "_claude_call", fake_impact)
    return calls


def upload(client, text, headers=None):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", text.encode())}, data={"analyze": "false"},
                    headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


SLA_BODY = {"platform": "powercenter", "pipeline_name": WF, "criticality": "critical", "timezone": "Asia/Kolkata",
            "window_start": "02:00", "window_end": "03:00", "deadline": "06:00", "at_risk_minutes": 60,
            "business_owner": "Finance Ops", "business_owner_email": "finance@acme.example.com",
            "business_service": "Daily revenue dashboard",
            "escalation_rules": [{"trigger": "on_breach", "minutes": 0, "notify": "Finance Ops"}]}


def audit(action):
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text("SELECT outcome, tenant_id, details FROM audit_logs WHERE action = :a ORDER BY id"),
                            {"a": action}).all()


@pytest.fixture
def roles(client):
    return {r: auth_headers(create_user(client.tenant_id, f"{r}@acme.example.com", r))
            for r in ["data_engineering_analyst", "etl_operations_operator", "read_only_auditor"]}


def test_policy_crud_validation_and_audit(client):
    r = client.post("/api/sla/policies", json=SLA_BODY)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert r.json()["timezone"] == "Asia/Kolkata" and r.json()["escalation_rules"][0]["trigger"] == "on_breach"
    assert client.post("/api/sla/policies", json=SLA_BODY).status_code == 409
    for bad in ({"timezone": "Mars/Base"}, {"deadline": "25:00"}, {"window_start": "", "window_end": "03:00"},
                {"criticality": "urgent"}, {"escalation_rules": [{"trigger": "whenever", "notify": "x"}]}):
        assert client.post("/api/sla/policies", json={**SLA_BODY, "pipeline_name": "x", **bad}).status_code == 422, bad

    r = client.put(f"/api/sla/policies/{pid}", json={**SLA_BODY, "deadline": "07:00"})
    assert r.status_code == 200 and r.json()["deadline"] == "07:00"
    assert [p["id"] for p in client.get("/api/sla/policies").json()] == [pid]
    assert client.delete(f"/api/sla/policies/{pid}").status_code == 204
    assert client.get("/api/sla/policies").json() == []

    assert audit("sla.create")[0].details["pipeline"] == WF
    assert audit("sla.update")[0].details["changes"] == {"deadline": {"from": "06:00", "to": "07:00"}}
    assert len(audit("sla.delete")) == 1


def test_sla_rbac(client, roles):
    analyst, operator, auditor = roles["data_engineering_analyst"], roles["etl_operations_operator"], roles["read_only_auditor"]
    assert client.post("/api/sla/policies", json=SLA_BODY, headers=analyst).status_code == 201
    pid = client.get("/api/sla/policies").json()[0]["id"]
    for h in (operator, auditor):
        assert client.post("/api/sla/policies", json={**SLA_BODY, "pipeline_name": "x"}, headers=h).status_code == 403
        assert client.put(f"/api/sla/policies/{pid}", json=SLA_BODY, headers=h).status_code == 403
        assert client.delete(f"/api/sla/policies/{pid}", headers=h).status_code == 403
        assert client.get("/api/sla/policies", headers=h).status_code == 200
        assert client.get("/api/sla/summary", headers=h).status_code == 200
    denied = [a for a in audit("permission.denied") if a.details["permission"] == "sla:manage"]
    assert len(denied) == 6


def test_breach_recovery_mttd_mttr_and_repeat(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    client.post("/api/sla/policies", json=SLA_BODY)

    s = client.get(f"/api/sla/incidents/{a['id']}").json()
    assert s["failed_at_source"] == "log" and s["failed_at"].startswith("2024-03-14T20:45:01")
    assert s["deadline"].startswith("2024-03-15T00:30:00")  # 06:00 IST
    assert s["status"] == "breached" and s["escalations_due"][0]["notify"] == "Finance Ops"
    assert s["sla"]["business_service"] == "Daily revenue dashboard"

    # Recovered before the deadline: met.
    r = client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"recovered_at": "2024-03-15T05:15:01+05:30"})
    assert r.status_code == 200 and r.json()["status"] == "met"
    assert r.json()["time_to_recover_minutes"] == 180.0 and r.json()["escalations_due"] == []
    assert audit("incident.timeline_update")[0].details["recovered_at"]["to"].startswith("2024-03-14T23:45:01")
    # Recorded failure time wins over the log.
    r = client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"failed_at": "2024-03-15T02:45:01+05:30"})
    assert r.json()["failed_at_source"] == "recorded" and r.json()["time_to_recover_minutes"] == 150.0

    assert client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"failed_at": "2024-03-15T02:45:01"}).status_code == 422
    assert client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"failed_at": "2024-03-15T06:00:00+05:30"}).status_code == 422
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"recovered_at": future}).status_code == 422

    b = upload(client, log)  # same failure on the same pipeline: a repeat, still open and breached
    assert client.get(f"/api/sla/incidents/{b['id']}").json()["repeat"]["is_repeat"] is True

    summ = client.get("/api/sla/summary").json()
    assert summ["configured_slas"] == 1 and summ["incidents"] == 2
    assert summ["sla_status_counts"]["met"] == 1 and summ["sla_status_counts"]["breached"] == 1
    assert summ["sla_compliance_pct"] == 50.0
    assert summ["mttr"]["n"] == 1 and summ["mttr"]["mean_minutes"] == 150.0 and summ["mttr"]["using_resolved_time"] == 0
    assert summ["mttd"]["n"] == 2
    assert summ["repeat_failures"]["n"] == 1 and summ["repeat_failures"]["rate_pct"] == 50.0
    assert {x["incident_id"]: x["status"] for x in summ["open_on_sla_pipelines"]} == {b["id"]: "breached"}
    pipe = summ["pipelines"][0]
    assert pipe["pipeline"] == WF and pipe["has_sla"] and pipe["breached"] == 1 and pipe["compliance_pct"] == 50.0


def test_resolving_without_recovery_time_uses_resolved_time(client, fixture_text):
    a = upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "fixed"})
    summ = client.get("/api/sla/summary").json()
    assert summ["configured_slas"] == 0 and summ["sla_compliance_pct"] is None
    assert summ["mttr"]["n"] == 1 and summ["mttr"]["using_resolved_time"] == 1
    assert summ["sla_status_counts"]["breached"] == 0  # no SLA, no status


def test_tenant_isolation(client, fixture_text):
    a = upload(client, fixture_text("pc_session_unique_constraint.log"))
    pid = client.post("/api/sla/policies", json=SLA_BODY).json()["id"]
    other = create_tenant("Globex", "globex")
    g = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))

    assert client.get("/api/sla/policies", headers=g).json() == []
    assert client.put(f"/api/sla/policies/{pid}", json=SLA_BODY, headers=g).status_code == 404
    assert client.delete(f"/api/sla/policies/{pid}", headers=g).status_code == 404
    assert client.get(f"/api/sla/incidents/{a['id']}", headers=g).status_code == 404
    assert client.put(f"/api/sla/incidents/{a['id']}/timeline", json={"failed_at": None}, headers=g).status_code == 404
    assert client.post(f"/api/sla/incidents/{a['id']}/explain", headers=g).status_code == 404
    s = client.get("/api/sla/summary", headers=g).json()
    assert s["configured_slas"] == 0 and s["incidents"] == 0 and s["open_on_sla_pipelines"] == []

    # The same pipeline name in another tenant gets its own SLA; it does not apply to Acme's incident.
    assert client.post("/api/sla/policies", json={**SLA_BODY, "deadline": "09:00"}, headers=g).status_code == 201
    assert client.get(f"/api/sla/incidents/{a['id']}").json()["sla"]["deadline"] == "06:00"


def test_explain_impact_uses_claude_only_for_text_and_records_usage(client, fixture_text, fake_claude, roles):
    a = upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post("/api/sla/policies", json=SLA_BODY)
    assert client.post(f"/api/sla/incidents/{a['id']}/explain", headers=roles["read_only_auditor"]).status_code == 403

    r = client.post(f"/api/sla/incidents/{a['id']}/explain")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "breached"  # computed, not from Claude
    assert body["impact_explanation"]["summary"] == "The daily revenue dashboard is late."
    assert '"sla_status": "breached"' in fake_claude[0] and "Daily revenue dashboard" in fake_claude[0]
    assert client.get(f"/api/sla/incidents/{a['id']}").json()["impact_explanation"]["model"] == "claude-opus-5-5"

    from app.db import engine
    with engine().begin() as conn:
        u = conn.execute(text("SELECT purpose, status, input_tokens, output_tokens FROM ai_usage_events "
                              "WHERE purpose = 'impact_explanation'")).one()
    assert tuple(u) == ("impact_explanation", "succeeded", 800, 200)
    usage = client.get("/api/dashboard/ai-usage").json()
    assert usage["totals"]["input_tokens"] == 800
    assert audit("sla.impact_explained")[0].outcome == "success"


def test_dashboard_and_report_use_real_sla_data(client, fixture_text):
    d = client.get("/api/dashboard/overview").json()
    assert "SLA breaches and SLA compliance" in {n["metric"] for n in d["not_available"]}
    assert d["sla"]["configured_slas"] == 0 and d["sla"]["compliance_pct"] is None

    upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post("/api/sla/policies", json=SLA_BODY)
    d = client.get("/api/dashboard/overview").json()
    assert "SLA breaches and SLA compliance" not in {n["metric"] for n in d["not_available"]}
    assert d["sla"]["configured_slas"] == 1 and d["sla"]["breached_open_now"] == 1

    today = datetime.now(UTC).date().isoformat()
    rep = client.get("/api/reports/sla_performance", params={"format": "json", "start": today, "end": today}).json()
    comp = next(s for s in rep["sections"] if s["heading"] == "SLA compliance")
    assert comp["notice"] == "" and dict(comp["figures"])["Breached"] == "1"
    breaches = next(s for s in rep["sections"] if s["heading"] == "SLA breaches")["tables"][0]["rows"]
    assert breaches[0][0] == WF and breaches[0][2] == "Finance Ops"
    assert client.get("/api/reports/sla_performance", params={"format": "pdf", "start": today, "end": today}).status_code == 200


def test_migration_is_reversible(client):
    from app.db import downgrade, engine, migrate

    client.post("/api/sla/policies", json=SLA_BODY)
    downgrade("0003_ai_usage_ledger")
    with engine().begin() as conn:
        assert not conn.execute(text("SELECT to_regclass('pipeline_slas')")).scalar()
        cols = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'incidents'"))}
        assert not cols & {"failed_at", "recovered_at", "impact_explanation"}
    migrate()
    assert client.get("/api/sla/policies").json() == []
