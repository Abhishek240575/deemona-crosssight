"""Automatic IICS import: poll a connector's activity log for failed runs and hand each new one to
the ingestion pipeline (app/services/ingestion.py), which creates the incident and queues the
investigation with the same duplicate, budget and retry rules as pushed logs.

Uses only the documented Platform REST API v2 calls the connector already makes (login,
activityLog, activityLog/{id}/sessionLog, logout); see app/connectors/iics.py. IICS offers no
documented push notification of failed jobs that CrossSight relies on, so polling it is.

* Only runs that ended after automatic import was switched on are imported; earlier failures can still
  be imported by hand on the Integrations page.
* Each poll reads the newest CROSSSIGHT_IICS_POLL_ROWS (200) activity log entries. If more runs than that
  fail between two polls, the older ones are missed by the poller (they stay importable by hand);
  shorten the interval for very busy orgs.
* A run is imported once: the idempotency key is iics:<connector id>:<activity log id>, and runs already
  imported by hand are skipped.
* Connectors are claimed with an atomic UPDATE of next_poll_at, so several API instances never poll the
  same connector at the same time."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..connectors.iics import ActivityEntry, IICSClient, IICSError
from ..models import Connector, Incident
from ..security import audit
from ..security.crypto import EncryptionUnavailable, decrypt
from . import ingestion

log = logging.getLogger(__name__)
MIN_INTERVAL, MAX_INTERVAL = 5, 1440


def now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def client_for(c: Connector) -> IICSClient:
    if c.secret_ciphertext:
        return IICSClient.from_connector(c.config, c.secret_env, password=decrypt(c.secret_ciphertext))
    return IICSClient.from_connector(c.config, c.secret_env)


def key_for(connector_id: uuid.UUID, log_id: str) -> str:
    return f"iics:{connector_id}:{log_id}"[:200]


def claim(db: Session, connector_id: uuid.UUID | None = None, force: bool = False) -> list[uuid.UUID]:
    t = now()
    stmt = (
        update(Connector)
        .where(Connector.auto_import.is_(True), Connector.enabled.is_(True), Connector.platform == "iics")
        .values(next_poll_at=t + timedelta(minutes=MIN_INTERVAL))  # provisional; set properly after the poll
        .returning(Connector.id)
    )
    if connector_id is not None:
        stmt = stmt.where(Connector.id == connector_id)
    if not force:
        stmt = stmt.where(or_(Connector.next_poll_at.is_(None), Connector.next_poll_at <= t))
    ids = list(db.scalars(stmt))
    db.commit()
    return ids


def _is_new(db: Session, c: Connector, e: ActivityEntry) -> bool:
    if not e.failed or not e.id:
        return False
    ended = _parse_time(e.end_time_utc) or _parse_time(e.start_time_utc)
    if c.auto_import_since and ended is not None and ended < c.auto_import_since:
        return False
    if db.scalar(select(Incident.id).where(Incident.connector_id == c.id, Incident.external_ref == e.id).limit(1)):
        return False  # imported by hand
    return ingestion.find_job(db, c.tenant_id, key_for(c.id, e.id)) is None


def poll_connector(db: Session, connector_id: uuid.UUID) -> dict:
    """Poll one connector now. Returns {"imported": n, "error": str|None}."""
    settings = get_settings()
    c = db.get(Connector, connector_id)
    assert c is not None
    imported, errors = 0, []
    try:
        with client_for(c) as client:
            entries = client.list_activity(row_limit=settings.iics_poll_rows, failed_only=True)
            for e in reversed(entries):  # oldest first, so incidents are created in the order runs failed
                if not _is_new(db, c, e):
                    continue
                try:
                    text = client.get_session_log(e.id)
                except IICSError as exc:
                    text, why = "", str(exc)
                else:
                    why = ""
                if not text.strip():
                    # Some job types have no session log; the activity entry's errorMsg is the evidence.
                    text = e.error_msg or ""
                if not text.strip():
                    errors.append(f"{e.object_name or e.id}: no session log or error message {why}".strip())
                    continue
                text = ingestion.trim_text(text, settings.ingest_max_bytes)
                meta = {k: v for k, v in {
                    "platform": "iics", "task": e.object_name, "run_id": e.run_id or "",
                    "occurred_at": e.start_time_utc or "", "failed_at_utc": e.end_time_utc or "",
                    "iics_activity_error": (e.error_msg or "")[:2000], "iics_task_type": e.task_type or "",
                    "iics_task_id": e.object_id or "",
                }.items() if v}
                job, created = ingestion.accept(
                    db, tenant_id=c.tenant_id, token_id=None, data=text.encode("utf-8"), text=text,
                    filename=f"{e.object_name or e.id}.log", meta=meta, idempotency_key=key_for(c.id, e.id),
                    source="iics_poll", connector_id=c.id, external_ref=e.id,
                )
                if created:
                    imported += 1
                    audit.record_as(db, "ingest.iics_imported", tenant_id=c.tenant_id, actor=f"connector:{c.name}",
                                    target_type="incident", target_id=job.incident_id,
                                    details={"ingestion_id": str(job.id), "status": job.status, "log_id": e.id,
                                             "task": e.object_name, "run_id": e.run_id})
                    db.commit()
                    if job.status == "duplicate_skipped":
                        ingestion.notify(db, job)
    except (IICSError, EncryptionUnavailable) as exc:
        errors.insert(0, str(exc))
    except Exception as exc:  # network errors and the like: record and try again next time
        log.exception("Polling IICS connector %s failed", connector_id)
        errors.insert(0, f"{exc.__class__.__name__}: {exc}")

    db.rollback()
    c = db.get(Connector, connector_id)
    assert c is not None
    c.last_polled_at = now()
    c.last_poll_imported = imported
    c.last_poll_error = "; ".join(errors)[:2000] or None
    c.next_poll_at = c.last_polled_at + timedelta(minutes=c.poll_interval_minutes)
    db.commit()
    return {"imported": imported, "error": c.last_poll_error}


def poll_due(connector_id: uuid.UUID | None = None, force: bool = False) -> int:
    """Poll every connector that is due (or the one given). Returns how many logs were imported. New
    jobs are queued; the ingestion worker analyses them."""
    from ..db import session_factory

    with session_factory()() as db:
        ids = claim(db, connector_id, force)
    total = 0
    for cid in ids:
        with session_factory()() as db:
            total += poll_connector(db, cid)["imported"]
    return total

