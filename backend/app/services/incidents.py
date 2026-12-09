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
from ..models import Analysis, Incident, LogEventRow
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
) -> Incident:
    metadata = metadata or {}
    t = triage(text, platform)
    facts = {**t.parsed.facts, **{k: v for k, v in metadata.items() if v}}
    fp = fingerprint(t.parsed.platform.value, t.primary)
    incident = Incident(
        title=_title(t, metadata, filename),
        platform=t.parsed.platform.value,
        source=source,
        status="new",
        connector_id=connector_id,
        external_ref=external_ref,
        workflow=facts.get("workflow"),
        session=facts.get("session") or facts.get("task"),
        mapping=facts.get("mapping"),
        folder=facts.get("folder"),
        run_id=facts.get("run_id"),
        occurred_at=facts.get("occurred_at") or facts.get("first_timestamp"),
        facts=facts,
        log_filename=filename,
        raw_log=text,
        log_format=t.parsed.format,
        total_lines=t.parsed.total_lines,
        primary_evidence_id=t.primary.evidence_id if t.primary else None,
        primary_error_code=(t.primary.code or (t.primary.external_codes[0] if t.primary.external_codes else None)) if t.primary else None,
        primary_error_message=t.primary.message if t.primary else None,
        external_codes=t.primary.external_codes if t.primary else [],
        preliminary_category=t.category,
        fingerprint=fp.key if fp else None,
        normalized_error=fp.normalized_error if fp else None,
    )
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
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident


def run_analysis(db: Session, incident_id: uuid.UUID, call: ModelCall | None = None) -> Analysis:
    settings = get_settings()
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise ValueError(f"Incident {incident_id} not found")
    incident.status = "analyzing"
    db.commit()

    t = triage(incident.raw_log, Platform(incident.platform))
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
