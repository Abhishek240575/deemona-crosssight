"""API tests run against a real PostgreSQL (pg_trgm is needed for similarity search).
Set TEST_DATABASE_URL, e.g. postgresql+psycopg://postgres@localhost:5432/crosssight_test.
Tests that need the database are skipped when it is not set."""

import os
from pathlib import Path

import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL")
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixture_text():
    return lambda name: (FIXTURES / name).read_text()


@pytest.fixture
def client(monkeypatch):
    if not TEST_DB:
        pytest.skip("TEST_DATABASE_URL not set")
    monkeypatch.setenv("CROSSSIGHT_DATABASE_URL", TEST_DB)
    # Tests drive ingestion jobs themselves (app.services.ingestion.run_due).
    monkeypatch.setenv("CROSSSIGHT_INGEST_WORKER_ENABLED", "false")
    monkeypatch.setenv("CROSSSIGHT_API_RATE_PER_MINUTE", "0")  # tests/test_throttle.py turns it on
    from app import db as dbmod
    from app.config import get_settings

    get_settings.cache_clear()
    dbmod._engine = None
    dbmod._SessionLocal = None
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from app.main import app

    with TestClient(app) as c:
        with dbmod.engine().begin() as conn:
            conn.execute(
                text("TRUNCATE deployment_audit, deployment_approvals, deployment_jobs, mapping_validation_results, mapping_test_runs, mapping_regression_cases, mapping_repair_changes, mapping_repair_jobs, mapping_analyses, mapping_transformations, mapping_ports, mapping_links, mapping_parameters, mapping_dependencies, mapping_versions, mapping_assets, mapping_files, background_jobs, analysis_feedback, password_reset_tokens, registration_requests, ingestion_jobs, ingestion_tokens, assistant_messages, assistant_conversations, assistant_limits, remediation_events, remediation_actions, remediation_settings, tenant_sso, pipeline_slas, ai_usage_events, audit_logs, analyses, log_events, incidents, connectors, users, tenants CASCADE")
            )
        # Existing tests act as a Tenant Administrator of one tenant.
        tenant = create_tenant("Acme", "acme")
        c.tenant_id = tenant
        c.headers.update(auth_headers(create_user(tenant, "admin@acme.example.com", "tenant_admin")))
        yield c
    get_settings.cache_clear()


def create_tenant(name: str, slug: str):
    from app.db import session_factory
    from app.models import Tenant

    with session_factory()() as db:
        t = Tenant(name=name, slug=slug)
        db.add(t)
        db.commit()
        return t.id


def create_user(tenant_id, email: str, role: str, password: str | None = None):
    from app.db import session_factory
    from app.models import User
    from app.security.passwords import hash_password

    with session_factory()() as db:
        u = User(tenant_id=tenant_id, email=email, role=role, full_name=email.split("@")[0],
                 password_hash=hash_password(password) if password else None)
        db.add(u)
        db.commit()
        return u.id


def auth_headers(user_id) -> dict[str, str]:
    from app.db import session_factory
    from app.models import User
    from app.security.tokens import create_access_token

    with session_factory()() as db:
        u = db.get(User, user_id)
        token, _ = create_access_token(u.id, u.token_version)
    return {"Authorization": f"Bearer {token}"}
