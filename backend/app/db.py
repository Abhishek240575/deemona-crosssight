from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings

_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def engine():
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        # A pooled connection can reach a different server session in every transaction, so psycopg
        # must not rely on statements it prepared earlier.
        connect_args = {"prepare_threshold": None} if settings.database_pooled else {}
        # pre_ping replaces connections dropped while the database was asleep (Neon scales to zero).
        _engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def session_factory() -> sessionmaker[Session]:
    engine()
    assert _SessionLocal is not None
    return _SessionLocal


@contextmanager
def _migration_connection() -> Iterator[Connection]:
    """One transaction on a direct connection (see Settings.migration_database_url)."""
    settings = get_settings()
    if settings.migration_database_url == settings.database_url:
        with engine().begin() as conn:
            yield conn
        return
    direct = create_engine(settings.migration_database_url)
    try:
        with direct.begin() as conn:
            yield conn
    finally:
        direct.dispose()


def migrate(revision: str = "head") -> None:
    """Bring the schema to `revision` with Alembic. Safe at every start; databases created
    before migrations existed are picked up by the idempotent baseline revision."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with _migration_connection() as conn:
        # Serialise concurrent start-ups (e.g. during a deploy overlap).
        conn.execute(text("SELECT pg_advisory_xact_lock(724361)"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)


def downgrade(revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with _migration_connection() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, revision)


def init_db() -> None:
    migrate()
    from .security.bootstrap import bootstrap_super_admin

    with session_factory()() as db:
        bootstrap_super_admin(db)


def get_db() -> Iterator[Session]:
    db = session_factory()()
    try:
        yield db
    finally:
        db.close()
