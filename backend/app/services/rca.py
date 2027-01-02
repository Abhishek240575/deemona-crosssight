"""Evidence-based RCA and validation.

Builds one view of an incident that keeps apart what the log says (evidence), what CrossSight
believes (inference) and what a person or system still has to check (validation), and records the
results of those checks and the final resolution. Statuses here are derived, never stored: a cause
is only `confirmed` and a fix only `verified` when an engineer recorded that it was."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..analysis.signatures import Signature, extracted_entities, match_signatures
from ..models import Analysis, Incident, IncidentResolution, LogEventRow, RcaValidationResult
from ..parsing.base import LogEvent, Severity
from . import sla as sla_service
from .similarity import find_similar

# What the log alone supports. The stored value "confirmed" means "the log states it", so it is not
# called confirmed here: that word is kept for causes a person has verified.
LOG_SUPPORT = {"confirmed": "stated_by_log", "probable": "probable", "possible": "possible",
               "insufficient_evidence": "insufficient_evidence"}
RESOLVING_OUTCOMES = ("worked", "partly_worked", "not_verified")


def as_events(rows: Sequence[LogEventRow]) -> list[LogEvent]:
    return [LogEvent(line_start=r.line_start, line_end=r.line_end, severity=Severity(r.severity), message=r.message, code=r.code,
                     timestamp=r.timestamp, thread=r.thread, external_codes=list(r.external_codes or []),
                     evidence_id=r.evidence_id, kind=r.kind or "log") for r in rows]


def latest_analysis(db: Session, incident_id: uuid.UUID) -> Analysis | None:
    """The newest completed investigation in the current format."""
    rows = db.scalars(select(Analysis).where(Analysis.incident_id == incident_id, Analysis.status == "succeeded")
                      .order_by(Analysis.attempt.desc(), Analysis.created_at.desc()))
    return next((a for a in rows if (a.result or {}).get("root_cause")), None)


def resolutions(db: Session, incident_id: uuid.UUID) -> list[IncidentResolution]:
    return list(db.scalars(select(IncidentResolution).where(IncidentResolution.incident_id == incident_id)
                           .order_by(IncidentResolution.created_at.desc(), IncidentResolution.id)))


def _validations(db: Session, incident_id: uuid.UUID) -> list[RcaValidationResult]:
    return list(db.scalars(select(RcaValidationResult).where(RcaValidationResult.incident_id == incident_id)
                           .order_by(RcaValidationResult.created_at.desc(), RcaValidationResult.id)))


def _check_key(applies_to: int, check: str) -> str:
    return "ai." + hashlib.sha256(f"{applies_to}|{check}".encode()).hexdigest()[:16]


def checks_for(result: dict[str, Any] | None, signatures: Sequence[Signature]) -> list[dict[str, Any]]:
    """Every check of the current investigation: CrossSight's rules first, then Claude's."""
    out: list[dict[str, Any]] = []
    for s in signatures:
        out += [{"key": c.key, "kind": c.kind, "applies_to": -1, "check": c.check, "how": c.how,
                 "expected_if_confirmed": c.expected_if_confirmed, "source": "rule"} for c in s.checks]
    alternatives = (result or {}).get("alternatives") or []
    for c in (result or {}).get("verification_checks") or []:
        n = c.get("applies_to", -1)
        out.append({"key": _check_key(n, c["check"]), "kind": "test", "applies_to": n, "check": c["check"], "how": c["how"],
                    "expected_if_confirmed": c["expected_if_confirmed"], "source": "analysis",
                    "alternative": alternatives[n]["title"] if 0 <= n < len(alternatives) else None})
    return list({c["key"]: c for c in out}.values())


def relevant_signatures(signatures: Sequence[Signature], result: dict[str, Any] | None, primary_id: str | None) -> list[Signature]:
    """Rules about the failure under investigation, not another problem in the same log."""
    about = {primary_id}
    if result:
        about = {*(result.get("primary_error") or {}).get("evidence_ids", []), *result["root_cause"].get("evidence_ids", [])} or about
    return [s for s in signatures if about & set(s.evidence_ids)]


def _cause_state(base: str, checks: list[dict[str, Any]], resolution: IncidentResolution | None, verdict: Any) -> tuple[str, str]:
    """(state, why). Recorded resolution first, then the engineer's verdict, then check results."""
    if resolution is not None and resolution.cause_verified and resolution.cause_match != "no_suggestion":
        who = resolution.user_email or "an engineer"
        return {"correct": ("confirmed", f"Verified by {who} when the incident was resolved."),
                "partly_correct": ("partly_right", f"{who} verified a different or wider cause, recorded in the resolution."),
                "incorrect": ("refuted", f"{who} verified another cause, recorded in the resolution.")}[resolution.cause_match]
    if verdict is not None and verdict.verdict in ("wrong", "partly_right"):
        who = verdict.user_email or "an engineer"
        return ("refuted" if verdict.verdict == "wrong" else "partly_right"), f"Marked {verdict.verdict.replace('_', ' ')} by {who}: {verdict.reason}"
    tests = [c for c in checks if c["applies_to"] == -1 and c["kind"] == "test"]
    counted = [c for c in tests if c["result"] and c["result"]["counts"]]
    refuted = [c for c in counted if c["result"]["outcome"] == "refuted"]
    confirmed = [c for c in counted if c["result"]["outcome"] == "confirmed"]
    if refuted:
        return "refuted", f"A validation check did not support it: {refuted[0]['check']}."
    if tests and len(confirmed) == len(tests):
        return "confirmed", f"All {len(tests)} validation check{'s' if len(tests) > 1 else ''} of the cause supported it."
    why = {"stated_by_log": "The log states this directly. Nobody has checked it yet.",
           "probable": "The log points to this, but at least one step is an assumption. Not verified.",
           "possible": "This fits the log, and so do other causes. Not verified.",
           "insufficient_evidence": "The log does not show the cause."}[base]
    if confirmed:
        why = f"{len(confirmed)} of {len(tests)} checks of the cause support it so far."
    return base, why


def _evidence_quality(incident: Incident, primary: LogEvent | None, unverified: list[str]) -> tuple[str, str]:
    if primary is None:
        return "weak", "The log has no error or warning record."
    if (incident.facts or {}).get("source_type"):
        src = "a screenshot" if incident.facts["source_type"] == "screenshot_transcription" else "a hand-written transcription"
        extra = f" {len(unverified)} field{'s are' if len(unverified) != 1 else ' is'} marked unreadable or unknown." if unverified else ""
        return "moderate", f"The values were copied from {src}, not read from the original log.{extra}"
    if primary.code or primary.external_codes:
        return "strong", "The error and its code are quoted from the original log."
    return "moderate", "The error is quoted from the original log, but carries no error code."


def _business(db: Session, incident: Incident) -> dict[str, Any]:
    ev = sla_service.evaluate_incident(db, incident.tenant_id, incident.id) or {}
    sla = ev.get("sla")
    if not sla:
        return {"assessed": False, "reason": "No SLA is configured for this pipeline, so CrossSight does not know who depends on it or when it is due. "
                "Technical severity says nothing about that."}
    return {"assessed": True, "pipeline": ev.get("pipeline"), "criticality": sla.get("criticality"), "sla_status": ev.get("status"),
            "deadline": ev.get("deadline"), "minutes_late": ev.get("minutes_late"), "business_service": sla.get("business_service"),
            "business_owner": sla.get("business_owner")}


def _resolution_out(r: IncidentResolution) -> dict[str, Any]:
    return {k: getattr(r, k) for k in (
        "id", "analysis_id", "user_email", "suggested_root_cause", "suggested_evidence_status", "recommended_solution",
        "confirmed_root_cause", "cause_verified", "cause_match", "applied_solution", "solution_match", "outcome",
        "outcome_evidence", "minutes_to_resolve", "minutes_source", "created_at")}


def build(db: Session, incident: Incident) -> dict[str, Any]:
    events = as_events(incident.events)
    by_id = {e.evidence_id: e for e in events}
    analysis = latest_analysis(db, incident.id)
    result = analysis.result if analysis else None
    signatures = relevant_signatures(match_signatures(events), result, incident.primary_evidence_id)
    history = resolutions(db, incident.id)
    resolution = history[0] if history else None
    verdict = analysis.feedback[-1] if analysis and analysis.feedback else None
    lead = signatures[0] if signatures else None

    # --- evidence
    observations = [{**o, "source": "rule"} for s in signatures for o in s.observations]
    if result:
        found = result.get("observations") or [
            {"statement": r["statement"], "evidence_ids": r["evidence_ids"]}  # investigations from before observations existed
            for r in result["root_cause"].get("reasoning", []) if r.get("basis") == "log"]
        observations += [{**o, "source": "analysis"} for o in found]
    primary_ids = ((result or {}).get("primary_error") or {}).get("evidence_ids") or ([incident.primary_evidence_id] if incident.primary_evidence_id else [])
    unverified = [f for f in (incident.facts or {}).get("unverified_fields", "").split(", ") if f]
    quality, quality_reason = _evidence_quality(incident, by_id.get(primary_ids[0]) if primary_ids else None, unverified)

    # --- validation
    rows = _validations(db, incident.id)
    newest: dict[str, RcaValidationResult] = {}
    for r in rows:
        newest.setdefault(r.check_key, r)
    checks = checks_for(result, signatures)
    current = analysis.id if analysis else None
    for c in checks:
        r = newest.get(c["key"])
        c["result"] = {"outcome": r.outcome, "finding": r.finding, "user_email": r.user_email, "created_at": r.created_at,
                       # A result only judges the hypothesis it was recorded against.
                       "counts": r.analysis_id == current} if r else None
    listed = {c["key"] for c in checks}
    earlier = [{"check": r.check_text, "outcome": r.outcome, "finding": r.finding, "user_email": r.user_email, "created_at": r.created_at}
               for k, r in newest.items() if k not in listed]
    missing = list(dict.fromkeys([m for s in signatures for m in s.missing] + list((result or {}).get("missing_information") or [])))

    # --- inference
    inference: dict[str, Any] | None = None
    if result:
        rc = result["root_cause"]
        state, why = _cause_state(LOG_SUPPORT[rc["evidence_status"]], checks, resolution if resolution and resolution.analysis_id == current else None, verdict)
        inference = {
            "source": "analysis", "statement": rc["statement"], "evidence_ids": rc["evidence_ids"], "state": state, "state_reason": why,
            "log_support": LOG_SUPPORT[rc["evidence_status"]],
            "assumptions": [r["statement"] for r in rc.get("reasoning", []) if r.get("basis") == "general_knowledge"],
            "alternatives": [{"title": a["title"], "explanation": a["explanation"], "evidence_strength": a["evidence_strength"]}
                             for a in result.get("alternatives") or []],
        }
    elif lead:
        base = LOG_SUPPORT[lead.max_status]
        state, why = _cause_state(base, checks, resolution if resolution and resolution.analysis_id is None else None, None)
        inference = {"source": "rule", "statement": lead.hypothesis, "evidence_ids": lead.evidence_ids, "state": state, "state_reason": why,
                     "log_support": base, "assumptions": [], "alternatives": [{"title": a, "explanation": "", "evidence_strength": None} for a in lead.alternatives]}

    # --- fix
    steps = [dict(s) for s in (result or {}).get("remediation") or []]
    if not steps and lead:
        steps = [{"step": r, "risk": None, "requires_approval": True, "after_validation": True} for r in lead.recommendations]
    fix_state = "recommended"
    if resolution is not None and resolution.solution_match in ("as_recommended", "modified") and resolution.analysis_id == current:
        fix_state = {"worked": "verified", "partly_worked": "partly_worked", "did_not_work": "did_not_work", "not_verified": "applied_not_verified"}[resolution.outcome]
    elif resolution is not None and resolution.solution_match == "different" and resolution.analysis_id == current:
        fix_state = "not_used"
    elif verdict is not None and verdict.verdict == "worked":
        fix_state = "verified"

    repair = (result or {}).get("mapping_repair") or (
        {"type": lead.repair, "rationale": lead.repair_rationale, "evidence_ids": lead.evidence_ids} if lead else None)

    tests = [c for c in checks if c["kind"] == "test" and c["applies_to"] == -1]
    done = [c for c in checks if c["result"]]
    return {
        "incident_id": incident.id, "analysis_id": current, "attempt": analysis.attempt if analysis else None,
        "generated_by": "analysis" if result else "rules" if lead else "none",
        "evidence": {
            "quality": quality, "quality_reason": quality_reason,
            "source_type": (incident.facts or {}).get("source_type", "log"),
            "records": [{"evidence_id": i, "message": by_id[i].message, "line_start": by_id[i].line_start, "line_end": by_id[i].line_end,
                         "code": by_id[i].code, "kind": by_id[i].kind} for i in primary_ids if i in by_id],
            "observations": observations, "extracted": extracted_entities(events), "unverified_fields": unverified,
            "notes": [{"evidence_id": e.evidence_id, "message": e.message, "line_start": e.line_start} for e in events if e.kind == "note"],
            "not_established": [g for s in signatures for g in s.not_established],
        },
        "inference": inference,
        "validation": {
            "checks": checks, "earlier_results": earlier, "missing_information": missing,
            "done": len(done), "total": len(checks),
            "required": bool(inference) and inference["state"] not in ("confirmed",) and not (resolution and resolution.cause_verified),
            "cause_checks_total": len(tests),
        },
        "fix": {"state": fix_state, "steps": steps, "prevention": list((result or {}).get("prevention") or []),
                "checklist": [x for s in signatures for x in s.checklist],
                "on_hold": any(s.hold_fix_until_validated for s in signatures)
                           and not any(c["result"] and c["result"]["outcome"] == "confirmed" for c in checks if c["key"] == "expression.effective_value")},
        "mapping_repair": repair,
        "impact": {
            "technical": {"severity": incident.severity, "reason": (result or {}).get("severity_rationale")},
            "business": _business(db, incident),
        },
        "related": [{"incident_id": s.id, "title": s.title, "exact_match": s.exact_match, "outcome": s.outcome,
                     "confirmed_root_cause": s.confirmed_root_cause, "cause_verified": s.cause_verified, "applied_solution": s.applied_solution,
                     "note": "Same failure." if s.exact_match else "Same kind of error on another object. Its cause may be different."}
                    for s in find_similar(db, incident) if s.exact_match or s.primary_error_code == incident.primary_error_code],
        "resolution": _resolution_out(resolution) if resolution else None,
        "earlier_resolutions": [_resolution_out(r) for r in history[1:]],
    }


def record_validation(db: Session, incident: Incident, *, check_key: str, outcome: str, finding: str,
                      user_id: uuid.UUID | None, user_email: str | None) -> RcaValidationResult | None:
    """Save the result of one check of the current investigation; None when there is no such check."""
    analysis = latest_analysis(db, incident.id)
    result = analysis.result if analysis else None
    signatures = relevant_signatures(match_signatures(as_events(incident.events)), result, incident.primary_evidence_id)
    check = next((c for c in checks_for(result, signatures) if c["key"] == check_key), None)
    if check is None:
        return None
    row = RcaValidationResult(tenant_id=incident.tenant_id, incident_id=incident.id, analysis_id=analysis.id if analysis else None,
                              user_id=user_id, user_email=user_email, check_key=check_key, check_text=check["check"], outcome=outcome,
                              finding=finding.strip())
    db.add(row)
    db.flush()
    return row


def record_resolution(db: Session, incident: Incident, *, confirmed_root_cause: str, cause_verified: bool, cause_match: str | None,
                      applied_solution: str, solution_match: str | None, outcome: str, outcome_evidence: str,
                      minutes_to_resolve: int | None, user_id: uuid.UUID | None, user_email: str | None) -> IncidentResolution:
    """Record the real cause and fix next to what had been suggested. A fix that did not work is
    kept as knowledge but leaves the incident open."""
    analysis = latest_analysis(db, incident.id)
    suggested = (analysis.result or {}).get("root_cause") if analysis else None
    steps = [s["step"] for s in ((analysis.result or {}).get("remediation") or [])] if analysis else []
    evidence_status = suggested["evidence_status"] if suggested else None
    statement = suggested["statement"] if suggested else None
    if suggested is None:
        lead = next(iter(relevant_signatures(match_signatures(as_events(incident.events)), None, incident.primary_evidence_id)), None)
        if lead:
            statement, evidence_status, steps = lead.hypothesis, lead.max_status, list(lead.recommendations)
    now = datetime.now(timezone.utc)
    minutes, source = minutes_to_resolve, "engineer"
    if minutes is None and outcome in RESOLVING_OUTCOMES:
        # Correcting the record of a resolved incident must not stretch the time it took.
        minutes, source = max(0, round(((incident.resolved_at or now) - incident.created_at).total_seconds() / 60)), "logged_to_now"
    row = IncidentResolution(
        tenant_id=incident.tenant_id, incident_id=incident.id, analysis_id=analysis.id if analysis else None,
        user_id=user_id, user_email=user_email, suggested_root_cause=statement, suggested_evidence_status=evidence_status,
        recommended_solution=steps, confirmed_root_cause=confirmed_root_cause.strip(), cause_verified=cause_verified,
        cause_match=cause_match if statement and cause_match else "no_suggestion",
        applied_solution=applied_solution.strip(), solution_match=solution_match if steps and solution_match else "no_suggestion",
        outcome=outcome, outcome_evidence=outcome_evidence.strip(), minutes_to_resolve=minutes, minutes_source=source if minutes is not None else None,
    )
    db.add(row)
    if outcome in RESOLVING_OUTCOMES:
        # The older readers (reports, patterns, assistant) use the notes, so they say how sure we are.
        incident.resolution_notes = (
            f"Cause ({'verified' if cause_verified else 'not verified'}): {row.confirmed_root_cause}\n"
            f"Fix ({ {'worked': 'worked', 'partly_worked': 'partly worked', 'not_verified': 'not verified yet'}[outcome] }): {row.applied_solution}")
        incident.resolved_at = incident.resolved_at or now
        incident.status = "resolved"
    elif incident.resolved_at is not None:
        # It was marked resolved and the fix turned out not to hold.
        incident.resolved_at, incident.resolution_notes = None, None
        incident.status = "analyzed" if analysis else "new"
    db.flush()
    return row


def findings_for_prompt(db: Session, incident_id: uuid.UUID) -> list[str]:
    """What engineers have checked and applied on this incident, for the next investigation."""
    out, seen = [], set()
    for r in _validations(db, incident_id):
        if r.check_key in seen:
            continue
        seen.add(r.check_key)
        said = {"confirmed": "as expected", "refuted": "not as expected, so the cause tested is not supported", "inconclusive": "inconclusive"}[r.outcome]
        out.append(f"check \"{r.check_text}\": {said}." + (f" Engineer's finding: {r.finding}" if r.finding else ""))
    for s in resolutions(db, incident_id):
        out.append(f"solution applied: {s.applied_solution}. Result: {s.outcome.replace('_', ' ')}."
                   + (f" {s.outcome_evidence}" if s.outcome_evidence else "")
                   + f" Cause according to the engineer ({'verified' if s.cause_verified else 'not verified'}): {s.confirmed_root_cause}")
    return out


_LATEST = """
    SELECT DISTINCT ON (r.incident_id) r.*, i.title, i.platform, i.primary_error_code, i.fingerprint, i.workflow, i.session,
           COALESCE(i.category, i.preliminary_category) AS category
    FROM incident_resolutions r JOIN incidents i ON i.id = r.incident_id
    WHERE r.tenant_id = :t ORDER BY r.incident_id, r.created_at DESC, r.id
"""


def knowledge_base(db: Session, tenant_id: uuid.UUID, q: str | None = None, outcome: str | None = None, limit: int = 100) -> dict[str, Any]:
    """Recorded resolutions of this tenant, and how CrossSight's suggestions held up against them."""
    where, p = ["TRUE"], {"t": tenant_id, "limit": limit}
    if q:
        where.append("(l.title ILIKE :q OR l.primary_error_code ILIKE :q OR l.confirmed_root_cause ILIKE :q OR l.applied_solution ILIKE :q OR l.category ILIKE :q)")
        p["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if outcome:
        where.append("l.outcome = :o")
        p["o"] = outcome
    rows = db.execute(text(f"""
        WITH l AS ({_LATEST})
        SELECT l.*, (SELECT count(*) FROM incidents j WHERE j.tenant_id = :t AND j.fingerprint = l.fingerprint
                     AND j.id <> l.incident_id AND j.created_at > l.created_at) AS seen_since
        FROM l WHERE {' AND '.join(where)} ORDER BY l.created_at DESC LIMIT :limit"""), p).mappings()
    keys = ("incident_id", "title", "platform", "category", "primary_error_code", "suggested_root_cause", "suggested_evidence_status",
            "recommended_solution", "confirmed_root_cause", "cause_verified", "cause_match", "applied_solution", "solution_match", "outcome",
            "outcome_evidence", "minutes_to_resolve", "minutes_source", "user_email", "created_at", "seen_since")
    entries = [{k: r[k] for k in keys} for r in rows]
    stats = db.execute(text(f"""
        WITH l AS ({_LATEST})
        SELECT count(*) AS recorded,
               count(*) FILTER (WHERE cause_verified) AS causes_verified,
               count(*) FILTER (WHERE cause_verified AND cause_match <> 'no_suggestion') AS causes_judged,
               count(*) FILTER (WHERE cause_verified AND cause_match = 'correct') AS causes_correct,
               count(*) FILTER (WHERE cause_verified AND cause_match = 'partly_correct') AS causes_partly,
               count(*) FILTER (WHERE solution_match IN ('as_recommended', 'modified') AND outcome <> 'not_verified') AS fixes_judged,
               count(*) FILTER (WHERE solution_match IN ('as_recommended', 'modified') AND outcome = 'worked') AS fixes_worked,
               count(*) FILTER (WHERE outcome = 'not_verified') AS not_verified,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY minutes_to_resolve) FILTER (WHERE outcome IN ('worked', 'partly_worked')) AS median_minutes
        FROM l"""), {"t": tenant_id}).mappings().one()
    by_status = [dict(r) for r in db.execute(text(f"""
        WITH l AS ({_LATEST})
        SELECT suggested_evidence_status AS status, count(*) AS judged, count(*) FILTER (WHERE cause_match = 'correct') AS correct
        FROM l WHERE cause_verified AND cause_match <> 'no_suggestion' AND suggested_evidence_status IS NOT NULL
        GROUP BY 1 ORDER BY 2 DESC"""), {"t": tenant_id}).mappings()]
    return {"entries": entries, "stats": dict(stats), "accuracy_by_status": [{**r, "status": LOG_SUPPORT[r["status"]]} for r in by_status]}
