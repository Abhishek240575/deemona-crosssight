"""Repairs of stored mappings: decide, ask Claude when a mapping change is called for, check, store.

The original is never changed and nothing is sent to PowerCenter. The result is a proposal: a new
mapping version that a person still has to review, test and approve."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..analysis import mapping_repair as ai
from ..analysis.analyzer import AnalysisError
from ..analysis.signatures import _PARAM, _TRANSFORMATION, failed_expression, match_signatures, value_in_log
from ..mapping.adapters.powercenter import PowerCenterAdapter
from ..mapping.adapters.powercenter_edit import Change
from ..mapping.lossless import Document
from ..mapping.repair.decide import Decision, IncidentContext, decide
from ..mapping.repair.verify import all_findings, verify
from ..models import (AIUsageEvent, BackgroundJob, Incident, MappingAnalysis, MappingAsset, MappingFile, MappingRepairChange, MappingRepairJob,
                      MappingVersion, utcnow)
from ..security.crypto import EncryptionUnavailable
from ..security.redact import redact
from . import mapping_index, mapping_store, rca

log = logging.getLogger(__name__)

KIND_REPAIR = "mapping_repair"
PURPOSE = "mapping_repair"
INTERRUPTED = "The repair was interrupted because CrossSight restarted. Start it again."


def incident_context(db: Session, incident: Incident) -> tuple[IncidentContext, uuid.UUID | None]:
    """What is known about the incident that matters for its mapping. Rules come before Claude's analysis."""
    events = rca.as_events(incident.events)
    analysis = rca.latest_analysis(db, incident.id)
    result = analysis.result if analysis else None
    signatures = rca.relevant_signatures(match_signatures(events), result, incident.primary_evidence_id)
    lead = signatures[0] if signatures else None
    repair = (result or {}).get("mapping_repair") or {}
    ids = set(lead.evidence_ids if lead else []) | {incident.primary_evidence_id}
    if result:
        ids |= {*result["root_cause"].get("evidence_ids", []), *(result.get("primary_error") or {}).get("evidence_ids", [])}
    records = [e for e in events if e.evidence_id in ids and e.kind != "note"]
    text = "\n".join(e.message for e in records)
    expression = failed_expression(records) or ""
    named = _TRANSFORMATION.search(text)
    params = [p for p in dict.fromkeys(_PARAM.findall(expression or text)) if not p.startswith("$PM")]
    return IncidentContext(
        repair_type=lead.repair if lead else repair.get("type", ""), rationale=lead.repair_rationale if lead else repair.get("rationale", ""),
        source="rule" if lead else "analysis" if repair else "", transformation=named.group(1) if named else "", expression=expression,
        needs_value=bool(lead and lead.hold_fix_until_validated), parameters=[p for p in params if value_in_log(p, events) is None],
        checklist=lead.checklist if lead else [], evidence=[{"id": e.evidence_id, "message": e.message[:2000]} for e in records],
    ), analysis.id if analysis else None


def input_key(version_id: uuid.UUID, incident_id: uuid.UUID | None, analysis_id: uuid.UUID | None, transformation: str, problem: str,
              facts: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps([str(version_id), str(incident_id), str(analysis_id), transformation, problem.strip(), sorted(facts.items()),
                                      ai.PROMPT_VERSION, mapping_index.READER_VERSION]).encode()).hexdigest()


def same_request(db: Session, tenant_id: uuid.UUID, key: str) -> MappingRepairJob | None:
    """An unfinished or successful repair for exactly the same question."""
    return db.scalar(select(MappingRepairJob).where(MappingRepairJob.tenant_id == tenant_id, MappingRepairJob.input_key == key,
                                                    MappingRepairJob.status.in_(("queued", "running", "proposed")))
                     .order_by(MappingRepairJob.created_at.desc()).limit(1))


def preview(db: Session, v: MappingVersion, a: MappingAsset, analysis: MappingAnalysis, incident: Incident | None, transformation: str, problem: str,
            facts: dict[str, str]) -> tuple[Decision, uuid.UUID | None]:
    """The decision from what is stored, without opening the file or calling Claude."""
    m = mapping_index.load(db, v, a, analysis)
    context, analysis_id = incident_context(db, incident) if incident else (None, None)
    return decide(m, all_findings(m), incident=context, transformation=transformation, problem=problem, facts=facts), analysis_id


def create(db: Session, v: MappingVersion, decision: Decision, *, incident_id: uuid.UUID | None, analysis_id: uuid.UUID | None, transformation: str,
           problem: str, facts: dict[str, str], key: str, user_id: uuid.UUID | None, user_email: str | None) -> tuple[MappingRepairJob, BackgroundJob | None]:
    """Record the request in the caller's transaction, and queue it when a mapping change is called for."""
    ready = decision.status == "ready"
    r = MappingRepairJob(
        tenant_id=v.tenant_id, version_id=v.id, incident_id=incident_id, analysis_id=analysis_id, input_key=key, transformation=transformation,
        problem=redact(problem), facts={k: redact(x) for k, x in facts.items()}, status="queued" if ready else decision.status,
        repair_type=decision.repair_type, reason=decision.reason, decision=decision.to_dict(), created_by_user_id=user_id, created_by_email=user_email,
        completed_at=None if ready else utcnow())
    db.add(r)
    db.flush()
    job = None
    if ready:
        job = BackgroundJob(tenant_id=v.tenant_id, kind=KIND_REPAIR, created_by_user_id=user_id, payload={"repair_id": str(r.id)})
        db.add(job)
        db.flush()
    return r, job


def _finish(r: MappingRepairJob, status: str, reason: str) -> None:
    r.status, r.reason, r.completed_at = status, reason, utcnow()


def fail(db: Session, repair_id: str, reason: str) -> None:
    """Close a repair whose job could not finish. The caller commits."""
    r = db.get(MappingRepairJob, uuid.UUID(repair_id))
    if r is not None and r.status in ("queued", "running"):
        _finish(r, "failed", reason)


def run(db: Session, repair_id: uuid.UUID) -> MappingRepairJob | None:
    r = db.get(MappingRepairJob, repair_id)
    if r is None or r.status not in ("queued", "running"):
        return r
    r.status = "running"
    db.commit()
    v = db.get(MappingVersion, r.version_id)
    a, file = db.get(MappingAsset, v.asset_id), db.get(MappingFile, v.file_id)
    try:
        adapter = PowerCenterAdapter(Document(mapping_store.read_original(file)))
    except (EncryptionUnavailable, mapping_store.Damaged):
        _finish(r, "failed", "The stored export can't be opened. Downloading it shows the reason.")
        db.commit()
        return r
    identity = (a.repository, a.folder, a.name)
    m = adapter.mapping(*identity)
    incident = db.get(Incident, r.incident_id) if r.incident_id else None
    context = incident_context(db, incident)[0] if incident else None
    before = all_findings(m)
    decision = decide(m, before, incident=context, transformation=r.transformation, problem=r.problem, facts=r.facts)
    if decision.status != "ready":
        r.repair_type, r.decision = decision.repair_type, decision.to_dict()
        _finish(r, decision.status, decision.reason)
        db.commit()
        return r

    usage, kept = ai.Usage(), {}

    def check(p: ai.RepairProposal) -> list[str]:
        changes = [Change(c.transformation, c.field, c.name, c.before, c.after) for c in p.changes]
        kept["changes"], kept["result"] = changes, verify(adapter, identity, m, before, decision, changes, r.facts)
        return kept["result"].problems

    error: AnalysisError | None = None
    outcome = None
    # The transaction must not stay open while Claude works.
    db.commit()
    try:
        outcome = ai.propose(ai.build_message(m, decision, context, r.problem, r.facts), check, usage)
    except AnalysisError as exc:
        error = exc
    finally:
        # Counted first and by itself, so the tokens are never lost to a later failure.
        if usage.model:
            r.model, r.prompt_version, r.input_tokens, r.output_tokens = usage.model, ai.PROMPT_VERSION, usage.input_tokens, usage.output_tokens
            db.add(AIUsageEvent(tenant_id=r.tenant_id, incident_id=r.incident_id, user_id=r.created_by_user_id, purpose=PURPOSE, model=usage.model,
                                status="succeeded" if outcome else "failed", input_tokens=usage.input_tokens, output_tokens=usage.output_tokens))
            db.commit()
    if error is not None:
        _finish(r, "failed", str(error))
        db.commit()
        return r

    p = outcome.proposal
    r.decision = decision.to_dict()
    r.result = {k: getattr(p, k) for k in ("summary", "behaviour_change", "questions", "cannot_repair")} | {"problems": outcome.problems}
    db.execute(delete(MappingRepairChange).where(MappingRepairChange.repair_id == r.id))
    if not p.changes:
        _finish(r, "needs_information" if p.questions else "refused",
                "A correct change needs an answer first." if p.questions else p.cannot_repair or "Claude proposed no change and gave no reason.")
        db.commit()
        return r
    result = kept["result"]
    r.checks = result.checks
    known = {f["id"] for f in decision.faults}
    records = {e["id"] for e in context.evidence} if context else set()
    for c, x in zip(p.changes, kept["changes"], strict=True):
        cited = [i for i in dict.fromkeys(c.evidence_ids) if i in records]
        # A change is only called "from the log" when it cites a record that exists.
        basis = "general_knowledge" if c.basis == "log" and not cited or c.basis == "engineer" and not (r.problem or r.facts) else c.basis
        db.add(MappingRepairChange(tenant_id=r.tenant_id, repair_id=r.id, transformation=x.transformation, field=x.field, name=x.name, before=redact(x.before),
                                   after=redact(x.after), reason=c.reason, basis=basis, line=x.line,
                                   fault_ids=[i for i in dict.fromkeys(c.fault_ids) if i in known], evidence_ids=cited))
    if result.data is None:
        _finish(r, "refused", "The proposal did not pass CrossSight's checks, so no file was made.")
        db.commit()
        return r
    try:
        proposed = mapping_store.store_proposed(db, v, result.data, filename=file.filename, repair_id=r.id, user_id=r.created_by_user_id,
                                                user_email=r.created_by_email)
    except mapping_store.NotStored as exc:
        _finish(r, "failed", str(exc))
        db.commit()
        return r
    r.proposed_version_id = proposed.id
    _finish(r, "proposed", decision.reason)
    db.commit()
    mapping_index.read_now(db, proposed)
    return r


def changes(db: Session, repair_id: uuid.UUID) -> list[MappingRepairChange]:
    return list(db.scalars(select(MappingRepairChange).where(MappingRepairChange.repair_id == repair_id).order_by(MappingRepairChange.id)))


def facts_from(items: dict[str, Any]) -> dict[str, str]:
    return {k.strip(): str(x).strip() for k, x in items.items() if k.strip() and str(x).strip()}
