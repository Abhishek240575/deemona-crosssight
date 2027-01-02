"""Incident lifecycle: ingest a log, triage it deterministically, run the Claude analysis."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..analysis.analyzer import AnalysisError, ModelCall, analyze
from ..analysis.prompt import PreviousAttempt, build_user_message
from ..analysis.signatures import match_signatures
from ..config import get_settings
from ..models import AIUsageEvent, Analysis, AnalysisFeedback, Incident, LogEventRow
from ..parsing.base import LogEvent, ParsedLog, Platform
from ..parsing.parser import parse_log
from ..parsing.triage import fingerprint, preliminary_category, select_evidence, select_primary_error
from .mapping_design import findings_for, migration_for, prompt_definition
from .rca import findings_for_prompt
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
                kind=e.kind,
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


# Feedback verdicts that ask for a different answer. "worked" confirms an attempt instead.
REJECTING_VERDICTS = ("partly_right", "wrong", "not_helpful")
FEEDBACK_PURPOSE = "feedback_reanalysis"
# Earlier rejected attempts sent back to Claude, newest last. Older ones are summarised away.
MAX_PREVIOUS_ATTEMPTS = 5


def previous_attempts(db: Session, incident_id: uuid.UUID) -> list[PreviousAttempt]:
    """Every rejected attempt of this incident with the engineer's latest verdict on it, oldest first."""
    rows = db.execute(
        select(Analysis, AnalysisFeedback)
        .join(AnalysisFeedback, AnalysisFeedback.analysis_id == Analysis.id)
        .where(Analysis.incident_id == incident_id, Analysis.status == "succeeded")
        .order_by(Analysis.attempt, AnalysisFeedback.created_at)
    ).all()
    latest: dict[uuid.UUID, tuple[Analysis, AnalysisFeedback]] = {}
    for a, f in rows:
        latest[a.id] = (a, f)  # later feedback on the same attempt wins
    out = []
    for a, f in latest.values():
        if f.verdict not in REJECTING_VERDICTS:
            continue
        rc = (a.result or {}).get("root_cause") or {}
        out.append(
            PreviousAttempt(
                attempt=a.attempt,
                root_cause=rc.get("statement", "(no root cause recorded)"),
                evidence_status=rc.get("evidence_status", "unknown"),
                remediation=[r.get("step", "") for r in (a.result or {}).get("remediation", [])],
                verdict=f.verdict,
                reason=f.reason,
                tried=f.tried,
            )
        )
    return out[-MAX_PREVIOUS_ATTEMPTS:]


def reinvestigations_used(db: Session, incident_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(Analysis).where(Analysis.incident_id == incident_id, Analysis.feedback_id.is_not(None))
    ) or 0


def record_feedback(db: Session, *, incident: Incident, analysis: Analysis, verdict: str, reason: str, tried: str,
                    reinvestigate: bool, user_id: uuid.UUID | None, user_email: str | None) -> AnalysisFeedback:
    fb = AnalysisFeedback(
        tenant_id=incident.tenant_id, incident_id=incident.id, analysis_id=analysis.id, user_id=user_id,
        user_email=user_email, verdict=verdict, reason=reason.strip(), tried=tried.strip(),
        reinvestigation_requested=reinvestigate,
    )
    db.add(fb)
    db.flush()
    return fb


def run_analysis(db: Session, incident_id: uuid.UUID, call: ModelCall | None = None,
                 purpose: str = "incident_analysis", feedback_id: uuid.UUID | None = None) -> Analysis:
    """Investigate the incident. With `feedback_id` this is a re-investigation: every attempt an
    engineer rejected so far (root cause, fix, reason, what they tried) goes to Claude as context."""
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
    if incident.title.endswith(": unknown") and t.category != "unknown":
        incident.title = _title(t, source_meta, incident.log_filename)  # the parser recognises it now
    db.flush()
    similar = find_similar(db, incident)
    # Rejected attempts are context for every later run, not only the one the feedback started.
    earlier = previous_attempts(db, incident.id)
    findings = findings_for(incident, t.evidence)
    migration = migration_for(incident, t.evidence)
    signatures = match_signatures(t.evidence)
    checked = findings_for_prompt(db, incident.id)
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
        previous_attempts=earlier,
        design_findings=[f.to_dict() for f in findings],
        mapping_definition=prompt_definition(incident, t.evidence, findings),
        migration_findings=[f.to_dict() for f in migration],
        signatures=signatures,
        engineer_findings=checked,
    )
    attempt = (db.scalar(select(func.max(Analysis.attempt)).where(Analysis.incident_id == incident.id)) or 0) + 1
    try:
        outcome = analyze(user_message, t.evidence, call=call, has_feedback=bool(earlier),
                          finding_ids={f.id for f in findings}, migration_ids={f.id for f in migration},
                          signatures=signatures, preliminary_category=t.category, has_findings=bool(checked))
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
    analysis.attempt = attempt
    analysis.feedback_id = feedback_id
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


def analysis_task(incident_id: uuid.UUID, feedback_id: uuid.UUID | None = None) -> None:
    """Entry point for FastAPI background tasks: opens its own DB session."""
    from ..db import session_factory

    with session_factory()() as db:
        if feedback_id is None:
            run_analysis(db, incident_id)
        else:
            run_analysis(db, incident_id, purpose=FEEDBACK_PURPOSE, feedback_id=feedback_id)
