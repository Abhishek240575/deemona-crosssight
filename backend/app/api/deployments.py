"""Approval and deployment of repaired mappings. A person imports the approved file into PowerCenter by
hand; nothing here contacts PowerCenter."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..mapping.lossless import LosslessError
from ..mapping.powercenter_xml import MappingParseError
from ..mapping.validation.evidence import NotEvidence
from ..models import DeploymentAudit, DeploymentJob, Incident, MappingAsset, MappingFile, MappingRepairJob, MappingVersion
from ..parsing.extract import ExtractError, decode
from ..security import audit
from ..security.crypto import EncryptionUnavailable
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..security.redact import redact
from ..services import deployments, mapping_store, validation
from .repairs import _get as _repair

router = APIRouter(prefix="/api/v1", tags=["deployments"])


class DeploymentIn(BaseModel):
    """Either a repair with its target, or a deployment to undo."""

    repair_id: uuid.UUID | None = None
    environment_kind: Literal["production", "non_production"] | None = None
    environment: str = Field("", max_length=200)
    repository: str = Field("", max_length=300)
    folder: str = Field("", max_length=300)
    high_risk: bool = False
    rollback_of: uuid.UUID | None = None
    comment: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _one(self) -> DeploymentIn:
        if (self.repair_id is None) == (self.rollback_of is None):
            raise ValueError("Name either a repair or a deployment to undo.")
        if self.repair_id and not (self.environment_kind and self.environment.strip() and self.repository.strip() and self.folder.strip()):
            raise ValueError("Give the environment, the repository and the folder.")
        return self


class DecisionIn(BaseModel):
    deployment_id: uuid.UUID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # the file the person looked at
    comment: str = Field(min_length=1, max_length=2000)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class DeploymentRow(BaseModel):
    id: uuid.UUID
    kind: str
    repair_id: uuid.UUID
    mapping_id: uuid.UUID
    mapping: str
    environment_kind: str
    environment: str
    repository: str
    folder: str
    sha256: str
    high_risk: bool
    approvals_needed: int
    approved_by: list[str]
    status: str
    status_reason: str
    execution_status: str  # passed | failed | incomplete | not_run
    rollback_of: uuid.UUID | None
    rolled_back_by: uuid.UUID | None
    requested_by_email: str | None
    created_at: datetime
    completed_at: datetime | None


class DeploymentList(BaseModel):
    items: list[DeploymentRow]
    total: int


class ApprovalOut(BaseModel):
    decision: str
    sha256: str
    environment: str
    comment: str
    validation: dict[str, str]
    user_email: str | None
    created_at: datetime


class EventOut(BaseModel):
    event: str
    status: str
    details: dict[str, Any]
    user_email: str | None
    created_at: datetime


class DeploymentOut(DeploymentRow):
    comment: str
    risks: list[str]
    impact: dict[str, Any]
    original_version_no: int
    proposed_version_no: int | None
    proposed_version_id: uuid.UUID | None
    incident_id: uuid.UUID | None
    incident_title: str | None
    repair_reason: str
    validation_state: str
    validation_summary: str
    validation_levels: dict[str, str]
    approvals: list[ApprovalOut]
    cannot_approve: str | None  # why the signed-in person can't approve
    approved_at: datetime | None
    released_at: datetime | None
    backup_sha256: str | None
    result: dict[str, Any]
    execution: dict[str, Any]
    history: list[EventOut]


class PlanOut(BaseModel):
    available: bool
    why: str
    backup_sha256: str | None
    backup_filename: str | None
    deployed_sha256: str
    steps: list[str]


def _row(db: Session, j: DeploymentJob, a: MappingAsset) -> dict[str, Any]:
    keep = ("id", "kind", "repair_id", "environment_kind", "environment", "repository", "folder", "sha256", "high_risk", "approvals_needed", "status", "status_reason",
            "rollback_of", "requested_by_email", "created_at", "completed_at")
    return {**{k: getattr(j, k) for k in keep}, "mapping_id": a.id, "mapping": a.name, "execution_status": j.execution.get("status", "not_run"),
            "approved_by": [x.user_email or "" for x in deployments.approvals(db, j.id) if x.decision == "approved"],
            "rolled_back_by": db.scalar(select(DeploymentJob.id).where(DeploymentJob.rollback_of == j.id, DeploymentJob.status == "succeeded").limit(1))}


def _out(db: Session, j: DeploymentJob, ctx: AuthContext) -> DeploymentOut:
    r = db.get(MappingRepairJob, j.repair_id)
    given = deployments.approvals(db, j.id)
    incident = db.get(Incident, r.incident_id) if r.incident_id else None
    checked = validation.report(db, r)
    return DeploymentOut(
        **_row(db, j, db.get(MappingAsset, j.asset_id)), comment=j.comment, risks=j.risks, impact=j.impact,
        original_version_no=db.get(MappingVersion, r.version_id).version_no,
        proposed_version_no=db.get(MappingVersion, r.proposed_version_id).version_no if r.proposed_version_id else None, proposed_version_id=r.proposed_version_id,
        incident_id=incident.id if incident else None, incident_title=incident.title if incident else None, repair_reason=r.reason,
        validation_state=checked["state"], validation_summary=checked["summary"], validation_levels={x["level"]: x["status"] for x in checked["levels"]},
        approvals=[ApprovalOut(**{k: getattr(a, k) for k in ApprovalOut.model_fields}) for a in given], cannot_approve=deployments.not_allowed(j, given, ctx.user.id),
        approved_at=j.approved_at, released_at=j.released_at, backup_sha256=db.get(MappingFile, j.backup_file_id).sha256 if j.backup_file_id else None,
        result=j.result, execution=j.execution,
        history=[EventOut(**{k: getattr(e, k) for k in EventOut.model_fields})
                 for e in db.scalars(select(DeploymentAudit).where(DeploymentAudit.deployment_id == j.id).order_by(DeploymentAudit.id))])


def _get(deployment_id: uuid.UUID, ctx: AuthContext, db: Session, lock: bool = False) -> DeploymentJob:
    q = select(DeploymentJob).where(DeploymentJob.id == deployment_id, DeploymentJob.tenant_id == ctx.tenant_id)
    j = db.scalar(q.with_for_update() if lock else q)
    if j is None:
        raise HTTPException(404, "Deployment not found.")
    return j


def _done(db: Session, ctx: AuthContext, j: DeploymentJob, action: str, **details: Any) -> DeploymentOut:
    db.flush()
    audit.record(db, ctx, f"deployment.{action}", target_type="deployment", target_id=j.id,
                 details={"status": j.status, "sha256": j.sha256, "environment": j.environment, **details})
    db.commit()
    return _out(db, j, ctx)


def _denied(db: Session, ctx: AuthContext, j_id: uuid.UUID, action: str, exc: Exception) -> HTTPException:
    """A refused step is audited too, on its own."""
    db.rollback()
    audit.record_now(f"deployment.{action}", tenant_id=ctx.tenant_id, actor_id=ctx.user.id, actor_email=ctx.user.email, outcome="denied", target_type="deployment",
                     target_id=j_id, details={"reason": str(exc)[:500]}, request=ctx.request)
    return HTTPException(409, str(exc))


@router.post("/deployments", response_model=DeploymentOut, status_code=201)
def request_deployment(body: DeploymentIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)), db: Session = Depends(get_db)):
    """Ask for approval. Nothing can be started before the approvals are there."""
    comment = redact(body.comment.strip())
    try:
        if body.rollback_of:
            j = deployments.request_rollback(db, _get(body.rollback_of, ctx, db, lock=True), comment, ctx.user)
        else:
            j = deployments.request(db, _repair(body.repair_id, ctx, db), environment_kind=body.environment_kind, environment=redact(body.environment.strip()),
                                    repository=body.repository.strip(), folder=body.folder.strip(), comment=comment, high_risk=body.high_risk, user=ctx.user)
        return _done(db, ctx, j, "requested", kind=j.kind, approvals_needed=j.approvals_needed)
    except deployments.Refused as exc:
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Another deployment of this mapping to this folder is still open.") from exc


@router.get("/deployments", response_model=DeploymentList)
def list_deployments(status: str = Query("", max_length=20), repair_id: uuid.UUID | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                     ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    where = [DeploymentJob.tenant_id == ctx.tenant_id]
    if status:
        where.append(DeploymentJob.status == status)
    if repair_id:
        where.append(DeploymentJob.repair_id == repair_id)
    rows = db.execute(select(DeploymentJob, MappingAsset).join(MappingAsset, MappingAsset.id == DeploymentJob.asset_id).where(*where)
                      .order_by(DeploymentJob.created_at.desc(), DeploymentJob.id).limit(limit).offset(offset)).all()
    return DeploymentList(items=[DeploymentRow(**_row(db, j, a)) for j, a in rows], total=db.scalar(select(func.count()).select_from(DeploymentJob).where(*where)) or 0)


@router.get("/deployments/{deployment_id}", response_model=DeploymentOut)
def get_deployment(deployment_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return _out(db, _get(deployment_id, ctx, db), ctx)


@router.get("/deployments/{deployment_id}/rollback-plan", response_model=PlanOut)
def get_rollback_plan(deployment_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return deployments.rollback_plan(db, _get(deployment_id, ctx, db))


def _decide(repair_id: uuid.UUID, body: DecisionIn, decision: str, ctx: AuthContext, db: Session) -> DeploymentOut:
    j = _get(body.deployment_id, ctx, db, lock=True)
    if j.repair_id != repair_id:
        raise HTTPException(404, "Deployment not found.")
    try:
        deployments.decide(db, j, decision, body.sha256, redact(body.comment.strip()), ctx.user)
    except deployments.Refused as exc:
        raise _denied(db, ctx, body.deployment_id, decision, exc) from exc
    except EncryptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return _done(db, ctx, j, decision)


@router.post("/repairs/{repair_id}/approve", response_model=DeploymentOut)
def approve(repair_id: uuid.UUID, body: DecisionIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_APPROVE)), db: Session = Depends(get_db)):
    """Approve exactly one file for exactly one environment."""
    return _decide(repair_id, body, "approved", ctx, db)


@router.post("/repairs/{repair_id}/reject", response_model=DeploymentOut)
def reject(repair_id: uuid.UUID, body: DecisionIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_APPROVE)), db: Session = Depends(get_db)):
    return _decide(repair_id, body, "rejected", ctx, db)


def _upload(file: UploadFile, limit: int) -> bytes:
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {limit // 1048576} MB.")
    return data


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001 - several error types for a bad name
        raise HTTPException(422, "This time zone is not known.") from exc


def _step(db: Session, ctx: AuthContext, deployment_id: uuid.UUID, action: str, what) -> DeploymentOut:
    """Run one step on the locked row, with its errors as answers a person can use."""
    j = _get(deployment_id, ctx, db, lock=True)
    try:
        what(j)
    except deployments.Refused as exc:
        raise _denied(db, ctx, deployment_id, action, exc) from exc
    except (NotEvidence, ExtractError, MappingParseError, LosslessError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except mapping_store.NotStored as exc:
        raise HTTPException(507, str(exc)) from exc
    except EncryptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except mapping_store.Damaged as exc:
        raise HTTPException(500, "A stored file does not match its SHA-256. Restore the database from a backup.") from exc
    return _done(db, ctx, j, action)


@router.post("/deployments/{deployment_id}/start", response_model=DeploymentOut)
def start(deployment_id: uuid.UUID, time_zone: str = Form("UTC", max_length=60), file: UploadFile | None = File(None),
          ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)), db: Session = Depends(get_db)):
    """Release the approved file. Production needs a fresh export of what it holds now: the backup."""
    zone, data = _zone(time_zone), _upload(file, mapping_store.MAX_EXPORT_BYTES) if file else None
    return _step(db, ctx, deployment_id, "started", lambda j: deployments.release(db, j, data, (file.filename if file else "") or "", zone, ctx.user))


@router.post("/deployments/{deployment_id}/result", response_model=DeploymentOut)
def add_result(deployment_id: uuid.UUID, kind: Literal["export", "run"] = Form(...), time_zone: str = Form("UTC", max_length=60), file: UploadFile = File(...),
               ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)), db: Session = Depends(get_db)):
    """An export made after the import confirms the deployment; then the log of a run can be added."""
    zone = _zone(time_zone)
    data = _upload(file, mapping_store.MAX_EXPORT_BYTES if kind == "export" else get_settings().max_upload_bytes)
    name = file.filename or ""
    if kind == "export":
        return _step(db, ctx, deployment_id, "result_recorded", lambda j: deployments.record_export(db, j, data, name, zone, ctx.user))
    return _step(db, ctx, deployment_id, "run_recorded", lambda j: deployments.record_run(db, j, decode(data), name, hashlib.sha256(data).hexdigest(), zone, ctx.user))


@router.post("/deployments/{deployment_id}/fail", response_model=DeploymentOut)
def fail(deployment_id: uuid.UUID, body: ReasonIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)), db: Session = Depends(get_db)):
    return _step(db, ctx, deployment_id, "failure_recorded", lambda j: deployments.record_failure(db, j, redact(body.reason.strip()), ctx.user))


@router.post("/deployments/{deployment_id}/cancel", response_model=DeploymentOut)
def cancel(deployment_id: uuid.UUID, body: ReasonIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)), db: Session = Depends(get_db)):
    return _step(db, ctx, deployment_id, "cancelled", lambda j: deployments.cancel(db, j, redact(body.reason.strip()), ctx.user))


@router.get("/deployments/{deployment_id}/file")
def download(deployment_id: uuid.UUID, which: Literal["approved", "backup", "result"] = "approved", ctx: AuthContext = Depends(require(Perm.MAPPINGS_DEPLOY)),
             db: Session = Depends(get_db)):
    """The approved file, once the deployment was started, or the backup or the export made afterwards."""
    j = _get(deployment_id, ctx, db)
    if which == "approved" and j.status not in ("released", "succeeded", "failed"):
        raise _denied(db, ctx, j.id, "file_downloaded", deployments.Refused("The approved file is available once the deployment is approved and started."))
    file_id = {"approved": j.file_id, "backup": j.backup_file_id, "result": j.result_file_id}[which]
    if file_id is None:
        raise HTTPException(404, "There is no such file.")
    try:
        data = deployments._artifact(db, j) if which == "approved" else mapping_store.read_original(db.get(MappingFile, file_id))
    except EncryptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except mapping_store.Damaged as exc:
        raise HTTPException(500, "The stored file does not match its SHA-256, so nothing was sent. Restore the database from a backup.") from exc
    sha = hashlib.sha256(data).hexdigest()
    deployments.event(db, j, "file_downloaded", ctx.user, file=which, sha256=sha)
    audit.record(db, ctx, "deployment.file_downloaded", target_type="deployment", target_id=j.id, details={"file": which, "sha256": sha})
    db.commit()
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", db.get(MappingAsset, j.asset_id).name)[:100]
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{name}_{which}.xml"', "X-Content-SHA256": sha})
