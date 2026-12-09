"""Incident lifecycle: ingest a log, triage it deterministically, run the Claude analysis."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..analysis.analyzer import AnalysisError, ModelCall, analyze
from ..analysis.prompt import build_user_message
from ..config import get_settings
from ..models import AIUsageEvent, Analysis, Incident, LogEventRow
from ..parsing.base import LogEvent, ParsedLog, Platform
from ..parsing.parser import parse_log
from ..parsing.triage import fingerprint, preliminary_category, select_evidence, select_primary_error
from .similarity import find_similar, recurrence_count

log = logging.getLogger(__name__)


@dataclass
class Triage:
    parsed: ParsedLog
    primary: LogEvent | None
    category: str
    evidence: list[LogEvent]
    omitted_problems: int


def triage(text: str, platform: Platform | None) -> Triage:
    settings = get_settings()
    parsed = parse_log(text, platform)
    primary = select_primary_error(parsed)
    evidence = select_evidence(parsed, primary, settings.evidence_context_lines, settings.max_evidence_items)
    chosen = {id(e) for e in evidence}
    omitted = sum(1 for e in parsed.problems if id(e) not in chosen)
    return Triage(parsed, primary, preliminary_category(parsed, primary), evidence, omitted)


def _title(t: Triage, metadata: dict[str, str], filename: str | None) -> str:
    facts = {**t.parsed.facts, **{k: v for k, v in metadata.items() if v}}
    subject = facts.get("task") or facts.get("session") or facts.get("workflow") or filename or "Uploaded log"
    if t.primary is None:
        return f"{subject}: no errors found"
    code = t.primary.code or (t.primary.external_codes[0] if t.primary.external_codes else "")
    what = t.category.replace("_", " ")
    return f"{subject}: {code} {what}".strip()[:300]


_SOURCE_META_KEYS = {"workflow", "session", "folder", "task", "run_id", "occurred_at", "failed_at_utc", "iics_activity_error", "iics_task_type", "iics_task_id",
                     "environment"}


def apply_triage(incident: Incident, t: Triage, metadata: dict[str, str]) -> None:
    """Write the deterministic parse/triage results onto the incident. Used at ingest and again
    before each analysis, so incidents pick up parser improvements when re-analysed."""
    facts = {**t.parsed.facts, **{k: v for k, v in metadata.items() if v}}
    fp = fingerprint(t.parsed.platform.value, t.primary)
    incident.platform = t.parsed.platform.value
    incident.workflow = facts.get("workflow")
    incident.session = facts.get("session") or facts.get("task")
    incident.mapping = facts.get("mapping")
    incident.folder = facts.get("folder")
    incident.run_id = facts.get("run_id")
    incident.occurred_at = facts.get("occurred_at") or facts.get("first_timestamp")
    incident.facts = facts
    incident.log_format = t.parsed.format
    incident.total_lines = t.parsed.total_lines
    incident.primary_evidence_id = t.primary.evidence_id if t.primary else None
    incident.primary_error_code = (
        (t.primary.code or (t.primary.external_codes[0] if t.primary.external_codes else None)) if t.primary else None
    )
    incident.primary_error_message = t.primary.message if t.primary else None
    incident.external_codes = t.primary.external_codes if t.primary else []
    incident.preliminary_category = t.category
    incident.fingerprint = fp.key if fp else None
    incident.normalized_error = fp.normalized_error if fp else None
    incident.events.clear()
    for e in t.evidence:
        incident.events.append(
            LogEventRow(
                evidence_id=e.evidence_id,
                line_start=e.line_start,
                line_end=e.line_end,
                severity=e.severity.value,
                code=e.code,
                timestamp=e.timestamp,
                thread=e.thread,
                message=e.message,
                external_codes=e.external_codes,
            )
        )


def create_incident(
    db: Session,
    *,
    text: str,
    platform: Platform | None,
    source: str,
    filename: str | None = None,
    metadata: dict[str, str] | None = None,
    connector_id: uuid.UUID | None = None,
    external_ref: str | None = None,
    tenant_id: uuid.UUID,
    created_by_user_id: uuid.UUID | None = None,
) -> Incident:
    metadata = metadata or {}
    t = triage(text, platform)
    incident = Incident(
        title=_title(t, metadata, filename),
        tenant_id=tenant_id,
        created_by_user_id=created_by_user_id,
        source=source,
        status="new",
        connector_id=connector_id,
        external_ref=external_ref,
        log_filename=filename,
        raw_log=text,
        facts={},
    )
    apply_triage(incident, t, metadata)
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident


def run_analysis(db: Session, incident_id: uuid.UUID, call: ModelCall | None = None,
                 purpose: str = "incident_analysis") -> Analysis:
    settings = get_settings()
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise ValueError(f"Incident {incident_id} not found")
    incident.status = "analyzing"
    db.commit()

    t = triage(incident.raw_log, Platform(incident.platform))
    # Re-apply the current parser's results so incidents pick up parser improvements, keeping
    # the values that came from the uploader or the source system. Old rows go first: the
    # (incident, evidence_id) index is unique.
    source_meta = {k: v for k, v in (incident.facts or {}).items() if k in _SOURCE_META_KEYS and v}
    incident.events.clear()
    db.flush()
    apply_triage(incident, t, source_meta)
    db.flush()
    similar = find_similar(db, incident)
    user_message = build_user_message(
        platform=incident.platform,
        facts=incident.facts or {},
        log_format=t.parsed.format,
        total_lines=t.parsed.total_lines,
        total_events=len(t.parsed.events),
        primary=t.primary,
        preliminary_category=t.category,
        evidence=t.evidence,
        omitted_problem_count=t.omitted_problems,
        similar=similar,
        recurrence_count=recurrence_count(db, incident),
    )
    try:
        outcome = analyze(user_message, t.evidence, call=call)
    except AnalysisError as exc:
        analysis = Analysis(incident_id=incident.id, status="failed", model=settings.claude_model, error=str(exc))
        analysis.transient_error = exc.transient
        incident.status = "analysis_failed"
        incident.analysis_error = str(exc)
    except Exception as exc:  # unexpected: keep the incident usable and record why
        log.exception("Analysis failed for incident %s", incident.id)
        analysis = Analysis(incident_id=incident.id, status="failed", model=settings.claude_model, error=f"Unexpected error: {exc}")
        incident.status = "analysis_failed"
        incident.analysis_error = str(exc)
    else:
        analysis = Analysis(
            incident_id=incident.id,
            status="succeeded",
            model=outcome.model,
            result=outcome.result.model_dump(),
            validation_warnings=outcome.warnings,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            similar_incident_ids=[str(s.id) for s in similar],
        )
        incident.status = "resolved" if incident.resolved_at else "analyzed"
        incident.severity = outcome.result.severity
        incident.category = outcome.result.category
        incident.analysis_error = None
    db.add(analysis)
    db.flush()
    db.add(
        AIUsageEvent(
            tenant_id=incident.tenant_id,
            incident_id=incident.id,
            analysis_id=analysis.id,
            purpose=purpose,
            model=analysis.model,
            status=analysis.status,
            input_tokens=analysis.input_tokens,
            output_tokens=analysis.output_tokens,
        )
    )
    db.commit()
    db.refresh(analysis)
    return analysis


def resolve_incident(db: Session, incident: Incident, notes: str) -> Incident:
    incident.resolution_notes = notes
    incident.resolved_at = datetime.now(timezone.utc)
    incident.status = "resolved"
    db.commit()
    db.refresh(incident)
    return incident


def analysis_task(incident_id: uuid.UUID) -> None:
    """Entry point for FastAPI background tasks: opens its own DB session."""
    from ..db import session_factory

    with session_factory()() as db:
        run_analysis(db, incident_id)
