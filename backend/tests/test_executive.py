"""Executive dashboards: counted from the tenant's rows, compared with the previous period, and
honest about what cannot be measured."""

import pytest
from sqlalchemy import text

from app.analysis import analyzer

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

WF = "wf_DAILY_CUSTOMER_LOAD"


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), "claude-opus-5-5", 1000, 500))


def upload(client, text_, headers=None):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", text_.encode())}, headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def sql(stmt, **p):
    from app.db import engine

    with engine().begin() as conn:
        conn.execute(text(stmt), p)


def ex(client, view, headers=None, **params):
    r = client.get("/api/dashboard/executive", params={"view": view, **params}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_tenant_reports_nothing_invented(client):
    for view in ("cio", "platform", "operations"):
        d = ex(client, view)
        assert d["headline"]["incidents"] == {"value": 0, "previous": 0, "delta": 0, "pct": None}
        assert d["headline"]["mttr_minutes"]["value"] is None and d["headline"]["sla_breaches"] is None
        metrics = {n["metric"] for n in d["not_measured"]}
        assert "SLA breaches avoided by CrossSight" in metrics and "SLA breaches and compliance" in metrics
        assert d["top_recurring_causes"] == [] and all(b["created"] == 0 for b in d["failure_trend"])
    assert client.get("/api/dashboard/executive", params={"view": "ceo"}).status_code == 422


def test_views_compare_with_previous_period(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    b = upload(client, log)
    c = upload(client, fixture_text("iics_connection_error.log"))
    old = upload(client, log)
    sql("UPDATE incidents SET created_at = now() - interval '100 days' WHERE id = :i", i=old["id"])
    # a failed at 02:15 IST and was recovered at 03:15, before the 06:00 IST deadline; b is still open and past it.
    client.post("/api/sla/policies", json={
        "platform": "powercenter", "pipeline_name": WF, "criticality": "critical", "timezone": "Asia/Kolkata",
        "window_start": "02:00", "deadline": "06:00", "business_owner": "Finance Ops",
        "business_service": "Daily revenue dashboard"})
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "dedup"})
    sql("UPDATE incidents SET failed_at = '2024-03-14 20:45:01+00', recovered_at = '2024-03-14 21:45:00+00' "
        "WHERE id = :i", i=a["id"])
    sql("UPDATE incidents SET failed_at = '2024-03-14 20:45:01+00', created_at = now() - interval '2 hours' WHERE id = :i", i=b["id"])

    cio = ex(client, "cio", days=90)
    h = cio["headline"]
    assert h["incidents"] == {"value": 3, "previous": 1, "delta": 2, "pct": 200.0}
    assert h["sla_breaches"]["value"] == 1 and h["recovered_before_deadline"]["value"] == 1
    assert cio["business_impact"]["breaches_by_owner"][0]["owner"] == "Finance Ops"
    assert cio["business_impact"]["breaches_by_owner"][0]["services"] == ["Daily revenue dashboard"]
    assert cio["ai_cost"]["current"]["calls"] == 4 and cio["ai_cost"]["current"]["estimated_cost_usd"] > 0
    assert {n["metric"] for n in cio["not_measured"]} >= {"SLA breaches avoided by CrossSight", "Cost of downtime in money"}
    assert sum(x["incidents"] for x in cio["top_recurring_causes"]) == 3
    assert sum(w["created"] for w in cio["failure_trend"]) == 3

    plat = ex(client, "platform", days=90)
    assert {p["platform"]: p["incidents"] for p in plat["by_platform"]} == {"powercenter": 2, "iics": 1}
    assert plat["fix_coverage"] == {"repeating_failures": 1, "with_recorded_fix": 1}
    assert plat["repeat_pipelines"][0]["pipeline"] == WF
    rcq = {q["evidence_status"]: q["incidents"] for q in plat["root_cause_quality"]}
    assert sum(rcq.values()) == 3 and rcq["confirmed"] >= 1

    ops = ex(client, "operations", days=90)
    assert ops["now"]["open"] == 3 and ops["now"]["sla_breached_open"] == 2  # b and the 100-day-old one
    assert b["id"] in {x["incident_id"] for x in ops["at_risk"]}
    assert {s["source"] for s in ops["by_source"]} == {"upload"}
    assert ops["now"]["awaiting_approval"] == 0
    assert c["id"]  # the IICS incident has no SLA and is counted but not in SLA figures


def test_cost_hidden_without_usage_permission_and_tenant_scoped(client, fixture_text):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    op = auth_headers(create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator"))
    d = ex(client, "cio", headers=op)
    assert "ai_cost" not in d and d["headline"]["incidents"]["value"] == 1
    other = create_tenant("Globex", "globex")
    g = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert ex(client, "cio", headers=g)["headline"]["incidents"]["value"] == 0
