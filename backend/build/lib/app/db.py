from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings

_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def engine():
    global _engine, _SessionLocal
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def session_factory() -> sessionmaker[Session]:
    engine()
    assert _SessionLocal is not None
    return _SessionLocal


def migrate(revision: str = "head") -> None:
    """Bring the schema to `revision` with Alembic. Safe at every start; databases created
    before migrations existed are picked up by the idempotent baseline revision."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with engine().begin() as conn:
        # Serialise concurrent start-ups (e.g. during a deploy overlap).
        conn.execute(text("SELECT pg_advisory_xact_lock(724361)"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)


def downgrade(revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with engine().begin() as conn:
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
