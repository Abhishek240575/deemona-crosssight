"""Automatic ingestion: an ETL server pushes a failure log, CrossSight creates the incident and
investigates it in the background.

Flow
  accept()          stores the job (unique per tenant + idempotency key), creates the incident with
                    the deterministic parse/triage, then decides whether Claude is needed:
                      analysis_disabled  CROSSSIGHT_ANALYSIS_ENABLED is off
                      no_error_found     the parser found no error in the log (nothing to investigate)
                      duplicate_skipped  the same error fingerprint was analysed, or is being analysed,
                                         within CROSSSIGHT_INGEST_DEDUPE_HOURS: linked, not re-analysed
                      queued             waits for the worker
  worker            claims due jobs with SELECT ... FOR UPDATE SKIP LOCKED and a lease, so a job is
                    run by one process at a time and a job whose process died is picked up again.
  process_job()     checks the tenant's monthly automatic-analysis token budget, then runs the
                    normal analysis:
                      analyzed           done
                      queued             transient Claude failure (rate limit, overload, network);
                                         retried with growing waits up to CROSSSIGHT_INGEST_MAX_ATTEMPTS
                      failed             permanent failure, or retries used up
                      budget_exhausted   the month's budget is used up; a person can press Analyse
The app never waits on Claude: the push request returns as soon as the incident exists."""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..analysis.analyzer import ModelCall
from ..config import get_settings
from ..models import AIUsageEvent, Analysis, Incident, IngestionJob
from ..parsing.base import Platform
from .incidents import create_incident, run_analysis

log = logging.getLogger(__name__)

PURPOSE = "auto_incident_analysis"
LEASE = timedelta(minutes=10)

STATUS_LABELS = {
    "received": "Received",
    "queued": "Waiting for analysis",
    "analyzing": "Analysing",
    "analyzed": "Analysed",
    "duplicate_skipped": "Same error as a recent incident; not re-analysed",
    "no_error_found": "No error found in the log; not analysed",
    "budget_exhausted": "Monthly automatic-analysis budget used up",
    "analysis_disabled": "Claude analysis is turned off",
    "failed": "Failed",
}
RETRYABLE = {"failed", "budget_exhausted", "duplicate_skipped", "no_error_found", "analysis_disabled"}
METADATA_KEYS = ("platform", "environment", "workflow", "session", "folder", "task", "mapping", "run_id", "occurred_at")


def now() -> datetime:
    return datetime.now(timezone.utc)


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def derive_key(meta: dict[str, str], sha: str) -> str:
    """Idempotency key for senders that do not send one: the same log content for the same run is
    the same delivery."""
    ident = "|".join(meta.get(k, "") for k in ("platform", "environment", "workflow", "session", "task", "run_id"))
    return "auto:" + hashlib.sha256(f"{ident}|{sha}".encode()).hexdigest()


# --- budget ------------------------------------------------------------------------------------------

def month_start(at: datetime | None = None) -> datetime:
    at = at or now()
    return at.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def budget(db: Session, tenant_id: uuid.UUID) -> dict[str, Any]:
    limit = get_settings().auto_analysis_monthly_tokens
    used = int(db.scalar(
        select(func.coalesce(func.sum(func.coalesce(AIUsageEvent.input_tokens, 0) + func.coalesce(AIUsageEvent.output_tokens, 0)), 0))
        .where(AIUsageEvent.tenant_id == tenant_id, AIUsageEvent.purpose == PURPOSE, AIUsageEvent.created_at >= month_start())
    ) or 0)
    return {"month_start": month_start(), "tokens_used": used, "monthly_token_limit": limit,
            "remaining": max(limit - used, 0), "exhausted": used >= limit}


# --- accept ------------------------------------------------------------------------------------------

def find_job(db: Session, tenant_id: uuid.UUID, key: str) -> IngestionJob | None:
    return db.scalar(select(IngestionJob).where(IngestionJob.tenant_id == tenant_id, IngestionJob.idempotency_key == key))


def _recent_twin(db: Session, incident: Incident) -> Incident | None:
    """An incident of the same tenant with the same error fingerprint, created within the dedupe
    window, that is analysed, being analysed or waiting in the queue."""
    if not incident.fingerprint:
        return None
    since = now() - timedelta(hours=get_settings().ingest_dedupe_hours)
    queued = exists().where(IngestionJob.incident_id == Incident.id, IngestionJob.status.in_(("queued", "analyzing")))
    succeeded = exists().where(Analysis.incident_id == Incident.id, Analysis.status == "succeeded")
    return db.scalars(
        select(Incident)
        .where(Incident.tenant_id == incident.tenant_id, Incident.fingerprint == incident.fingerprint,
               Incident.id != incident.id, Incident.created_at >= since,
               or_(Incident.status == "analyzing", succeeded, queued))
        .order_by(Incident.created_at.desc())
        .limit(1)
    ).first()


def _decide(db: Session, job: IngestionJob, incident: Incident) -> None:
    if not get_settings().analysis_enabled:
        job.status, job.status_detail = "analysis_disabled", "CROSSSIGHT_ANALYSIS_ENABLED is off."
    elif incident.primary_evidence_id is None:
        job.status, job.status_detail = "no_error_found", "The parser found no error or failure line in this log."
    elif (twin := _recent_twin(db, incident)) is not None:
        job.status = "duplicate_skipped"
        job.duplicate_of_incident_id = twin.id
        job.status_detail = f"Same error fingerprint as incident {twin.id} ({twin.title}); not sent to Claude again."
    else:
        job.status, job.next_attempt_at, job.status_detail = "queued", now(), None
    if job.status != "queued":
        job.completed_at = now()


def trim_text(text: str, max_bytes: int) -> str:
    """Head and tail of a log that is too large, with a marker between them."""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    head, tail = max_bytes // 5, max_bytes - max_bytes // 5 - 200
    omitted = len(data) - head - tail
    return (data[:head].decode("utf-8", "ignore") + f"\n... [CrossSight: {omitted} bytes omitted from the middle of this log] ...\n"
            + data[-tail:].decode("utf-8", "ignore"))


def accept(db: Session, *, tenant_id: uuid.UUID, token_id: uuid.UUID | None, data: bytes, text: str,
           filename: str | None, meta: dict[str, str], idempotency_key: str | None, source: str = "ingest_api",
           connector_id: uuid.UUID | None = None, external_ref: str | None = None) -> tuple[IngestionJob, bool]:
    """Store one received log (pushed by an ETL server, or polled from IICS). Returns (job, created);
    created is False for a repeated delivery."""
    sha = content_hash(data)
    key = idempotency_key or derive_key(meta, sha)
    existing = find_job(db, tenant_id, key)
    if existing is not None:
        return existing, False

    job = IngestionJob(tenant_id=tenant_id, token_id=token_id, idempotency_key=key, content_sha256=sha,
                       size_bytes=len(data), filename=filename, source_metadata=meta, status="received")
    db.add(job)
    try:
        db.commit()
    except IntegrityError:  # a concurrent delivery with the same key won the race
        db.rollback()
        existing = find_job(db, tenant_id, key)
        assert existing is not None
        return existing, False

    platform = meta.get("platform")
    try:
        incident = create_incident(
            db, text=text, platform=Platform(platform) if platform else None, source=source, filename=filename,
            metadata={k: v for k, v in meta.items() if k != "platform"}, tenant_id=tenant_id,
            external_ref=external_ref or meta.get("run_id"), connector_id=connector_id,
        )
    except Exception as exc:
        db.rollback()
        log.exception("Could not create an incident for ingestion job %s", job.id)
        job.status, job.status_detail, job.completed_at = "failed", f"Could not read the log: {exc}"[:2000], now()
        db.commit()
        return job, True

    job.incident_id = incident.id
    _decide(db, job, incident)
    db.commit()
    return job, True


# --- processing --------------------------------------------------------------------------------------

def claim(db: Session, job_id: uuid.UUID | None = None, limit: int = 5) -> list[uuid.UUID]:
    t = now()
    stmt = select(IngestionJob).where(
        or_(
            (IngestionJob.status == "queued") & (IngestionJob.next_attempt_at <= t),
            (IngestionJob.status == "analyzing") & (IngestionJob.lease_until < t),
        )
    )
    if job_id is not None:
        stmt = stmt.where(IngestionJob.id == job_id)
    jobs = db.scalars(stmt.order_by(IngestionJob.next_attempt_at).limit(limit).with_for_update(skip_locked=True)).all()
    for job in jobs:
        job.status = "analyzing"
        job.lease_until = t + LEASE
        job.attempts += 1
    db.commit()
    return [j.id for j in jobs]


def _finish(job: IngestionJob, status: str, detail: str | None) -> None:
    job.status, job.status_detail, job.lease_until, job.completed_at = status, detail, None, now()


def process_job(db: Session, job_id: uuid.UUID, call: ModelCall | None = None) -> IngestionJob:
    settings = get_settings()
    job = db.get(IngestionJob, job_id)
    assert job is not None
    incident = db.get(Incident, job.incident_id) if job.incident_id else None
    if incident is None:
        _finish(job, "failed", "The incident was deleted before it was analysed.")
        db.commit()
        return job
    # Someone pressed Analyse after the log arrived: do not pay for a second analysis.
    if db.scalar(select(exists().where(Analysis.incident_id == incident.id, Analysis.status == "succeeded",
                                       Analysis.created_at >= job.created_at))):
        _finish(job, "analyzed", "Analysed by a person before the automatic run.")
        db.commit()
        return job
    if not settings.analysis_enabled:
        _finish(job, "analysis_disabled", "CROSSSIGHT_ANALYSIS_ENABLED is off.")
        db.commit()
        return job
    b = budget(db, job.tenant_id)
    if b["exhausted"]:
        _finish(job, "budget_exhausted", f"This month's automatic-analysis budget ({b['monthly_token_limit']:,} tokens) is used up. "
                                        "Press Analyse on the incident to run it by hand.")
        db.commit()
        notify(db, job)
        return job

    analysis = run_analysis(db, incident.id, call=call, purpose=PURPOSE)
    job = db.get(IngestionJob, job_id)
    assert job is not None
    if analysis.status == "succeeded":
        _finish(job, "analyzed", None)
    elif analysis.transient_error and job.attempts < settings.ingest_max_attempts:
        wait = settings.ingest_retry_base_seconds * 2 ** (job.attempts - 1)
        job.status, job.lease_until = "queued", None
        job.next_attempt_at = now() + timedelta(seconds=wait)
        job.status_detail = (f"{analysis.error} Automatic retry {job.attempts + 1} of {settings.ingest_max_attempts} "
                             f"after {job.next_attempt_at:%Y-%m-%d %H:%M} UTC.")
        incident.analysis_error = job.status_detail
    else:
        _finish(job, "failed", analysis.error)
    db.commit()
    notify(db, job)
    return job


def notify(db: Session, job: IngestionJob) -> None:
    """Post the outcome to the tenant's support channel when it asked for it (app/services/ingest_notify.py)."""
    from . import ingest_notify

    if job.status in ingest_notify.FINAL:
        try:
            ingest_notify.send(db, job.id)
        except Exception:  # a notification problem must never undo or block the investigation
            log.exception("Notification for ingestion job %s failed", job.id)
            db.rollback()


def run_due(limit: int = 5, call: ModelCall | None = None, job_id: uuid.UUID | None = None) -> int:
    """Claim and process due jobs, each in its own session. Returns how many were processed."""
    from ..db import session_factory

    with session_factory()() as db:
        ids = claim(db, job_id=job_id, limit=limit)
    for jid in ids:
        try:
            with session_factory()() as db:
                process_job(db, jid, call=call)
        except Exception:  # keep the worker alive; the lease expires and the job is retried
            log.exception("Ingestion job %s failed unexpectedly", jid)
    return len(ids)


def run_now(job_id: uuid.UUID) -> None:
    """Background task after a push: start this job straight away instead of at the next poll."""
    run_due(limit=1, job_id=job_id)


def retry(db: Session, job: IngestionJob) -> None:
    job.status, job.status_detail, job.attempts = "queued", None, 0
    job.notified_at, job.notify_error = None, None
    job.next_attempt_at, job.lease_until, job.completed_at = now(), None, None


# --- worker ------------------------------------------------------------------------------------------

_stop = threading.Event()
_thread: threading.Thread | None = None


def _loop() -> None:
    from . import jobs, mapping_index
    from ..db import session_factory
    from .iics_poller import poll_due

    poll = max(get_settings().ingest_worker_poll_seconds, 1)
    while not _stop.is_set():
        try:
            poll_due()
        except Exception:
            log.exception("IICS polling error")
        try:
            with session_factory()() as db:
                jobs.release_orphans(db)
            while jobs.run_one() and not _stop.is_set():
                pass
        except Exception:
            log.exception("Background job worker error")
        try:
            with session_factory()() as db:
                while mapping_index.run_one(db) and not _stop.is_set():
                    pass
        except Exception:
            log.exception("Mapping reader error")
        try:
            while run_due() and not _stop.is_set():
                pass
        except Exception:
            log.exception("Ingestion worker error")
        _stop.wait(poll)


def start_worker() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="ingestion-worker", daemon=True)
    _thread.start()


def stop_worker() -> None:
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=5)
