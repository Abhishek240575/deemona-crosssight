"""Investigations, Pipelines and Incident Intelligence: built only from the tenant's own rows."""

import pytest

from app.analysis import analyzer

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), "claude-opus-5-5", 1000, 500))


def upload(client, text, headers=None):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", text.encode())}, headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def test_empty_tenant(client):
    inv = client.get("/api/investigations").json()
    assert inv["items"] == [] and inv["total"] == 0 and inv["summary"]["total"] == 0
    p = client.get("/api/pipelines").json()
    assert p["items"] == [] and p["incidents_without_pipeline_name"] == 0 and "success rates" in p["note"]
    i = client.get("/api/intelligence").json()
    assert i["repeating_failures"] == [] and i["known_fixes_for_open_incidents"] == []
    assert i["category_trends"] == [] and i["open_with_weak_evidence"] == []


def test_investigations_list_runs_and_filters(client, fixture_text):
    a = upload(client, fixture_text("pc_session_unique_constraint.log"))
    upload(client, fixture_text("iics_connection_error.log"))
    assert client.post(f"/api/incidents/{a['id']}/analyze").status_code == 202

    inv = client.get("/api/investigations").json()
    assert inv["total"] == 3 and inv["summary"]["incidents"] == 2 and inv["summary"]["succeeded"] == 3
    mine = [x for x in inv["items"] if x["incident_id"] == a["id"]]
    assert sorted(x["run_number"] for x in mine) == [1, 2] and all(x["runs_for_incident"] == 2 for x in mine)
    assert all(x["model"] == "claude-opus-5-5" and x["root_cause"] for x in inv["items"])

    assert client.get("/api/investigations", params={"latest_only": True}).json()["total"] == 2
    assert client.get("/api/investigations", params={"status": "failed"}).json()["total"] == 0
    assert client.get("/api/investigations", params={"status": "bogus"}).status_code == 422
    cat = inv["items"][0]["category"]
    by_cat = client.get("/api/investigations", params={"category": cat}).json()
    assert by_cat["total"] >= 1 and all(x["category"] == cat for x in by_cat["items"])
    page = client.get("/api/investigations", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3 and len(page["items"]) == 1


def test_pipelines_group_and_detail(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    upload(client, log)
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "dedup the source"})
    client.post("/api/incidents/paste", json={"text": "ERROR boom", "analyze": False})

    p = client.get("/api/pipelines").json()
    assert p["incidents_without_pipeline_name"] == 1
    wf = next(x for x in p["items"] if x["name"] == "wf_DAILY_CUSTOMER_LOAD")
    assert wf["platform"] == "powercenter" and wf["incidents"] == 2 and wf["open"] == 1
    assert wf["distinct_failures"] == 1
    assert client.get("/api/pipelines", params={"q": "nomatch"}).json()["items"] == []

    d = client.get("/api/pipelines/detail", params={"name": wf["name"], "platform": "powercenter"}).json()
    assert len(d["incidents"]) == 2
    assert len(d["failures"]) == 1 and d["failures"][0]["n"] == 2 and d["failures"][0]["fix"] == "dedup the source"
    missing = client.get("/api/pipelines/detail", params={"name": "wf_NOPE", "platform": "powercenter"})
    assert missing.status_code == 404


def test_intelligence_known_fix_and_repeats(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "dedup the source"})
    b = upload(client, log)
    upload(client, fixture_text("iics_connection_error.log"))

    i = client.get("/api/intelligence").json()
    assert [k["id"] for k in i["known_fixes_for_open_incidents"]] == [b["id"]]
    assert i["known_fixes_for_open_incidents"][0]["fix"] == "dedup the source"
    rep = i["repeating_failures"]
    assert len(rep) == 1 and rep[0]["n"] == 2 and rep[0]["open"] == 1
    assert rep[0]["has_fix"] is True and rep[0]["recurred_after_fix"] is True
    assert rep[0]["latest_incident_id"] == b["id"]
    assert sum(t["recent"] for t in i["category_trends"]) == 3
    assert sum(c["n"] for c in i["error_codes"]) >= 2
    assert client.get("/api/intelligence", params={"days": 3}).status_code == 422


def test_insights_are_tenant_scoped(client, fixture_text):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    other = create_tenant("Globex", "globex")
    h = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert client.get("/api/investigations", headers=h).json()["total"] == 0
    assert client.get("/api/pipelines", headers=h).json()["items"] == []
    detail = client.get("/api/pipelines/detail", params={"name": "wf_DAILY_CUSTOMER_LOAD", "platform": "powercenter"},
                        headers=h)
    assert detail.status_code == 404
    assert client.get("/api/intelligence", headers=h).json()["repeating_failures"] == []


def test_auditor_can_read_insights(client):
    h = auth_headers(create_user(client.tenant_id, "auditor@acme.example.com", "read_only_auditor"))
    for path in ("/api/investigations", "/api/pipelines", "/api/intelligence"):
        assert client.get(path, headers=h).status_code == 200
    assert client.get("/api/investigations", headers={"Authorization": "Bearer nope"}).status_code == 401
