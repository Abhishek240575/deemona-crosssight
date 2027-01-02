"""The eight reports: real figures, PDF and CSV output, tenant scoping and CSV safety."""

import csv
import io

import pytest

from app.analysis import analyzer

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

TYPES = ["investigation", "daily_summary", "weekly_operational", "monthly_platform_health", "recurring_failures",
         "sla_performance", "root_cause_analysis", "remediation_effectiveness"]


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda system, user: (fake_analysis(), "claude-opus-5-5", 1000, 500))


def upload(client, text, headers=None):
    return client.post("/api/incidents/upload", files={"file": ("s.log", text.encode())}, headers=headers or {}).json()


def report(client, kind, fmt="json", headers=None, **params):
    return client.get(f"/api/reports/{kind}", params={"format": fmt, **params}, headers=headers or {})


def figures(rep, heading):
    s = next(s for s in rep["sections"] if s["heading"] == heading)
    return dict(s["figures"])


def table(rep, heading, i=0):
    return next(s for s in rep["sections"] if s["heading"] == heading)["tables"][i]


@pytest.fixture
def data(client, fixture_text):
    log = fixture_text("pc_session_unique_constraint.log")
    a = upload(client, log)
    client.post(f"/api/incidents/{a['id']}/resolve", json={"notes": "Deduplicated the source file."})
    b = upload(client, log)  # the same failure again, after the fix
    c = upload(client, fixture_text("iics_connection_error.log"))
    return {"a": a, "b": b, "c": c}


def test_catalogue(client):
    r = client.get("/api/reports").json()
    assert [t["key"] for t in r] == TYPES
    assert "SLA configured" in next(t for t in r if t["key"] == "sla_performance")["limitations"]


@pytest.mark.parametrize("kind", TYPES)
def test_every_report_renders_pdf_and_csv(client, data, kind):
    extra = {"incident_id": data["a"]["id"]} if kind == "investigation" else {}
    pdf = report(client, kind, "pdf", **extra)
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    assert "attachment;" in pdf.headers["content-disposition"]
    c = report(client, kind, "csv", **extra)
    assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(c.content.decode("utf-8-sig"))))
    assert rows[0][0] == "Report" and rows[2] == ["Tenant", "Acme"]


def test_daily_and_weekly_figures(client, data):
    d = report(client, "daily_summary").json()
    assert figures(d, "Summary") == {"New incidents": "3", "Resolved": "1", "Open at end of day": "2",
                                     "New critical or high": "3"}
    assert len(table(d, "Incidents logged")["rows"]) == 3
    assert figures(d, "AI usage")["Claude calls"] == "3"

    w = report(client, "weekly_operational").json()
    assert len(table(w, "Per day")["rows"]) == 7
    rep = table(w, "Repeating failures")["rows"]
    assert len(rep) == 1 and rep[0][2] == 2 and rep[0][4] == "yes"

    yesterday = report(client, "daily_summary", day="2020-01-01").json()
    assert figures(yesterday, "Summary")["New incidents"] == "0"


def test_time_zone_moves_day_boundaries(client, data):
    from datetime import datetime, timedelta, timezone

    today_utc = datetime.now(timezone.utc).date()
    # Kiritimati is UTC+14: its "yesterday" can still hold incidents created today in UTC, never the day before UTC yesterday.
    far = report(client, "daily_summary", tz="Pacific/Kiritimati", day=str(today_utc - timedelta(days=2))).json()
    assert figures(far, "Summary")["New incidents"] == "0"
    odd = report(client, "daily_summary", tz="Mars/Olympus").json()
    assert odd["period"].endswith("(UTC)") and "not recognised" in odd["data_notes"][0]
    assert report(client, "daily_summary", tz="Asia/Calcutta").json()["period"].endswith("(Asia/Calcutta)")
    # Legacy names that PostgreSQL may not know must still work everywhere (bucketing is done in Python).
    for kind in ("weekly_operational", "monthly_platform_health", "recurring_failures", "sla_performance",
                 "root_cause_analysis", "remediation_effectiveness"):
        assert report(client, kind, "pdf", tz="Asia/Calcutta").status_code == 200, kind
    assert report(client, "recurring_failures", start="2020-01-01", end="2026-01-01").status_code == 422


def test_investigation_report(client, data):
    r = report(client, "investigation", incident_id=data["a"]["id"]).json()
    assert r["subtitle"] == data["a"]["title"]
    assert figures(r, "Root cause")["Evidence status"] == "stated by log"
    assert figures(r, "Root cause")["Verification"] == "not verified"  # the log states it; nobody has checked it
    assert any(row[0] == "E11" for row in table(r, "Evidence timeline")["rows"])
    assert "Deduplicated" in next(s for s in r["sections"] if s["heading"] == "Resolution")["paragraphs"][0]
    assert report(client, "investigation").status_code == 422


def section(rep, heading):
    return next(s for s in rep["sections"] if s["heading"] == heading)


def test_rca_report_without_sla_says_impact_not_measured(client, data):
    r = report(client, "investigation", incident_id=data["b"]["id"]).json()
    assert r["title"] == "Incident RCA report"
    assert [s["heading"] for s in r["sections"]][:3] == ["Incident summary", "Business impact", "Timeline"]
    assert section(r, "Incident summary")["paragraphs"][0].startswith("Insert into DIM_CUSTOMER")
    assert section(r, "Business impact")["notice"].startswith("Not measured: no SLA is configured for pipeline wf_DAILY_CUSTOMER_LOAD")
    events = [row[1] for row in table(r, "Timeline")["rows"]]
    assert "Incident logged in CrossSight" in events and "Investigation completed" in events and "Job failed" in events
    prev = section(r, "Prevention recommendations")
    assert prev["paragraphs"][0] == "From the investigation: Add a duplicate check before the target"
    assert dict(prev["figures"]) == {"Same failure before this incident": "1", "Same failure since": "0"}
    assert any("happened 2 times in total" in x for x in prev["paragraphs"])
    assert table(r, "Resolution")["rows"] == [] and section(r, "Resolution")["paragraphs"] == ["Not resolved yet."]


def test_rca_report_with_sla_impact_and_remediation(client, data):
    client.post("/api/sla/policies", json={
        "platform": "powercenter", "pipeline_name": "wf_DAILY_CUSTOMER_LOAD", "criticality": "critical",
        "timezone": "Asia/Kolkata", "window_start": "02:00", "deadline": "06:00", "business_owner": "Finance Ops",
        "business_owner_email": "fin@acme.example.com", "business_service": "Daily revenue dashboard"})
    act = client.post("/api/remediation/actions", json={"incident_id": data["a"]["id"], "action_type": "verify_configuration",
                                                         "params": {"checks": ["source file has no duplicates"]},
                                                         "reason": "check", "source": "manual"})
    assert act.status_code == 201, act.text
    r = report(client, "investigation", incident_id=data["a"]["id"]).json()
    impact = figures(r, "Business impact")
    assert impact["Business owner"] == "Finance Ops (fin@acme.example.com)"
    assert impact["Depends on this data"] == "Daily revenue dashboard" and impact["Criticality"] == "critical"
    assert impact["SLA status"] in ("met", "breached") and "SLA deadline" in impact
    events = [row[1] for row in table(r, "Timeline")["rows"]]
    assert "SLA deadline" in events and "Incident marked resolved" in events
    assert any(e.startswith("Verify configuration") for e in events)
    acts = table(r, "Resolution")["rows"]
    assert len(acts) == 1 and acts[0][0] == "Verify the configuration"
    assert report(client, "investigation", "pdf", incident_id=data["a"]["id"]).content.startswith(b"%PDF")


def test_sla_report_without_slas_says_compliance_not_measured(client, data):
    r = report(client, "sla_performance").json()
    assert next(s for s in r["sections"] if s["heading"] == "SLA compliance")["notice"].startswith("Not measured")
    assert table(r, "Time to resolve by severity (logged to resolved)")["rows"][0][1] == 1


def test_remediation_effectiveness_detects_recurrence(client, data):
    r = report(client, "remediation_effectiveness").json()
    assert figures(r, "Summary") == {"Incidents resolved": "1", "Failure has not come back": "0",
                                     "Failure came back": "1", "Fix held": "0%"}


def test_recurring_and_root_cause(client, data):
    r = report(client, "recurring_failures").json()
    assert figures(r, "Summary")["Distinct repeating failures"] == "1"
    assert len(table(r, "Occurrences")["rows"]) == 2
    rc = report(client, "root_cause_analysis").json()
    assert figures(rc, "Summary")["With a completed investigation"] == "3"


def test_monthly_compares_previous_month(client, data):
    from datetime import datetime, timezone

    m = report(client, "monthly_platform_health", month=datetime.now(timezone.utc).strftime("%Y-%m")).json()
    assert figures(m, "Summary")["New incidents"].startswith("3 (previous month 0)")
    assert report(client, "monthly_platform_health", month="December").status_code == 422


def test_reports_are_tenant_scoped(client, data):
    other = create_tenant("Globex", "globex")
    h = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    d = report(client, "daily_summary", headers=h).json()
    assert d["tenant"] == "Globex" and figures(d, "Summary")["New incidents"] == "0"
    assert report(client, "investigation", headers=h, incident_id=data["a"]["id"]).status_code == 404


def test_cost_only_for_roles_that_see_usage(client, data):
    op = auth_headers(create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator"))
    d = report(client, "daily_summary", headers=op).json()
    assert all(s["heading"] != "AI usage" for s in d["sections"])


def test_csv_neutralises_formulas(client):
    # Workflow names come from uploads and source systems: untrusted. They end up in the title column.
    client.post("/api/incidents/paste", json={"text": "ERROR: boom", "workflow": '=HYPERLINK("http://evil.example","x")',
                                              "analyze": False})
    body = report(client, "daily_summary", "csv").content.decode("utf-8-sig")
    cells = [c for row in csv.reader(io.StringIO(body)) for c in row]
    assert not any(c.startswith("=") for c in cells)
    assert any(c.startswith("'=HYPERLINK") for c in cells)


def test_downloads_are_audited(client, data):
    report(client, "weekly_operational", "pdf")
    report(client, "weekly_operational", "json")  # previews are not
    entries = client.get("/api/audit-logs", params={"action": "report."}).json()["items"]
    assert len(entries) == 1 and entries[0]["details"]["format"] == "pdf"
