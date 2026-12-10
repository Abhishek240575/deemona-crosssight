"""Tell the support channel (Slack, Microsoft Teams or a generic webhook, configured under Remediation >
Delivery settings) what an automatic investigation found, evidence first:

    [CrossSight] s_m_LOAD_DIM_CUSTOMER failed: ORA-00001 database constraint
    Pipeline: wf_DAILY_CUSTOMER_LOAD / s_m_LOAD_DIM_CUSTOMER (powercenter, PROD)
    Log line 11: ORA-00001: unique constraint (DW.PK_DIM_CUSTOMER) violated
    Root cause (confirmed by the log): Rows inserted into DIM_CUSTOMER duplicate ...
    First step: Deduplicate in the mapping (risk medium, needs approval)
    Severity: high
    <link>

Sent once per ingestion job, when it reaches its final state (analysed, failed, budget used up), and
for a repeat of a recent error only when the tenant also asked for repeats. Delivery problems are
recorded on the job and never affect the investigation."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Analysis, Incident, IngestionJob, LogEventRow, RemediationSettings
from ..security import audit
from . import webhooks
from .remediation import _hook

log = logging.getLogger(__name__)

FINAL = {"analyzed", "failed", "budget_exhausted", "duplicate_skipped"}
STATUS_LINE = {
    "failed": "The automatic investigation failed",
    "budget_exhausted": "Not investigated: this month's automatic-analysis budget is used up",
}
EVIDENCE_LABEL = {
    "confirmed": "confirmed by the log",
    "probable": "probable",
    "possible": "possible",
    "insufficient_evidence": "the log does not show it",
}


def _link(incident_id: uuid.UUID | None) -> str | None:
    base = get_settings().ui_url
    return f"{base}/incidents/{incident_id}" if base and incident_id else None


def _clip(s: str | None, n: int = 300) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _latest(db: Session, incident_id: uuid.UUID) -> Analysis | None:
    return db.scalars(select(Analysis).where(Analysis.incident_id == incident_id, Analysis.status == "succeeded")
                      .order_by(Analysis.created_at.desc()).limit(1)).first()


def message(db: Session, job: IngestionJob, incident: Incident) -> tuple[str, list[str], dict[str, Any]]:
    meta = job.source_metadata or {}
    pipeline = " / ".join(x for x in (incident.workflow, incident.session) if x) or incident.title
    where = ", ".join(x for x in (incident.platform, meta.get("environment")) if x)
    lines = [f"Pipeline: {pipeline} ({where})"]

    primary = None
    if incident.primary_evidence_id:
        primary = db.scalar(select(LogEventRow).where(LogEventRow.incident_id == incident.id,
                                                      LogEventRow.evidence_id == incident.primary_evidence_id))
    if primary is not None:
        lines.append(f"Log line {primary.line_start}: {_clip(primary.message)}")
    elif incident.primary_error_message:
        lines.append(f"Error: {_clip(incident.primary_error_message)}")

    data: dict[str, Any] = {"event": "crosssight.auto_investigation", "status": job.status, "incident_id": str(incident.id),
                            "ingestion_id": str(job.id), "platform": incident.platform, "error_code": incident.primary_error_code}
    analysed_by = incident
    if job.status == "duplicate_skipped" and job.duplicate_of_incident_id:
        twin = db.get(Incident, job.duplicate_of_incident_id)
        if twin is not None and twin.tenant_id == incident.tenant_id:
            analysed_by = twin
            lines.append(f"Same error as a recent incident, so it was not analysed again: {twin.title}"
                         + (f" {_link(twin.id)}" if _link(twin.id) else ""))
            data["duplicate_of_incident_id"] = str(twin.id)

    latest = _latest(db, analysed_by.id)
    result = (latest.result or {}) if latest else {}
    if job.status in STATUS_LINE:
        lines.append(f"{STATUS_LINE[job.status]}: {_clip(job.status_detail, 200)}" if job.status_detail else STATUS_LINE[job.status])
    if result:
        rc = result.get("root_cause") or {}
        status = rc.get("evidence_status", "")
        prefix = "Earlier root cause" if analysed_by is not incident else "Root cause"
        lines.append(f"{prefix} ({EVIDENCE_LABEL.get(status, status)}): {_clip(rc.get('statement'), 400)}")
        steps = result.get("remediation") or []
        if steps:
            s = steps[0]
            lines.append(f"First step: {_clip(s.get('step'), 200)} (risk {s.get('risk', '?')}"
                         + (", needs approval)" if s.get("requires_approval") else ")"))
        if result.get("severity"):
            lines.append(f"Severity: {result['severity']}")
        data.update(root_cause=rc.get("statement"), evidence_status=status, severity=result.get("severity"))

    subject = incident.session or incident.workflow or incident.title
    what = " ".join(x for x in (incident.primary_error_code, (incident.category or incident.preliminary_category or "").replace("_", " ")) if x)
    title = f"[CrossSight] {subject} failed" + (f": {what}" if what else "")
    if job.status == "duplicate_skipped":
        title = f"[CrossSight] {subject} failed again" + (f": {what}" if what else "")
    return title[:250], lines, data


def notify_job(job_id: uuid.UUID) -> None:
    """Entry point for the worker and background tasks: opens its own session, never raises."""
    from ..db import session_factory

    try:
        with session_factory()() as db:
            send(db, job_id)
    except Exception:
        log.exception("Notification for ingestion job %s failed", job_id)


def send(db: Session, job_id: uuid.UUID) -> bool:
    job = db.get(IngestionJob, job_id)
    if job is None or job.status not in FINAL or job.notified_at is not None or job.incident_id is None:
        return False
    cfg = db.get(RemediationSettings, job.tenant_id)
    if cfg is None or not cfg.notify_auto_investigations:
        return False
    if job.status == "duplicate_skipped" and not cfg.notify_repeats:
        return False
    url = _hook(cfg, "support")
    if not url:
        job.notify_error = "No support webhook is configured (Remediation > Delivery settings)."
        db.commit()
        return False
    incident = db.get(Incident, job.incident_id)
    if incident is None:
        return False
    title, lines, data = message(db, job, incident)
    try:
        webhooks.post(url, webhooks.payload(cfg.webhook_format, title, lines, _link(incident.id), data))
    except webhooks.WebhookError as exc:
        job.notify_error = str(exc)[:1000]
        audit.record_as(db, "ingest.notify_failed", tenant_id=job.tenant_id, actor="system", outcome="failure",
                        target_type="ingestion_job", target_id=job.id, details={"error": job.notify_error})
        db.commit()
        return False
    job.notified_at = datetime.now(timezone.utc)
    job.notify_error = None
    db.commit()
    return True
