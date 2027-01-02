"""Recoverable jobs a person starts: investigations (upload, paste, import, re-run, feedback) and mapping repairs.

The request stores a job and starts it in the background straight away. While it runs, a heartbeat renews
its lease. If the process stops half-way (deploy, restart, free-plan sleep), the lease runs out and the
worker of the next process runs the job again, at most MAX_ATTEMPTS times, so a log that crashes the process
cannot do so for ever. A Claude failure is not retried here: the person sees it and decides.

The monthly budget for these investigations is also here. Automatic investigations have their own queue
and budget (app/services/ingestion.py)."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AIUsageEvent, Analysis, BackgroundJob, Incident, IngestionJob
from .incidents import FEEDBACK_PURPOSE, run_analysis
from .ingestion import month_start
from . import repairs

log = logging.getLogger(__name__)

KIND_ANALYSIS = "incident_analysis"
MANUAL_PURPOSES = ("incident_analysis", FEEDBACK_PURPOSE, repairs.PURPOSE)
LEASE = timedelta(minutes=2)
HEARTBEAT_SECONDS = 30
MAX_ATTEMPTS = 3
ORPHAN_AFTER = timedelta(minutes=30)
INTERRUPTED = "The analysis was interrupted because CrossSight restarted. Press Re-run analysis to start it again."


def now() -> datetime:
    return datetime.now(timezone.utc)


# --- budget ------------------------------------------------------------------------------------------

def manual_budget(db: Session, tenant_id: uuid.UUID) -> dict[str, Any]:
    limit = get_settings().manual_analysis_monthly_tokens
    used = int(db.scalar(
        select(func.coalesce(func.sum(func.coalesce(AIUsageEvent.input_tokens, 0) + func.coalesce(AIUsageEvent.output_tokens, 0)), 0))
        .where(AIUsageEvent.tenant_id == tenant_id, AIUsageEvent.purpose.in_(MANUAL_PURPOSES),
               AIUsageEvent.created_at >= month_start())
    ) or 0)
    return {"month_start": month_start(), "tokens_used": used, "monthly_token_limit": limit,
            "remaining": max(limit - used, 0), "exhausted": used >= limit}


def budget_message(b: dict[str, Any]) -> str:
    if b["monthly_token_limit"] <= 0:
        return ("Investigations started by people are turned off. "
                "An administrator can turn them on with CROSSSIGHT_MANUAL_ANALYSIS_MONTHLY_TOKENS.")
    return (f"This month's budget for investigations started by people ({b['monthly_token_limit']:,} tokens) is used up. "
            "It resets on the 1st (UTC), or an administrator can raise CROSSSIGHT_MANUAL_ANALYSIS_MONTHLY_TOKENS.")


# --- queue -------------------------------------------------------------------------------------------

def enqueue_analysis(db: Session, incident: Incident, *, user_id: uuid.UUID | None,
                     feedback_id: uuid.UUID | None = None) -> BackgroundJob:
    """Add the job to the caller's transaction and mark the incident as being analysed."""
    job = BackgroundJob(tenant_id=incident.tenant_id, kind=KIND_ANALYSIS, incident_id=incident.id, created_by_user_id=user_id,
                        payload={"feedback_id": str(feedback_id)} if feedback_id else {})
    incident.status = "analyzing"
    db.add(job)
    db.flush()
    return job


def claim(db: Session, job_id: uuid.UUID | None = None) -> uuid.UUID | None:
    """Take one job that is waiting, or whose process stopped renewing its lease."""
    t = now()
    stmt = select(BackgroundJob).where(
        (BackgroundJob.status == "queued") | ((BackgroundJob.status == "running") & (BackgroundJob.lease_until < t)))
    if job_id is not None:
        stmt = stmt.where(BackgroundJob.id == job_id)
    job = db.scalars(stmt.order_by(BackgroundJob.created_at).limit(1).with_for_update(skip_locked=True)).first()
    if job is None:
        return None
    if job.attempts >= MAX_ATTEMPTS:
        _finish(job, "failed", f"Interrupted {job.attempts} times.")
        incident = db.get(Incident, job.incident_id) if job.incident_id else None
        if incident is not None and incident.status == "analyzing":
            incident.status, incident.analysis_error = "analysis_failed", INTERRUPTED
        if job.kind == repairs.KIND_REPAIR:
            repairs.fail(db, job.payload["repair_id"], repairs.INTERRUPTED)
        db.commit()
        return claim(db, job_id)
    job.status, job.lease_until, job.attempts = "running", t + LEASE, job.attempts + 1
    db.commit()
    return job.id


def _finish(job: BackgroundJob, status: str, error: str | None = None) -> None:
    job.status, job.error, job.lease_until, job.completed_at = status, error, None, now()


class _Heartbeat:
    """Renews the lease while the job runs, so a long analysis is never started twice."""

    def __init__(self, job_id: uuid.UUID):
        self._job_id, self._stop = job_id, threading.Event()
        self._thread = threading.Thread(target=self._beat, name="job-heartbeat", daemon=True)

    def _beat(self) -> None:
        from ..db import session_factory

        while not self._stop.wait(HEARTBEAT_SECONDS):
            try:
                with session_factory()() as db:
                    db.execute(update(BackgroundJob).where(BackgroundJob.id == self._job_id, BackgroundJob.status == "running")
                               .values(lease_until=now() + LEASE))
                    db.commit()
            except Exception:
                log.exception("Could not renew the lease of job %s", self._job_id)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


def _process(db: Session, job_id: uuid.UUID) -> None:
    job = db.get(BackgroundJob, job_id)
    if job is not None and job.kind == repairs.KIND_REPAIR:
        r = repairs.run(db, uuid.UUID(job.payload["repair_id"]))
        failed = r is not None and r.status == "failed"
        _finish(job, "failed" if failed else "succeeded", r.reason if failed else None)
        db.commit()
        return
    incident = db.get(Incident, job.incident_id) if job and job.incident_id else None
    if job is None or incident is None:  # deleted meanwhile
        return
    feedback_id = uuid.UUID(job.payload["feedback_id"]) if job.payload.get("feedback_id") else None
    # The previous process may have stored the result and died before closing the job: do not pay again.
    if job.attempts > 1 and db.scalar(select(exists().where(
            Analysis.incident_id == incident.id, Analysis.created_at >= job.created_at,
            Analysis.feedback_id.is_not_distinct_from(feedback_id)))):
        if incident.status == "analyzing":
            incident.status = "analyzed"
        _finish(job, "succeeded")
        db.commit()
        return
    if feedback_id:
        analysis = run_analysis(db, incident.id, purpose=FEEDBACK_PURPOSE, feedback_id=feedback_id)
    else:
        analysis = run_analysis(db, incident.id)
    job = db.get(BackgroundJob, job_id)
    if job is not None:
        _finish(job, analysis.status, analysis.error)
        db.commit()


def run_one(job_id: uuid.UUID | None = None) -> bool:
    """Claim and run one job. Returns False when there was nothing to do."""
    from ..db import session_factory

    with session_factory()() as db:
        claimed = claim(db, job_id)
    if claimed is None:
        return False
    try:
        with _Heartbeat(claimed), session_factory()() as db:
            _process(db, claimed)
    except Exception as exc:  # keep the worker alive, and never leave the incident "analyzing"
        log.exception("Background job %s failed unexpectedly", claimed)
        with session_factory()() as db:
            job = db.get(BackgroundJob, claimed)
            if job is not None:
                _finish(job, "failed", f"Unexpected error: {exc}"[:2000])
                incident = db.get(Incident, job.incident_id) if job.incident_id else None
                if incident is not None and incident.status == "analyzing":
                    incident.status, incident.analysis_error = "analysis_failed", job.error
                if job.kind == repairs.KIND_REPAIR:
                    repairs.fail(db, job.payload["repair_id"], "The repair stopped on an unexpected error. The original is unaffected.")
                db.commit()
    return True


def run_now(job_id: uuid.UUID) -> None:
    """Background task after the request: start this job without waiting for the worker."""
    run_one(job_id)


def release_orphans(db: Session) -> int:
    """Incidents left "analyzing" with no job behind them (interrupted before jobs existed): mark them
    failed so they can be run again."""
    active_job = exists().where(BackgroundJob.incident_id == Incident.id, BackgroundJob.status.in_(("queued", "running")))
    active_push = exists().where(IngestionJob.incident_id == Incident.id, IngestionJob.status.in_(("queued", "analyzing")))
    n = db.execute(
        update(Incident).where(Incident.status == "analyzing", Incident.updated_at < now() - ORPHAN_AFTER, ~active_job, ~active_push)
        .values(status="analysis_failed", analysis_error=INTERRUPTED).execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    return n
