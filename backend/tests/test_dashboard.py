"""KPI and AI usage dashboards: real numbers from the tenant's rows, nothing else."""

import pytest

from app.analysis import analyzer

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

COST_PER_CALL = (1000 * 4.0 + 500 * 20.0) / 1_000_000  # claude-opus-5-5 list price


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    state = {"model": "claude-opus-5-5"}
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), state["model"], 1000, 500))
    return state


def upload(client, text, headers=None):
    return client.post("/api/incidents/upload", files={"file": ("s.log", text.encode())}, headers=headers or {}).json()


def test_empty_tenant_shows_zeros_not_made_up_numbers(client):
    d = client.get("/api/dashboard/overview", params={"days": 7}).json()
    assert d["totals"]["all_time"] == 0 and d["totals"]["open_now"] == 0
    assert d["resolution_time"]["n"] == 0 and d["resolution_time"]["median_hours"] is None
    assert len(d["daily"]) in (7, 8) and all(x["created"] == 0 for x in d["daily"])
    assert d["top_repeating_failures"] == []
    assert {n["metric"] for n in d["not_available"]} >= {"SLA breaches and SLA compliance"}
    u = client.get("/api/dashboard/ai-usage").json()
    assert u["totals"]["calls"] == 0 and u["totals"]["estimated_cost_usd"] == 0
    assert u["totals"]["avg_cost_per_call_usd"] is None


def test_overview_counts_real_incidents(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    upload(client, log)
    upload(client, fixture_text("iics_connection_error.log"))
    client.post("/api/incidents/paste", json={"text": "ERROR boom", "analyze": False})
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "dedup"})

    d = client.get("/api/dashboard/overview").json()
    t = d["totals"]
    assert t["all_time"] == 4 and t["created_in_window"] == 4
    assert t["resolved_in_window"] == 1 and t["open_now"] == 3
    assert t["not_analysed_now"] == 1
    assert d["analyses"] == {"total": 3, "succeeded": 3, "failed": 0}
    assert d["recurring"]["incidents_in_repeating_failures"] == 2
    top = d["top_repeating_failures"]
    assert len(top) == 1 and top[0]["count"] == 2 and top[0]["has_known_fix"] is True
    assert d["resolution_time"]["n"] == 1 and d["resolution_time"]["median_hours"] >= 0
    assert sum(x["created"] for x in d["daily"]) == 4 and sum(x["resolved"] for x in d["daily"]) == 1
    # The validator may downgrade "confirmed" when cited evidence ids don't exist in a log.
    statuses = {e["evidence_status"]: e["count"] for e in d["evidence_status"]}
    assert sum(statuses.values()) == 3 and statuses["confirmed"] >= 2
    assert sum(c["count"] for c in d["by_category"]) == 4
    assert {p["key"] for p in d["by_platform"]} == {"powercenter", "iics"}
    assert any(o["object"] == "wf_DAILY_CUSTOMER_LOAD" and o["count"] == 2 for o in d["top_objects"])


def test_dashboards_are_tenant_scoped(client, fixture_text):
    upload(client, fixture_text("pc_workflow.log"))
    other = create_tenant("Globex", "globex")
    h = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert client.get("/api/dashboard/overview", headers=h).json()["totals"]["all_time"] == 0
    assert client.get("/api/dashboard/ai-usage", headers=h).json()["totals"]["calls"] == 0
    # all_tenants is ignored for anyone but a Super Administrator
    assert client.get("/api/dashboard/ai-usage", params={"all_tenants": True}, headers=h).json()["scope"] == "tenant"

    upload(client, fixture_text("pc_workflow.log"), headers=h)
    sa = auth_headers(create_user(other, "root@platform.example.com", "super_admin"))
    u = client.get("/api/dashboard/ai-usage", params={"all_tenants": True}, headers=sa).json()
    assert u["scope"] == "all_tenants" and u["totals"]["calls"] == 2
    assert {t["tenant_name"]: t["calls"] for t in u["by_tenant"]} == {"Acme": 1, "Globex": 1}


def test_ai_cost_estimate_and_ledger_survives_deletion(client, fixture_text, fake_claude):
    a = upload(client, fixture_text("pc_workflow.log"))
    upload(client, fixture_text("iics_connection_error.log"))
    client.post(f"/api/incidents/{a['id']}/analyze")  # re-analysis is a second call for the same incident
    u = client.get("/api/dashboard/ai-usage").json()
    t = u["totals"]
    assert t["calls"] == 3 and t["input_tokens"] == 3000 and t["output_tokens"] == 1500
    assert t["estimated_cost_usd"] == pytest.approx(3 * COST_PER_CALL)
    assert t["incidents_analysed"] == 2
    assert t["avg_cost_per_incident_usd"] == pytest.approx(1.5 * COST_PER_CALL)
    assert u["by_model"][0]["model"] == "claude-opus-5-5"
    assert u["pricing"]["models"]["claude-opus-5-5"] == {"input": 4.0, "output": 20.0}
    assert sum(d["calls"] for d in u["daily"]) == 3

    client.delete(f"/api/incidents/{a['id']}")
    assert client.get("/api/dashboard/ai-usage").json()["totals"]["calls"] == 3

    fake_claude["model"] = "claude-unknown-9"
    upload(client, fixture_text("pc_workflow.log"))
    t = client.get("/api/dashboard/ai-usage").json()["totals"]
    assert t["unpriced_calls"] == 1 and t["estimated_cost_usd"] == pytest.approx(3 * COST_PER_CALL)


def test_failed_analysis_is_counted_without_tokens(client, fixture_text, monkeypatch):
    def boom(system, user):
        raise analyzer.AnalysisError("Claude credentials are missing")

    monkeypatch.setattr(analyzer, "_claude_call", boom)
    upload(client, fixture_text("pc_workflow.log"))
    u = client.get("/api/dashboard/ai-usage").json()["totals"]
    assert u["calls"] == 1 and u["succeeded"] == 0 and u["calls_without_usage"] == 1
    d = client.get("/api/dashboard/overview").json()
    assert d["analyses"]["failed"] == 1 and d["totals"]["analysis_failed_now"] == 1


def test_price_overrides(client, fixture_text, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("CROSSSIGHT_AI_PRICES", '{"claude-opus-5-5": [1, 2]}')
    get_settings.cache_clear()
    upload(client, fixture_text("pc_workflow.log"))
    t = client.get("/api/dashboard/ai-usage").json()["totals"]
    assert t["estimated_cost_usd"] == pytest.approx((1000 * 1 + 500 * 2) / 1_000_000)


def test_ai_usage_permissions(client):
    t = client.tenant_id
    for role, code in [("read_only_auditor", 200), ("etl_operations_operator", 403), ("data_engineering_analyst", 403)]:
        h = auth_headers(create_user(t, f"{role}@acme.example.com", role))
        assert client.get("/api/dashboard/ai-usage", headers=h).status_code == code, role
        assert client.get("/api/dashboard/overview", headers=h).status_code == 200


def test_ai_usage_before_any_usage_has_every_total(client):
    totals = client.get("/api/dashboard/ai-usage").json()["totals"]
    for k in ("calls", "succeeded", "calls_without_usage", "input_tokens", "output_tokens", "estimated_cost_usd"):
        assert totals[k] == 0, k


def test_ledger_backfill_migration(client, fixture_text):
    from sqlalchemy import text

    from app.db import downgrade, engine, migrate

    upload(client, fixture_text("pc_workflow.log"))
    downgrade("0002_enterprise_foundation")
    migrate()
    with engine().begin() as conn:
        n, tokens = conn.execute(text("SELECT count(*), sum(input_tokens) FROM ai_usage_events")).one()
    assert n == 1 and tokens == 1000
