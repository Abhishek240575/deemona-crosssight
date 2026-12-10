"""Automatic IICS import: polling the activity log for failed runs (IICS itself is replaced by a mock
transport that answers the documented Platform REST API v2 calls)."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

from app.analysis import analyzer
from app.connectors.iics import IICSClient

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis


def iso(minutes_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class FakeIICS:
    def __init__(self, session_log: str):
        self.session_log = session_log
        self.entries: list[dict] = []
        self.fail_login = False
        self.log_requests: list[str] = []

    def add(self, log_id, name="mt_Load_Orders", state=3, ended=1, error="Database driver error"):
        self.entries.insert(0, {"id": log_id, "objectName": name, "runId": int(log_id), "state": state, "type": "MTT",
                                "objectId": "0100000Z000000000ABC", "errorMsg": error,
                                "startTimeUtc": iso(ended + 2), "endTimeUtc": iso(ended)})

    def transport(self):
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/ma/api/v2/user/login":
                if self.fail_login:
                    return httpx.Response(401, json={"error": {"message": "Invalid user name or password."}})
                return httpx.Response(200, json={"icSessionId": "abc", "serverUrl": "https://usw3.dm-us.informaticacloud.com/saas"})
            if path == "/ma/api/v2/user/logout":
                return httpx.Response(200)
            assert request.headers["icSessionId"] == "abc"
            if path == "/saas/api/v2/activity/activityLog":
                return httpx.Response(200, json=self.entries)
            if path.endswith("/sessionLog"):
                self.log_requests.append(path.split("/")[-2])
                return httpx.Response(200, text=self.session_log)
            return httpx.Response(404)

        return httpx.MockTransport(handler)


@pytest.fixture
def iics(client, fixture_text, monkeypatch):
    fake = FakeIICS(fixture_text("iics_connection_error.log"))
    original = IICSClient.from_connector.__func__
    monkeypatch.setattr(IICSClient, "from_connector",
                        classmethod(lambda cls, cfg, env, password=None: original(cls, cfg, env, transport=fake.transport(), password=password)))
    monkeypatch.setenv("IICS_PROD_PASSWORD", "not-a-real-secret")
    monkeypatch.setattr(analyzer, "_claude_call", lambda s, u: (fake_analysis(), "claude-opus-5-5", 1000, 500))
    return fake


def make_connector(client, name="prod"):
    return client.post("/api/connectors", json={"name": name, "login_url": "https://dm-us.informaticacloud.com",
                                                "username": "svc", "secret_env": "IICS_PROD_PASSWORD"}).json()


def count(sql, **p):
    from app.db import engine

    with engine().connect() as conn:
        return conn.execute(text(sql), p).scalar()


def poll(**kw):
    from app.services import ingestion, iics_poller

    n = iics_poller.poll_due(**kw)
    ingestion.run_due(limit=50)
    return n


def test_only_failures_after_switch_on_are_imported_and_investigated(client, iics):
    c = make_connector(client)
    iics.add("0001", ended=60)  # failed before automatic import was switched on
    r = client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    assert r.status_code == 200 and r.json()["auto_import"] is True
    iics.add("0002", ended=-1)  # fails afterwards (end time just after switch-on)
    iics.add("0003", state=1, ended=-1)  # succeeded

    assert poll() == 1
    assert iics.log_requests == ["0002"]
    inc = count("SELECT id FROM incidents")
    detail = client.get(f"/api/incidents/{inc}").json()
    assert detail["source"] == "iics_poll" and detail["platform"] == "iics"
    assert detail["external_ref"] == "0002" and detail["facts"]["task"] == "mt_Load_Orders"
    assert detail["status"] == "analyzed"
    assert count("SELECT idempotency_key FROM ingestion_jobs") == f"iics:{c['id']}:0002"
    assert count("SELECT count(*) FROM audit_logs WHERE action = 'ingest.iics_imported' AND actor_email = 'connector:prod'") == 1

    con = client.get("/api/connectors").json()[0]
    assert con["last_poll_imported"] == 1 and con["last_poll_error"] is None and con["next_poll_at"]


def test_a_run_is_imported_once(client, iics):
    c = make_connector(client)
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    iics.add("0002", ended=-1)
    assert poll(force=True) == 1
    assert poll(force=True) == 0
    assert count("SELECT count(*) FROM incidents") == 1


def test_not_polled_before_it_is_due(client, iics):
    c = make_connector(client)
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    poll()
    iics.add("0002", ended=-1)
    assert poll() == 0  # next poll is 10 minutes away
    assert poll(force=True) == 1


def test_runs_imported_by_hand_are_skipped(client, iics):
    c = make_connector(client)
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    iics.add("0002", ended=-1)
    from app.db import engine

    with engine().begin() as conn:  # someone imported it by hand already
        conn.execute(text("INSERT INTO incidents (id, tenant_id, title, platform, source, status, connector_id, external_ref, "
                          "raw_log, log_format, facts, external_codes, preliminary_category, total_lines, escalation_level, created_at, updated_at) "
                          "VALUES (gen_random_uuid(), :t, 'x', 'iics', 'iics_api', 'new', :c, '0002', 'x', 'plain', '{}', '[]', 'unknown', 1, 0, now(), now())"),
                     {"t": client.tenant_id, "c": c["id"]})
    assert poll(force=True) == 0


def test_same_error_on_the_next_run_is_linked_not_reanalysed(client, iics, monkeypatch):
    calls = []
    monkeypatch.setattr(analyzer, "_claude_call", lambda s, u: calls.append(1) or (fake_analysis(), "claude-opus-5-5", 1000, 500))
    c = make_connector(client)
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    iics.add("0002", ended=-1)
    iics.add("0004", ended=-2)
    assert poll(force=True) == 2
    assert len(calls) == 1
    assert count("SELECT count(*) FROM ingestion_jobs WHERE status = 'duplicate_skipped'") == 1


def test_login_failure_is_recorded_and_retried_next_time(client, iics):
    c = make_connector(client)
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    iics.fail_login = True
    iics.add("0002", ended=-1)
    assert poll() == 0
    con = client.get("/api/connectors").json()[0]
    assert "IICS login failed with HTTP 401" in con["last_poll_error"]
    iics.fail_login = False
    assert poll(force=True) == 1
    assert client.get("/api/connectors").json()[0]["last_poll_error"] is None


def test_poll_now_and_switch_off(client, iics):
    c = make_connector(client)
    assert client.post(f"/api/connectors/{c['id']}/poll").status_code == 409
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 5})
    iics.add("0002", ended=-1)
    r = client.post(f"/api/connectors/{c['id']}/poll")
    assert r.status_code == 200 and r.json()["last_poll_imported"] == 1
    assert count("SELECT status FROM ingestion_jobs") == "analyzed"

    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": False, "interval_minutes": 5})
    iics.add("0005", ended=-1, error="other")
    assert poll(force=True) == 0


def test_permissions_and_interval_limits(client, iics):
    c = make_connector(client)
    op = auth_headers(create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator"))
    assert client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True}, headers=op).status_code == 403
    assert client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 1}).status_code == 422


def test_tenant_isolation(client, iics):
    c = make_connector(client)
    tb = create_tenant("Beta", "beta")
    hb = auth_headers(create_user(tb, "admin@beta.example.com", "tenant_admin"))
    assert client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True}, headers=hb).status_code == 404
    assert client.post(f"/api/connectors/{c['id']}/poll", headers=hb).status_code == 404
    client.put(f"/api/connectors/{c['id']}/auto-import", json={"enabled": True, "interval_minutes": 10})
    iics.add("0002", ended=-1)
    poll(force=True)
    assert count("SELECT count(*) FROM incidents WHERE tenant_id = :t", t=tb) == 0
    assert client.get("/api/ingestion/jobs", headers=hb).json()["total"] == 0


def test_migration_is_reversible(client, iics):
    from app.db import downgrade, migrate

    make_connector(client)
    downgrade("0008_ingestion")
    assert count("SELECT count(*) FROM information_schema.columns WHERE table_name = 'connectors' AND column_name = 'auto_import'") == 0
    assert count("SELECT count(*) FROM connectors") == 1
    migrate()
    assert client.get("/api/connectors").json()[0]["auto_import"] is False
