import httpx
import pytest

from app.analysis import analyzer
from app.connectors.iics import IICSClient

from .fakes import fake_analysis


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    calls = []

    def call(system, user):
        calls.append(user)
        r = fake_analysis()
        r.verification_checks = r.verification_checks[:1]
        return r, "claude-opus-5-5", 1200, 800

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return calls


def upload(client, text, name="s.log", **form):
    return client.post("/api/incidents/upload", files={"file": (name, text.encode())}, data=form)


def test_upload_parses_and_analyzes(client, fixture_text, fake_claude):
    r = upload(client, fixture_text("pc_session_unique_constraint.log"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["platform"] == "powercenter"
    assert body["workflow"] == "wf_DAILY_CUSTOMER_LOAD"
    assert body["primary_evidence_id"] == "E11"
    assert body["preliminary_category"] == "database_constraint"
    assert any(e["evidence_id"] == "E11" and e["line_start"] == 11 for e in body["events"])

    # background analysis has run by the time TestClient returns
    detail = client.get(f"/api/incidents/{body['id']}").json()
    assert detail["status"] == "analyzed"
    assert detail["severity"] == "high"
    assert detail["latest_analysis"]["result"]["category"] == "database_constraint"
    assert detail["latest_analysis"]["input_tokens"] == 1200
    assert len(fake_claude) == 1


def test_recurrence_and_similar_incidents(client, fixture_text):
    text = fixture_text("pc_session_unique_constraint.log")
    first = upload(client, text).json()
    client.post(f"/api/incidents/{first['id']}/resolve", json={"notes": "Source sent duplicate rows; deduplicated."})
    second = upload(client, text.replace("02:15:01", "04:00:00").replace("48213", "50001")).json()
    other = upload(client, text.replace("PK_DIM_CUSTOMER", "PK_DIM_CUSTOMER_V2")).json()

    detail = client.get(f"/api/incidents/{second['id']}").json()
    assert detail["fingerprint"] == first["fingerprint"]
    assert detail["recurrence_count"] == 1  # `other` has a different fingerprint
    ids = [s["id"] for s in detail["similar"]]
    assert first["id"] in ids and other["id"] in ids
    top = detail["similar"][0]
    assert top["id"] == first["id"] and top["exact_match"] and top["resolution_notes"]

    listing = client.get("/api/incidents", params={"fingerprint": first["fingerprint"]}).json()
    assert listing["total"] == 2


def test_similar_incidents_reach_the_prompt(client, fixture_text, fake_claude):
    text = fixture_text("pc_session_unique_constraint.log")
    first = upload(client, text).json()
    client.post(f"/api/incidents/{first['id']}/resolve", json={"notes": "Deduplicated source file."})
    upload(client, text)
    assert "Deduplicated source file." in fake_claude[-1]
    assert "<similar_incidents>" in fake_claude[-1]


def test_log_lines_and_search(client, fixture_text):
    inc = upload(client, fixture_text("iics_connection_error.log"), platform="iics").json()
    lines = client.get(f"/api/incidents/{inc['id']}/log", params={"start": 5, "end": 6}).json()
    assert lines["lines"][0].startswith("2024-06-02 04:00:43.911")
    assert lines["total_lines"] == 15
    found = client.get("/api/incidents", params={"q": "CMN_1022"}).json()
    assert found["total"] == 1


def test_analysis_failure_is_recorded(client, fixture_text, monkeypatch):
    def boom(system, user):
        raise analyzer.AnalysisError("Claude credentials are missing or invalid (set ANTHROPIC_API_KEY).")

    monkeypatch.setattr(analyzer, "_claude_call", boom)
    inc = upload(client, fixture_text("pc_workflow.log")).json()
    detail = client.get(f"/api/incidents/{inc['id']}").json()
    assert detail["status"] == "analysis_failed"
    assert "ANTHROPIC_API_KEY" in detail["analysis_error"]
    assert detail["latest_analysis"]["status"] == "failed"


def test_binary_log_rejected(client):
    r = client.post("/api/incidents/upload", files={"file": ("s.bin", b"\x00\x01" * 1000)})
    assert r.status_code == 422
    assert "Log Viewer" in r.json()["detail"]


def test_paste_plain_text(client):
    r = client.post("/api/incidents/paste", json={"text": "Mapping task failed\nERROR: ORA-01017: invalid username/password; logon denied", "analyze": False})
    assert r.status_code == 201
    body = r.json()
    assert body["preliminary_category"] == "authentication"
    assert body["status"] == "new"


def _iics_transport(session_log: str):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/ma/api/v2/user/login":
            return httpx.Response(200, json={"icSessionId": "abc", "serverUrl": "https://usw3.dm-us.informaticacloud.com/saas"})
        if path == "/ma/api/v2/user/logout":
            return httpx.Response(200)
        assert request.headers["icSessionId"] == "abc"
        if path == "/saas/api/v2/activity/activityLog":
            return httpx.Response(200, json=[
                {"id": "0001", "objectName": "mt_Load_Orders", "runId": 7, "state": 3, "errorMsg": "Database driver error", "startTimeUtc": "2024-06-02T04:00:12.000Z"},
                {"id": "0002", "objectName": "mt_ok", "runId": 8, "state": 1},
            ])
        if path == "/saas/api/v2/activity/activityLog/0001":
            return httpx.Response(200, json={"id": "0001", "objectName": "mt_Load_Orders", "runId": 7, "state": 3, "errorMsg": "Database driver error", "startTimeUtc": "2024-06-02T04:00:12.000Z"})
        if path == "/saas/api/v2/activity/activityLog/0001/sessionLog":
            return httpx.Response(200, text=session_log)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_iics_connector_list_and_import(client, fixture_text, monkeypatch):
    transport = _iics_transport(fixture_text("iics_connection_error.log"))
    original = IICSClient.from_connector.__func__
    monkeypatch.setattr(IICSClient, "from_connector", classmethod(lambda cls, cfg, env: original(cls, cfg, env, transport=transport)))
    monkeypatch.setenv("IICS_PROD_PASSWORD", "not-a-real-secret")

    c = client.post("/api/connectors", json={"name": "prod", "login_url": "https://dm-us.informaticacloud.com", "username": "svc", "secret_env": "IICS_PROD_PASSWORD"}).json()
    assert c["secret_env"] == "IICS_PROD_PASSWORD" and "not-a-real-secret" not in str(c)

    jobs = client.get(f"/api/connectors/{c['id']}/activity").json()
    assert [j["id"] for j in jobs] == ["0001"]

    res = client.post(f"/api/connectors/{c['id']}/import", json={"log_ids": ["0001"]}).json()
    assert res[0]["status"] == "imported"
    inc = client.get(f"/api/incidents/{res[0]['incident_id']}").json()
    assert inc["platform"] == "iics" and inc["source"] == "iics_api"
    assert inc["facts"]["task"] == "mt_Load_Orders"
    assert inc["primary_error_code"] == "CMN_1022"

    again = client.post(f"/api/connectors/{c['id']}/import", json={"log_ids": ["0001"]}).json()
    assert again[0]["status"] == "already_imported"
    jobs = client.get(f"/api/connectors/{c['id']}/activity").json()
    assert jobs[0]["imported_incident_id"] == res[0]["incident_id"]


def test_connector_without_secret_env(client, monkeypatch):
    monkeypatch.delenv("IICS_MISSING", raising=False)
    c = client.post("/api/connectors", json={"name": "x", "login_url": "https://dm-us.informaticacloud.com", "username": "u", "secret_env": "IICS_MISSING"}).json()
    r = client.get(f"/api/connectors/{c['id']}/activity")
    assert r.status_code == 422 and "IICS_MISSING" in r.json()["detail"]


def test_reanalysis_reparses_with_current_parser(client, fixture_text):
    from app import db as dbmod
    from app.models import Incident

    inc = upload(client, fixture_text("idmc_agent_connect_timeout.log"), name="idmc.txt").json()
    assert inc["log_format"] == "generic_ts_level"
    assert inc["facts"]["task"] == "MT_LOAD_CUSTOMER_DIM"
    # Simulate an incident stored by an older parser.
    with dbmod.session_factory()() as db:
        row = db.get(Incident, inc["id"])
        row.facts = {"run_status": "failed", "workflow": "wf_from_upload_form"}
        row.log_format = "plain_text"
        db.commit()
    detail = client.post(f"/api/incidents/{inc['id']}/analyze").json()
    detail = client.get(f"/api/incidents/{inc['id']}").json()
    assert detail["log_format"] == "generic_ts_level"
    assert detail["facts"]["mapping"] == "m_LOAD_CUSTOMER_DIM"
    assert detail["facts"]["workflow"] == "wf_from_upload_form"
    assert detail["status"] == "analyzed"
    ids = [e["evidence_id"] for e in detail["events"]]
    assert len(ids) == len(set(ids))
