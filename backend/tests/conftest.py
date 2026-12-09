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
            conn.execute(text("TRUNCATE analyses, log_events, incidents, connectors CASCADE"))
        yield c
    get_settings.cache_clear()
