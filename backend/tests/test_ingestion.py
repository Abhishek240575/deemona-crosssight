"""Automatic ingestion: token auth, idempotency, validation, background analysis, budget, retries,
tenant isolation."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.analysis import analyzer
from app.analysis.analyzer import AnalysisError

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

PUSH = "/api/ingest/v1/logs"


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    state = {"calls": 0, "error": None}

    def call(system, user):
        state["calls"] += 1
        if state["error"] is not None:
            raise state["error"]
        return fake_analysis(), "claude-opus-5-5", 1200, 800

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return state


def make_token(client, name="pc-prod") -> str:
    r = client.post("/api/ingestion/tokens", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def push(client, token, body, name="s_m_LOAD.log", headers=None, **form):
    h = {"Authorization": f"Bearer {token}", **(headers or {})}
    return client.post(PUSH, files={"file": (name, body.encode() if isinstance(body, str) else body)}, data=form, headers=h)


def db_count(sql: str, **params) -> int:
    from app.db import engine

    with engine().connect() as conn:
        return conn.execute(text(sql), params).scalar()


def run_jobs():
    from app.services import ingestion

    return ingestion.run_due(limit=50)


def test_push_creates_incident_and_analyses_it(client, fixture_text, fake_claude):
    token = make_token(client)
    r = push(client, token, fixture_text("pc_session_unique_constraint.log"), platform="powercenter",
             environment="PROD", workflow="wf_DAILY_CUSTOMER_LOAD", run_id="4711")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["duplicate"] is False and body["incident_id"]

    # The background task has run by the time TestClient returns.
    status = client.get(f"{PUSH}/{body['ingestion_id']}", headers={"Authorization": f"Bearer {token}"}).json()
    assert status["status"] == "analyzed"
    incident = client.get(f"/api/incidents/{body['incident_id']}").json()
    assert incident["source"] == "ingest_api"
    assert incident["status"] == "analyzed"
    assert incident["facts"]["environment"] == "PROD"
    assert incident["run_id"] == "4711"
    assert fake_claude["calls"] == 1
    assert db_count("SELECT count(*) FROM ai_usage_events WHERE purpose = 'auto_incident_analysis'") == 1
    assert db_count("SELECT count(*) FROM audit_logs WHERE action = 'ingest.log_received' AND actor_email = 'token:pc-prod'") == 1

    jobs = client.get("/api/ingestion/jobs").json()
    assert jobs["total"] == 1 and jobs["items"][0]["token_name"] == "pc-prod"
    assert jobs["items"][0]["incident_title"] == incident["title"]
    s = client.get("/api/ingestion/summary").json()
    assert s["by_status"] == {"analyzed": 1} and s["budget"]["tokens_used"] == 2000


def test_text_field_is_accepted(client, fixture_text):
    token = make_token(client)
    r = client.post(PUSH, data={"text": fixture_text("iics_connection_error.log"), "platform": "iics"},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 202, r.text


def test_token_is_shown_once_and_stored_hashed(client):
    token = make_token(client)
    listed = client.get("/api/ingestion/tokens").json()
    assert len(listed) == 1 and "token" not in listed[0]
    assert token.startswith(listed[0]["token_prefix"])
    assert db_count("SELECT count(*) FROM ingestion_tokens WHERE token_hash = :t", t=token) == 0


@pytest.mark.parametrize("header", [None, "Bearer nope", "Bearer cs_ing_unknownunknownunknown", "Basic abc"])
def test_invalid_tokens_are_rejected(client, fixture_text, header):
    headers = {"Authorization": header} if header else {}
    r = client.post(PUSH, files={"file": ("a.log", fixture_text("pc_workflow.log").encode())}, headers=headers)
    assert r.status_code == 401
    assert db_count("SELECT count(*) FROM incidents") == 0
    assert db_count("SELECT count(*) FROM audit_logs WHERE action = 'ingest.auth_failed'") == 1


def test_signed_in_user_token_is_not_an_ingestion_token(client, fixture_text):
    # The browser session token must not work for the machine endpoint.
    r = client.post(PUSH, files={"file": ("a.log", fixture_text("pc_workflow.log").encode())})
    assert r.status_code == 401


def test_revoked_token_is_rejected(client, fixture_text):
    token = make_token(client)
    tid = client.get("/api/ingestion/tokens").json()[0]["id"]
    assert client.post(f"/api/ingestion/tokens/{tid}/revoke").json()["revoked_at"]
    assert push(client, token, fixture_text("pc_workflow.log")).status_code == 401
    assert db_count("SELECT count(*) FROM audit_logs WHERE action = 'ingest.token_revoked'") == 1


def test_only_admins_manage_tokens(client):
    op = create_user(client.tenant_id, "op@acme.example.com", "etl_operations_operator")
    r = client.post("/api/ingestion/tokens", json={"name": "x"}, headers=auth_headers(op))
    assert r.status_code == 403
    assert client.get("/api/ingestion/jobs", headers=auth_headers(op)).status_code == 200


def test_suspended_tenant_token_is_rejected(client, fixture_text):
    token = make_token(client)
    from app.db import engine

    with engine().begin() as conn:
        conn.execute(text("UPDATE tenants SET is_active = false"))
    assert push(client, token, fixture_text("pc_workflow.log")).status_code == 401


def test_same_idempotency_key_never_creates_a_second_incident(client, fixture_text, fake_claude):
    token = make_token(client)
    log = fixture_text("pc_session_unique_constraint.log")
    first = push(client, token, log, headers={"Idempotency-Key": "pc:wf_DAILY:4711"})
    again = push(client, token, log, headers={"Idempotency-Key": "pc:wf_DAILY:4711"})
    assert first.status_code == 202 and again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["incident_id"] == first.json()["incident_id"]
    assert db_count("SELECT count(*) FROM incidents") == 1
    assert db_count("SELECT count(*) FROM ingestion_jobs") == 1
    assert fake_claude["calls"] == 1


def test_retry_without_key_is_deduplicated_by_content(client, fixture_text):
    token = make_token(client)
    log = fixture_text("pc_session_unique_constraint.log")
    a = push(client, token, log, run_id="1")
    b = push(client, token, log, run_id="1")
    assert b.status_code == 200 and b.json()["ingestion_id"] == a.json()["ingestion_id"]
    assert db_count("SELECT count(*) FROM incidents") == 1


def test_database_uniqueness_backs_the_idempotency_key(client):
    from sqlalchemy.exc import IntegrityError

    from app.db import engine

    with pytest.raises(IntegrityError):
        with engine().begin() as conn:
            for _ in range(2):
                conn.execute(text("INSERT INTO ingestion_jobs (id, tenant_id, idempotency_key, content_sha256) "
                                  "VALUES (gen_random_uuid(), :t, 'k', 'x')"), {"t": client.tenant_id})


def test_concurrent_duplicate_loses_the_race_cleanly(client, fixture_text, monkeypatch):
    """A delivery that passes the lookup but hits the unique constraint returns the stored job."""
    from app.services import ingestion

    token = make_token(client)
    log = fixture_text("pc_workflow.log")
    first = push(client, token, log, headers={"Idempotency-Key": "race"}).json()
    real = ingestion.find_job
    calls = {"n": 0}

    def miss_once(db, tenant_id, key):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(db, tenant_id, key)

    monkeypatch.setattr(ingestion, "find_job", miss_once)
    r = push(client, token, log, headers={"Idempotency-Key": "race"})
    assert r.status_code == 200 and r.json()["ingestion_id"] == first["ingestion_id"]
    assert db_count("SELECT count(*) FROM incidents") == 1


def test_same_error_from_a_new_run_is_linked_not_reanalysed(client, fixture_text, fake_claude):
    token = make_token(client)
    log = fixture_text("pc_session_unique_constraint.log")
    a = push(client, token, log, run_id="1").json()
    b = push(client, token, log, run_id="2").json()
    assert b["duplicate"] is False and b["incident_id"] != a["incident_id"]
    assert b["status"] == "duplicate_skipped"
    assert b["duplicate_of_incident_id"] == a["incident_id"]
    assert fake_claude["calls"] == 1
    assert db_count("SELECT count(*) FROM incidents") == 2  # recurrence is still recorded


def test_log_without_errors_is_not_sent_to_claude(client, fake_claude):
    token = make_token(client)
    r = push(client, token, "2026-12-09 01:00:00 INFO session started\n2026-12-09 01:05:00 INFO session completed\n")
    assert r.status_code == 202
    assert r.json()["status"] == "no_error_found"
    assert fake_claude["calls"] == 0


def test_oversized_log_is_rejected(client, monkeypatch):
    monkeypatch.setenv("CROSSSIGHT_INGEST_MAX_BYTES", "1000")
    from app.config import get_settings

    get_settings.cache_clear()
    token = make_token(client)
    r = push(client, token, "ERROR x\n" * 500)
    assert r.status_code == 413
    assert db_count("SELECT count(*) FROM ingestion_jobs") == 0


@pytest.mark.parametrize("name,body,code", [
    ("session.exe", "ERROR x", 415),
    ("session.bin", "ERROR x", 415),
    ("session.log", b"\x00\x01\x02" * 1000, 422),
    ("session.log", "   ", 422),
])
def test_invalid_files_are_rejected(client, name, body, code):
    token = make_token(client)
    assert push(client, token, body, name=name).status_code == code
    assert db_count("SELECT count(*) FROM incidents") == 0


def test_file_and_text_together_or_neither_is_rejected(client):
    token = make_token(client)
    h = {"Authorization": f"Bearer {token}"}
    assert client.post(PUSH, data={"platform": "iics"}, headers=h).status_code == 422
    r = client.post(PUSH, files={"file": ("a.log", b"ERROR x")}, data={"text": "ERROR y"}, headers=h)
    assert r.status_code == 422


def test_bad_metadata_is_rejected(client):
    token = make_token(client)
    assert push(client, token, "ERROR x", platform="ssis").status_code == 422
    assert push(client, token, "ERROR x", workflow="w" * 301).status_code == 422
    assert push(client, token, "ERROR x", headers={"Idempotency-Key": "has space"}).status_code == 422


def test_rate_limit_per_token(client, monkeypatch):
    monkeypatch.setenv("CROSSSIGHT_INGEST_RATE_PER_MINUTE", "2")
    from app.config import get_settings

    get_settings.cache_clear()
    token = make_token(client)
    assert push(client, token, "ERROR one").status_code == 202
    assert push(client, token, "ERROR two").status_code == 202
    r = push(client, token, "ERROR three")
    assert r.status_code == 429 and r.headers["retry-after"] == "60"


def test_budget_exhausted_is_marked_and_retryable(client, fixture_text, monkeypatch, fake_claude):
    monkeypatch.setenv("CROSSSIGHT_AUTO_ANALYSIS_MONTHLY_TOKENS", "0")
    from app.config import get_settings

    get_settings.cache_clear()
    token = make_token(client)
    r = push(client, token, fixture_text("pc_session_unique_constraint.log")).json()
    job = client.get("/api/ingestion/jobs").json()["items"][0]
    assert job["status"] == "budget_exhausted" and "budget" in job["status_detail"]
    assert fake_claude["calls"] == 0
    assert client.get(f"/api/incidents/{r['incident_id']}").json()["status"] == "new"  # app still usable

    monkeypatch.setenv("CROSSSIGHT_AUTO_ANALYSIS_MONTHLY_TOKENS", "100000")
    get_settings.cache_clear()
    assert client.post(f"/api/ingestion/jobs/{job['id']}/retry").status_code == 200
    assert client.get("/api/ingestion/jobs").json()["items"][0]["status"] == "analyzed"
    assert fake_claude["calls"] == 1


def test_manual_analyses_do_not_use_the_automatic_budget(client, fixture_text, monkeypatch):
    from app.services import ingestion

    client.post("/api/incidents/upload", files={"file": ("s.log", fixture_text("pc_session_unique_constraint.log").encode())})
    from app.db import session_factory

    with session_factory()() as db:
        assert ingestion.budget(db, client.tenant_id)["tokens_used"] == 0


def test_transient_claude_failure_is_retried_then_succeeds(client, fixture_text, monkeypatch, fake_claude):
    monkeypatch.setenv("CROSSSIGHT_INGEST_RETRY_BASE_SECONDS", "0")
    from app.config import get_settings

    get_settings.cache_clear()
    fake_claude["error"] = AnalysisError("Claude API error 529: overloaded", transient=True)
    token = make_token(client)
    r = push(client, token, fixture_text("pc_session_unique_constraint.log")).json()
    job = client.get("/api/ingestion/jobs").json()["items"][0]
    assert job["status"] == "queued" and job["attempts"] == 1 and "retry 2 of 5" in job["status_detail"]

    fake_claude["error"] = None
    assert run_jobs() == 1
    job = client.get("/api/ingestion/jobs").json()["items"][0]
    assert job["status"] == "analyzed" and job["attempts"] == 2
    assert client.get(f"/api/incidents/{r['incident_id']}").json()["status"] == "analyzed"


def test_transient_failures_stop_after_max_attempts(client, fixture_text, monkeypatch, fake_claude):
    monkeypatch.setenv("CROSSSIGHT_INGEST_RETRY_BASE_SECONDS", "0")
    monkeypatch.setenv("CROSSSIGHT_INGEST_MAX_ATTEMPTS", "3")
    from app.config import get_settings

    get_settings.cache_clear()
    fake_claude["error"] = AnalysisError("Could not reach the Claude API.", transient=True)
    push(client, make_token(client), fixture_text("pc_session_unique_constraint.log"))
    while run_jobs():
        pass
    job = client.get("/api/ingestion/jobs").json()["items"][0]
    assert job["status"] == "failed" and job["attempts"] == 3
    assert fake_claude["calls"] == 3


def test_permanent_failure_is_not_retried(client, fixture_text, fake_claude):
    fake_claude["error"] = AnalysisError("Claude credentials are missing or invalid (set ANTHROPIC_API_KEY).")
    push(client, make_token(client), fixture_text("pc_session_unique_constraint.log"))
    assert run_jobs() == 0
    job = client.get("/api/ingestion/jobs").json()["items"][0]
    assert job["status"] == "failed" and "credentials" in job["status_detail"]
    assert fake_claude["calls"] == 1


def test_job_of_a_crashed_worker_is_picked_up_again(client, fixture_text, monkeypatch, fake_claude):
    from app.db import engine
    from app.services import ingestion

    monkeypatch.setattr(ingestion, "run_now", lambda job_id: None)  # nothing runs at push time
    push(client, make_token(client), fixture_text("pc_session_unique_constraint.log"))
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    with engine().begin() as conn:  # claimed by a process that then died
        conn.execute(text("UPDATE ingestion_jobs SET status = 'analyzing', attempts = 1, lease_until = :p"), {"p": past})
    assert run_jobs() == 1
    assert client.get("/api/ingestion/jobs").json()["items"][0]["status"] == "analyzed"


def test_tenant_isolation(client, fixture_text):
    token_a = make_token(client)
    a = push(client, token_a, fixture_text("pc_session_unique_constraint.log")).json()

    tb = create_tenant("Beta", "beta")
    hb = auth_headers(create_user(tb, "admin@beta.example.com", "tenant_admin"))
    token_b = client.post("/api/ingestion/tokens", json={"name": "b"}, headers=hb).json()["token"]

    assert client.get(f"{PUSH}/{a['ingestion_id']}", headers={"Authorization": f"Bearer {token_b}"}).status_code == 404
    assert client.get("/api/ingestion/jobs", headers=hb).json()["total"] == 0
    assert client.get("/api/ingestion/tokens", headers=hb).json()[0]["name"] == "b"
    tid_a = client.get("/api/ingestion/tokens").json()[0]["id"]
    assert client.post(f"/api/ingestion/tokens/{tid_a}/revoke", headers=hb).status_code == 404
    job_a = client.get("/api/ingestion/jobs").json()["items"][0]["id"]
    assert client.post(f"/api/ingestion/jobs/{job_a}/retry", headers=hb).status_code == 404
    assert client.get(f"/api/incidents/{a['incident_id']}", headers=hb).status_code == 404

    # The same log from tenant B is a new incident in B, not a duplicate of A's.
    b = push(client, token_b, fixture_text("pc_session_unique_constraint.log")).json()
    assert b["duplicate"] is False and b["status"] != "duplicate_skipped"
    assert db_count("SELECT count(*) FROM incidents WHERE tenant_id = :t", t=tb) == 1


def test_migration_is_reversible(client, fixture_text):
    from app.db import downgrade, migrate

    push(client, make_token(client), fixture_text("pc_workflow.log"))
    downgrade("0007_assistant")
    for t in ("ingestion_jobs", "ingestion_tokens"):
        assert not db_count(f"SELECT to_regclass('{t}')")
    assert db_count("SELECT count(*) FROM incidents") == 1  # existing data untouched
    migrate()
    assert client.get("/api/ingestion/jobs").json()["total"] == 0
