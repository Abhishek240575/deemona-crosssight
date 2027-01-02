"""Investigations people start: recovery after a restart, and the monthly budget."""

import io
import json
import uuid
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from app.analysis import analyzer

from .conftest import auth_headers, create_user
from .fakes import fake_analysis


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    calls = []

    def call(system, user):
        calls.append(user)
        return fake_analysis(), "claude-opus-5-5", 1200, 800

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return calls


def upload(client, data, name="s.log", **form):
    return client.post("/api/incidents/upload", files={"file": (name, data.encode() if isinstance(data, str) else data)}, data=form)


def session():
    from app.db import session_factory

    return session_factory()()


def interrupted(client, monkeypatch, log):
    """An incident whose process died during the analysis: the job is claimed and never finished."""
    from app.services import jobs

    with monkeypatch.context() as m:
        m.setattr(jobs, "run_now", _claim_only)
        return upload(client, log).json()["id"]


def _claim_only(job_id):
    from app.services import jobs

    with session() as db:
        jobs.claim(db, job_id)


def expire_leases():
    from app.models import BackgroundJob
    from app.services import jobs

    with session() as db:
        db.execute(update(BackgroundJob).values(lease_until=jobs.now() - timedelta(seconds=1)))
        db.commit()


def status(client, incident_id):
    return client.get(f"/api/incidents/{incident_id}").json()["status"]


def test_an_interrupted_analysis_is_run_again(client, fixture_text, fake_claude, monkeypatch):
    from app.services import jobs

    inc = interrupted(client, monkeypatch, fixture_text("pc_session_unique_constraint.log"))
    assert status(client, inc) == "analyzing" and not fake_claude
    assert jobs.run_one() is False  # the lease still holds: another process may be working on it
    expire_leases()
    assert jobs.run_one() is True
    assert status(client, inc) == "analyzed" and len(fake_claude) == 1
    assert jobs.run_one() is False


def test_a_stored_result_is_not_paid_for_twice(client, fixture_text, fake_claude, monkeypatch):
    from app.services import jobs
    from app.services.incidents import run_analysis

    inc = interrupted(client, monkeypatch, fixture_text("pc_session_unique_constraint.log"))
    with session() as db:
        run_analysis(db, uuid.UUID(inc))  # the analysis finished, then the process died before closing the job
    expire_leases()
    jobs.run_one()
    assert len(fake_claude) == 1 and status(client, inc) == "analyzed"


def test_a_log_that_keeps_crashing_the_process_is_given_up(client, fixture_text, fake_claude, monkeypatch):
    from app.services import jobs

    inc = interrupted(client, monkeypatch, fixture_text("pc_session_unique_constraint.log"))
    for _ in range(jobs.MAX_ATTEMPTS - 1):
        expire_leases()
        with session() as db:
            assert jobs.claim(db) is not None
    expire_leases()
    assert jobs.run_one() is False
    body = client.get(f"/api/incidents/{inc}").json()
    assert body["status"] == "analysis_failed" and "interrupted" in body["analysis_error"]
    assert client.post(f"/api/incidents/{inc}/analyze").status_code == 202  # and a person can start it again
    assert status(client, inc) == "analyzed"


def test_incidents_stuck_before_jobs_existed_are_released(client, fixture_text):
    from app.services import jobs

    inc = upload(client, fixture_text("pc_session_unique_constraint.log"), analyze="false").json()["id"]
    with session() as db:
        db.execute(text("UPDATE incidents SET status = 'analyzing'"))
        db.commit()
        assert jobs.release_orphans(db) == 0  # recent: may still be running in an older process
        db.execute(text("UPDATE incidents SET updated_at = now() - interval '2 hours'"))
        db.commit()
        assert jobs.release_orphans(db) == 1
    assert status(client, inc) == "analysis_failed"


def test_feedback_reinvestigation_is_recoverable(client, fixture_text, fake_claude, monkeypatch):
    from app.models import Analysis
    from app.services import jobs

    inc = upload(client, fixture_text("pc_session_unique_constraint.log")).json()["id"]
    first = client.get(f"/api/incidents/{inc}").json()["latest_analysis"]["id"]
    with monkeypatch.context() as m:
        m.setattr(jobs, "run_now", _claim_only)
        r = client.post(f"/api/incidents/{inc}/analyses/{first}/feedback", json={"verdict": "wrong", "reason": "No duplicates exist."})
    assert r.status_code == 201 and r.json()["status"] == "analyzing"
    expire_leases()
    jobs.run_one()
    with session() as db:
        assert [a.feedback_id is not None for a in db.scalars(select(Analysis).order_by(Analysis.attempt))] == [False, True]
    assert "No duplicates exist." in fake_claude[-1]


def test_monthly_budget_for_people(client, fixture_text, fake_claude, monkeypatch):
    from app.config import get_settings

    log = fixture_text("pc_session_unique_constraint.log")
    monkeypatch.setattr(get_settings(), "manual_analysis_monthly_tokens", 2000)  # one fake analysis uses exactly 2000
    first = upload(client, log).json()["id"]
    assert status(client, first) == "analyzed"

    second = upload(client, log)
    assert second.status_code == 201  # the log is still parsed and kept
    body = client.get(f"/api/incidents/{second.json()['id']}").json()
    assert body["status"] == "new" and "budget" in body["analysis_error"] and body["primary_error_code"]
    assert client.post(f"/api/incidents/{first}/analyze").status_code == 429
    assert len(fake_claude) == 1
    b = client.get("/api/dashboard/ai-usage").json()["manual_budget"]
    assert b["exhausted"] and b["tokens_used"] == 2000

    monkeypatch.setattr(get_settings(), "manual_analysis_monthly_tokens", 10_000)
    assert client.post(f"/api/incidents/{second.json()['id']}/analyze").status_code == 202
    assert client.get(f"/api/incidents/{second.json()['id']}").json()["analysis_error"] is None


def test_zip_upload_makes_one_incident_per_log(client, fixture_text, fake_claude):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("quiet.log", "2026-12-20 02:15:01 INFO all good\n")
        z.writestr("run/s.log", fixture_text("pc_session_unique_constraint.log"))
        z.writestr("readme.pdf", "x")
    r = upload(client, f.getvalue(), "run.zip")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["log_filename"] == "s.log" and len(body["also_created"]) == 1 and len(body["skipped_files"]) == 1
    assert len(fake_claude) == 1  # the log without a problem is not sent to Claude
    assert client.get("/api/incidents").json()["total"] == 2


def test_converted_upload_keeps_the_original(client):
    data = json.dumps([{"time": "2026-12-20T01:00:00", "level": "ERROR", "message": "ORA-12170: TNS:Connect timeout occurred"}]).encode()
    body = upload(client, data, "log.json").json()
    assert body["source_format"] == "json" and body["external_codes"] == ["ORA-12170"]
    assert client.get(f"/api/incidents/{body['id']}/original").content == data
    plain = upload(client, "ERROR x").json()
    assert client.get(f"/api/incidents/{plain['id']}/original").status_code == 404
    other = auth_headers(create_user(client.tenant_id, "aud@acme.example.com", "read_only_auditor"))
    assert client.get(f"/api/incidents/{body['id']}/original", headers=other).status_code == 200
    bad = upload(client, b"id\n1\n", "a.csv")
    assert bad.status_code == 422 and "message" in bad.json()["detail"]


def test_change_approver_decides_but_cannot_propose_or_create(client, fixture_text):
    inc = upload(client, fixture_text("pc_session_unique_constraint.log")).json()["id"]
    action = client.post("/api/remediation/actions", json={"incident_id": inc, "action_type": "create_ticket",
                                                           "params": {"summary": "x", "priority": "P3"}}).json()
    h = auth_headers(create_user(client.tenant_id, "app@acme.example.com", "change_approver"))
    assert client.get(f"/api/incidents/{inc}", headers=h).status_code == 200
    assert client.post("/api/incidents/paste", json={"text": "ERROR x"}, headers=h).status_code == 403
    assert client.post("/api/remediation/actions", json={"incident_id": inc, "action_type": "escalate", "params": {}}, headers=h).status_code == 403
    r = client.post(f"/api/remediation/actions/{action['id']}/approve", json={"note": "ok"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "verified", r.text


def test_zero_budget_says_turned_off(client, fixture_text, fake_claude, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "manual_analysis_monthly_tokens", 0)
    iid = upload(client, fixture_text("pc_session_unique_constraint.log")).json()["id"]
    assert "turned off" in client.get(f"/api/incidents/{iid}").json()["analysis_error"]
    assert fake_claude == []
