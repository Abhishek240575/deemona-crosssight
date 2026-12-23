"""Neon connection strings: TLS, pooled and direct endpoints."""

from contextlib import contextmanager

import pytest
from sqlalchemy.engine import make_url

from app import db as dbmod
from app.config import Settings, get_settings

DIRECT = "postgresql://u:p%40ss@ep-cool-123456.us-west-2.aws.neon.tech/crosssight?sslmode=require&channel_binding=require"
POOLED = DIRECT.replace("ep-cool-123456.", "ep-cool-123456-pooler.")
PSYCOPG_DIRECT = DIRECT.replace("postgresql://", "postgresql+psycopg://")


def test_direct_string_is_used_as_is():
    s = Settings(database_url=f" {DIRECT}\n")
    assert s.database_url == PSYCOPG_DIRECT
    assert not s.database_pooled
    assert s.migration_database_url == s.database_url


def test_pooled_string_migrates_over_the_direct_endpoint():
    s = Settings(database_url=POOLED)
    assert s.database_pooled
    assert make_url(s.migration_database_url) == make_url(PSYCOPG_DIRECT)


def test_tls_is_added_for_neon_only():
    assert Settings(database_url=DIRECT.split("?")[0]).database_url.endswith("/crosssight?sslmode=require")
    assert "sslmode" not in Settings(database_url="postgresql://u:p@localhost/db").database_url


@pytest.mark.parametrize("url,expected", [(DIRECT, {}), (POOLED, {"prepare_threshold": None})])
def test_engines_match_the_endpoint(monkeypatch, url, expected):
    calls = []

    class FakeEngine:
        @contextmanager
        def begin(self):
            yield "conn"

        def dispose(self):
            pass

    def fake_create_engine(url, **kw):
        calls.append((url, kw.get("connect_args")))
        return FakeEngine()

    monkeypatch.setenv("CROSSSIGHT_DATABASE_URL", url)
    monkeypatch.setattr(dbmod, "create_engine", fake_create_engine)
    monkeypatch.setattr(dbmod, "_engine", None)
    monkeypatch.setattr(dbmod, "_SessionLocal", None)
    get_settings.cache_clear()
    try:
        dbmod.engine()
        assert calls[0][1] == expected
        with dbmod._migration_connection():
            pass
        assert "-pooler" not in calls[-1][0]
    finally:
        get_settings.cache_clear()
