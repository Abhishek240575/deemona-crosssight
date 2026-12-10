"""Pattern intelligence for repeated error codes: plain counting over the tenant's own incidents."""

from pathlib import Path

from sqlalchemy import text

from app.parsing.parser import parse_log

from .conftest import auth_headers, create_tenant, create_user

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
NO_LISTENER = (SAMPLES / "powercenter" / "01_session_db_connection_no_listener.log").read_text()
TABLESPACE = (SAMPLES / "powercenter" / "03_session_target_tablespace_full.log").read_text()


def paste(client, log, workflow=None, headers=None):
    body = {"text": log, "analyze": False, **({"workflow": workflow} if workflow else {})}
    r = client.post("/api/incidents/paste", json=body, headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def age(incident_id, days):
    from app.db import engine

    with engine().begin() as conn:
        conn.execute(text("UPDATE incidents SET created_at = now() - make_interval(days => :d) WHERE id = :id"),
                     {"d": days, "id": incident_id})


def test_parser_records_the_database_connection():
    assert parse_log(NO_LISTENER).facts["connection"] == "ORA_ERP_SRC"


def test_pattern_detail_counts_trend_jobs_systems_and_owner(client):
    # Five ORA-12541 failures: three on wf_NIGHTLY_GL, two on wf_AP_LOAD; one older than the period.
    ids = []
    for d in (50, 40, 10):
        ids.append(paste(client, NO_LISTENER)["id"])
        age(ids[-1], d)
    for d in (5, 2):
        ids.append(paste(client, NO_LISTENER, workflow="wf_AP_LOAD")["id"])
        age(ids[-1], d)
    old = paste(client, NO_LISTENER)["id"]
    age(old, 90)
    other = paste(client, TABLESPACE)["id"]
    age(other, 3)
    client.post(f"/api/incidents/{ids[0]}/resolve", json={"notes": "Restarted the ERP listener"})
    from app.db import engine

    with engine().begin() as conn:  # fixed 45 days ago; it came back four times since
        conn.execute(text("UPDATE incidents SET resolved_at = now() - interval '45 days' WHERE id = :id"), {"id": ids[0]})
    client.post("/api/sla/policies", json={
        "platform": "powercenter", "pipeline_name": "wf_NIGHTLY_GL", "criticality": "high", "timezone": "UTC",
        "deadline": "06:00", "business_owner": "Finance Ops", "business_service": "GL close"})

    d = client.get("/api/intelligence/patterns/detail", params={"code": "ORA-12541", "days": 60}).json()
    assert d["occurrences"] == 5 and d["as_underlying_code"] == 5 and d["as_primary_code"] == 0
    assert d["open"] == 4 and d["resolved"] == 1
    t = d["trend"]
    assert t["bucket_days"] == 7 and sum(b["occurrences"] for b in t["series"]) == 5
    assert (t["earlier"], t["recent"], t["change"]) == (2, 3, "rising")
    jobs = {j["pipeline"]: j for j in d["affected_jobs"]}
    assert jobs["wf_NIGHTLY_GL"]["incidents"] == 3 and jobs["wf_AP_LOAD"]["incidents"] == 2
    assert jobs["wf_NIGHTLY_GL"]["business_owner"] == "Finance Ops" and jobs["wf_AP_LOAD"]["business_owner"] is None
    assert jobs["wf_NIGHTLY_GL"]["sessions"] == ["s_m_LOAD_FACT_GL"]
    systems = {(s["kind"], s["name"]): s["incidents"] for s in d["affected_systems"]}
    assert systems[("Database connection", "ORA_ERP_SRC")] == 5 and systems[("Repository", "REP_DW_PROD")] == 5
    assert d["business_services"] == [{"service": "GL close", "incidents": 3}]
    assert d["recurring_owner"]["owner"] == "Finance Ops" and d["recurring_owner"]["incidents"] == 3
    assert d["incidents_without_owner"] == 2
    assert d["fixes"][0]["fix"] == "Restarted the ERP listener"
    assert d["occurrences_after_last_fix"] == 4
    assert old not in {i["id"] for i in d["incidents"]} and other not in {i["id"] for i in d["incidents"]}

    # The Informatica wrapper code is a pattern of its own.
    rr = client.get("/api/intelligence/patterns/detail", params={"code": "RR_4036", "days": 60}).json()
    assert rr["occurrences"] == 5 and rr["as_primary_code"] == 5

    # Short periods count per day.
    short = client.get("/api/intelligence/patterns/detail", params={"code": "ORA-12541", "days": 7}).json()
    assert short["trend"]["bucket_days"] == 1 and short["occurrences"] == 2 and len(short["trend"]["series"]) in (7, 8)

    assert client.get("/api/intelligence/patterns/detail", params={"code": "ORA-99999"}).status_code == 404

    lst = client.get("/api/intelligence/patterns", params={"days": 60}).json()["items"]
    codes = {x["code"]: x for x in lst}
    assert codes["ORA-12541"]["n"] == 5 and codes["ORA-12541"]["jobs"] == 2 and codes["ORA-12541"]["open"] == 4
    assert "ORA-01653" not in codes  # one occurrence only


def test_patterns_are_tenant_scoped_and_need_read_permission(client):
    paste(client, NO_LISTENER)
    paste(client, NO_LISTENER)
    other = create_tenant("Globex", "globex")
    g = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    assert client.get("/api/intelligence/patterns", headers=g).json()["items"] == []
    assert client.get("/api/intelligence/patterns/detail", params={"code": "ORA-12541"}, headers=g).status_code == 404
    auditor = auth_headers(create_user(client.tenant_id, "aud@acme.example.com", "read_only_auditor"))
    assert client.get("/api/intelligence/patterns/detail", params={"code": "ORA-12541"}, headers=auditor).status_code == 200
    assert client.get("/api/intelligence/patterns").status_code == 200
    assert client.get("/api/intelligence/patterns", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_recurring_owner_is_none_on_a_tie(client):
    for wf, owner in (("wf_A", "Finance"), ("wf_B", "Sales")):
        paste(client, NO_LISTENER, workflow=wf)
        client.post("/api/sla/policies", json={"platform": "powercenter", "pipeline_name": wf, "timezone": "UTC",
                                               "deadline": "06:00", "business_owner": owner})
    d = client.get("/api/intelligence/patterns/detail", params={"code": "ORA-12541"}).json()
    assert d["recurring_owner"] is None and {o["owner"] for o in d["owners"]} == {"Finance", "Sales"}
