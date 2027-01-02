"""Mapping repairs: what a repair would be (no Claude call), start one, read the result.

Nothing here deploys. The result is a file for review; the original stays as it was."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Incident, MappingAnalysis, MappingAsset, MappingFile, MappingRepairJob, MappingVersion
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..security.crypto import EncryptionUnavailable
from ..services import jobs, mapping_index, mapping_store, repair_package, repairs, validation

router = APIRouter(prefix="/api/v1/repairs", tags=["repairs"])
_SECRET = re.compile(r"passw|pwd|secret|credential|private.?key|access.?key|api.?key|token", re.IGNORECASE)


class RepairIn(BaseModel):
    version_id: uuid.UUID
    incident_id: uuid.UUID | None = None
    transformation: str = Field("", max_length=300)
    problem: str = Field("", max_length=2000)
    facts: dict[str, str] = Field(default_factory=dict)  # parameter name, or "input value", and the value it had
    again: bool = False  # ask Claude again although the same question already has an answer

    @field_validator("facts")
    @classmethod
    def _facts(cls, v: dict[str, str]) -> dict[str, str]:
        v = repairs.facts_from(v)
        if len(v) > 20 or any(len(k) > 100 or len(x) > 500 for k, x in v.items()):
            raise ValueError("Give at most 20 values of up to 500 characters.")
        if bad := [k for k in v if _SECRET.search(k)]:
            raise ValueError(f"{', '.join(bad)} looks like a password or key. Never enter those here.")
        return v


class DecisionOut(BaseModel):
    repair_type: str
    status: str  # ready | needs_information | refused
    reason: str
    scope: list[str]
    faults: list[dict[str, Any]]
    left_out: list[dict[str, Any]]
    needs: list[dict[str, str]]
    checklist: list[str]
    parts: list[dict[str, Any]]  # ports, links and transformations put back without Claude
    use_claude: bool


class ChangeOut(BaseModel):
    transformation: str
    field: str
    name: str
    before: str
    after: str
    reason: str
    basis: str
    fault_ids: list[str]
    evidence_ids: list[str]
    line: int


class VersionRef(BaseModel):
    id: uuid.UUID
    version_no: int
    sha256: str
    size_bytes: int


class RepairSummary(BaseModel):
    id: uuid.UUID
    status: str
    repair_type: str
    reason: str
    mapping_id: uuid.UUID
    mapping: str
    folder: str
    version_no: int
    incident_id: uuid.UUID | None
    created_by_email: str | None
    created_at: datetime
    completed_at: datetime | None


class RepairOut(RepairSummary):
    incident_title: str | None
    transformation: str
    problem: str
    facts: dict[str, str]
    decision: dict[str, Any]
    result: dict[str, Any]
    checks: list[dict[str, str]]
    original: VersionRef
    proposed: VersionRef | None
    changes: list[ChangeOut]
    model: str | None
    prompt_version: str | None
    input_tokens: int | None
    output_tokens: int | None


class RepairList(BaseModel):
    items: list[RepairSummary]
    total: int


def _inputs(body: RepairIn, ctx: AuthContext, db: Session) -> tuple[MappingVersion, MappingAsset, MappingAnalysis, Incident | None]:
    row = db.execute(select(MappingVersion, MappingAsset).join(MappingAsset, MappingAsset.id == MappingVersion.asset_id)
                     .where(MappingVersion.id == body.version_id, MappingVersion.tenant_id == ctx.tenant_id)).first()
    if row is None:
        raise HTTPException(404, "Mapping version not found.")
    incident = None
    if body.incident_id:
        incident = db.scalar(select(Incident).where(Incident.id == body.incident_id, Incident.tenant_id == ctx.tenant_id))
        if incident is None:
            raise HTTPException(404, "Incident not found.")
        other = db.scalar(select(MappingVersion.asset_id).where(MappingVersion.id == incident.mapping_version_id)) if incident.mapping_version_id else None
        if other != row[1].id:
            raise HTTPException(422, "This mapping is not the one added to the incident. Add its export to the incident first.")
    analysis = mapping_index.read_now(db, row[0])
    if analysis is None:
        raise HTTPException(409, "This version is still being read. Try again in a minute.")
    if analysis.status != "ready":
        raise HTTPException(422, f"This version could not be read, so it can't be repaired. {analysis.error or ''}".strip())
    return row[0], row[1], analysis, incident


def _summary(r: MappingRepairJob, v: MappingVersion, a: MappingAsset) -> dict[str, Any]:
    return {**{k: getattr(r, k) for k in ("id", "status", "repair_type", "reason", "incident_id", "created_by_email", "created_at", "completed_at")},
            "mapping_id": a.id, "mapping": a.name, "folder": a.folder, "version_no": v.version_no}


def _out(db: Session, r: MappingRepairJob) -> RepairOut:
    def ref(version_id: uuid.UUID) -> tuple[MappingVersion, VersionRef]:
        v = db.get(MappingVersion, version_id)
        f = db.get(MappingFile, v.file_id)
        return v, VersionRef(id=v.id, version_no=v.version_no, sha256=f.sha256, size_bytes=f.size_bytes)

    v, original = ref(r.version_id)
    incident = db.get(Incident, r.incident_id) if r.incident_id else None
    return RepairOut(
        **_summary(r, v, db.get(MappingAsset, v.asset_id)), incident_title=incident.title if incident else None,
        **{k: getattr(r, k) for k in ("transformation", "problem", "facts", "decision", "result", "checks", "model", "prompt_version", "input_tokens",
                                      "output_tokens")},
        original=original, proposed=ref(r.proposed_version_id)[1] if r.proposed_version_id else None,
        changes=[ChangeOut(**{k: getattr(c, k) for k in ChangeOut.model_fields}) for c in repairs.changes(db, r.id)])


@router.post("/recommendation", response_model=DecisionOut)
def recommend(body: RepairIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """Which kind of repair fits, where, and what has to be known first. Stores nothing and costs nothing."""
    v, a, analysis, incident = _inputs(body, ctx, db)
    return repairs.preview(db, v, a, analysis, incident, body.transformation, body.problem, body.facts)[0].to_dict()


@router.post("", response_model=RepairOut, status_code=202)
def start(body: RepairIn, background: BackgroundTasks, response: Response, ctx: AuthContext = Depends(require(Perm.MAPPINGS_REPAIR)),
          db: Session = Depends(get_db)):
    """Start a repair. Answers 200 with the earlier repair when the same question was asked before."""
    v, a, analysis, incident = _inputs(body, ctx, db)
    decision, analysis_id, others = repairs.preview(db, v, a, analysis, incident, body.transformation, body.problem, body.facts)
    key = repairs.input_key(v.id, body.incident_id, analysis_id, body.transformation, body.problem, body.facts, others)
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{ctx.tenant_id}{key}", 0))))  # two clicks start one repair
    found = repairs.same_request(db, ctx.tenant_id, key)
    if found is not None and (not body.again or found.status != "proposed" or not decision.use_claude):
        response.status_code = 200
        return _out(db, found)
    if decision.status == "ready" and decision.use_claude:
        if not get_settings().analysis_enabled:
            raise HTTPException(409, "Claude analysis is turned off (CROSSSIGHT_ANALYSIS_ENABLED).")
        budget = jobs.manual_budget(db, ctx.tenant_id)
        if budget["exhausted"]:
            raise HTTPException(429, jobs.budget_message(budget))
    r, job = repairs.create(db, v, decision, incident_id=body.incident_id, analysis_id=analysis_id, transformation=body.transformation, problem=body.problem,
                            facts=body.facts, key=key, user_id=ctx.user.id, user_email=ctx.user.email)
    audit.record(db, ctx, "mapping.repair_requested", target_type="mapping_repair", target_id=r.id,
                 details={"mapping": a.name, "version": v.version_no, "decision": decision.status, "repair_type": decision.repair_type,
                          "incident_id": str(body.incident_id) if body.incident_id else None, "values_given": sorted(body.facts)})
    db.commit()
    if job is not None:
        background.add_task(jobs.run_now, job.id)
    return _out(db, r)


@router.get("", response_model=RepairList)
def list_repairs(mapping_id: uuid.UUID | None = None, incident_id: uuid.UUID | None = None, status: str = Query("", max_length=20),
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    where = [MappingRepairJob.tenant_id == ctx.tenant_id]
    if mapping_id:
        where.append(MappingVersion.asset_id == mapping_id)
    if incident_id:
        where.append(MappingRepairJob.incident_id == incident_id)
    if status:
        where.append(MappingRepairJob.status == status)
    base = (select(MappingRepairJob, MappingVersion, MappingAsset).join(MappingVersion, MappingVersion.id == MappingRepairJob.version_id)
            .join(MappingAsset, MappingAsset.id == MappingVersion.asset_id).where(*where))
    rows = db.execute(base.order_by(MappingRepairJob.created_at.desc(), MappingRepairJob.id).limit(limit).offset(offset)).all()
    return RepairList(items=[RepairSummary(**_summary(*row)) for row in rows], total=db.scalar(select(func.count()).select_from(base.subquery())) or 0)


def _get(repair_id: uuid.UUID, ctx: AuthContext, db: Session) -> MappingRepairJob:
    r = db.scalar(select(MappingRepairJob).where(MappingRepairJob.id == repair_id, MappingRepairJob.tenant_id == ctx.tenant_id))
    if r is None:
        raise HTTPException(404, "Repair not found.")
    return r


@router.get("/{repair_id}", response_model=RepairOut)
def get_repair(repair_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return _out(db, _get(repair_id, ctx, db))


@router.get("/{repair_id}/changes", response_model=list[ChangeOut])
def get_changes(repair_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return _out(db, _get(repair_id, ctx, db)).changes


@router.get("/{repair_id}/package")
def get_package(repair_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """A ZIP with the original, the proposed file, the changes, the checks and a SHA-256 for each file."""
    r = _get(repair_id, ctx, db)
    if r.status != "proposed":
        raise HTTPException(409, "This repair has no proposed file, so there is no package.")
    files = [db.get(MappingFile, db.get(MappingVersion, i).file_id) for i in (r.version_id, r.proposed_version_id)]
    try:
        original, proposed = (mapping_store.read_original(f) for f in files)
    except EncryptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except mapping_store.Damaged as exc:
        raise HTTPException(500, "A stored file does not match its SHA-256, so nothing was sent. Restore the database from a backup.") from exc
    out = _out(db, r)
    data = repair_package.build(out.model_dump(), validation.report(db, r), original, proposed)
    audit.record(db, ctx, "mapping.repair_package_downloaded", target_type="mapping_repair", target_id=r.id,
                 details={"mapping": out.mapping, "original_sha256": files[0].sha256, "proposed_sha256": files[1].sha256})
    db.commit()
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", out.mapping)[:100]
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}_repair_v{out.version_no}.zip"'})
