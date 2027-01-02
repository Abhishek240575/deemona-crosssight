"""Validation of proposed repairs: run the static levels, add evidence from PowerCenter, read the report,
and keep regression cases. Nothing here contacts PowerCenter or deploys anything."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..mapping.expression import NUMBER, type_of
from ..mapping.lossless import LosslessError
from ..mapping.powercenter_xml import MappingParseError
from ..mapping.validation.evaluate import read
from ..mapping.validation.evidence import NotEvidence
from ..mapping.validation.levels import overall
from ..models import MappingAsset, MappingRegressionCase, MappingRepairJob, MappingVersion, utcnow
from ..parsing.extract import ExtractError, decode
from ..security import audit
from ..security.crypto import EncryptionUnavailable
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..security.redact import redact
from ..services import mapping_index, mapping_store, validation
from .repairs import RepairSummary, _get, _summary

router = APIRouter(prefix="/api/v1", tags=["validation"])


class LevelOut(BaseModel):
    level: str
    title: str
    status: str  # passed | failed | incomplete | not_run
    summary: str
    items: list[dict[str, str]]
    at: datetime | None
    by: str | None
    environment: str | None
    evidence: str | None
    evidence_sha256: str | None


class TestRunOut(BaseModel):
    kind: str
    environment: str
    filename: str
    sha256: str
    facts: dict[str, Any]
    at: datetime
    by: str | None


class ReportOut(BaseModel):
    state: str  # not_run | failed | static | imported | incomplete | validated
    summary: str
    levels: list[LevelOut]
    history: list[TestRunOut]
    validator_version: str


class ValidationRow(BaseModel):
    repair: RepairSummary
    state: str
    summary: str
    levels: dict[str, str]


class ValidationList(BaseModel):
    items: list[ValidationRow]
    total: int


class CaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    transformation: str = Field(min_length=1, max_length=300)
    port: str = Field(min_length=1, max_length=300)
    inputs: dict[str, str | None] = Field(default_factory=dict)  # null means NULL
    expected_kind: Literal["value", "null", "error"]
    expected: str | None = Field(None, max_length=2000)

    @field_validator("inputs")
    @classmethod
    def _inputs(cls, v: dict[str, str | None]) -> dict[str, str | None]:
        if len(v) > 50 or any(len(k) > 300 or len(x or "") > 2000 for k, x in v.items()):
            raise ValueError("Give at most 50 inputs of up to 2,000 characters.")
        return v

    @model_validator(mode="after")
    def _expected(self) -> CaseIn:
        if (self.expected_kind == "value") != (self.expected is not None):
            raise ValueError("Give the expected value, or choose NULL or a row error.")
        return self


class CaseOut(CaseIn):
    id: uuid.UUID
    created_by_email: str | None
    created_at: datetime


def _case(c: MappingRegressionCase) -> CaseOut:
    return CaseOut(**{k: getattr(c, k) for k in CaseOut.model_fields})


@router.get("/validations", response_model=ValidationList)
def list_validations(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)),
                     db: Session = Depends(get_db)):
    """Proposed repairs with the newest stored result of each level."""
    base = (select(MappingRepairJob, MappingVersion, MappingAsset).join(MappingVersion, MappingVersion.id == MappingRepairJob.version_id)
            .join(MappingAsset, MappingAsset.id == MappingVersion.asset_id).where(MappingRepairJob.tenant_id == ctx.tenant_id, MappingRepairJob.status == "proposed"))
    rows = db.execute(base.order_by(MappingRepairJob.created_at.desc(), MappingRepairJob.id).limit(limit).offset(offset)).all()
    found = validation.latest(db, [r.id for r, _, _ in rows])
    items = []
    for r, v, a in rows:
        state, text = overall(found.get(r.id, {}))
        items.append(ValidationRow(repair=RepairSummary(**_summary(r, v, a)), state=state, summary=text, levels=found.get(r.id, {})))
    return ValidationList(items=items, total=db.scalar(select(func.count()).select_from(base.subquery())) or 0)


@router.get("/repairs/{repair_id}/validation", response_model=ReportOut)
def get_report(repair_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return validation.report(db, _get(repair_id, ctx, db))


@router.post("/repairs/{repair_id}/validate", response_model=ReportOut)
def validate(repair_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_REPAIR)), db: Session = Depends(get_db)):
    """Run structure, expressions, metadata and regression again. No Claude call."""
    r = _get(repair_id, ctx, db)
    try:
        validation.run_static(db, r, (ctx.user.id, ctx.user.email))
    except validation.NotReady as exc:
        raise HTTPException(409, str(exc)) from exc
    db.flush()
    out = validation.report(db, r)
    audit.record(db, ctx, "mapping.repair_validated", target_type="mapping_repair", target_id=r.id, details={x["level"]: x["status"] for x in out["levels"]})
    db.commit()
    return out


@router.post("/repairs/{repair_id}/test", response_model=ReportOut)
def add_test(repair_id: uuid.UUID, kind: Literal["import", "run"] = Form(...), environment: str = Form(..., min_length=1, max_length=200),
             not_production: bool = Form(False), time_zone: str = Form("UTC", max_length=60), file: UploadFile = File(...),
             ctx: AuthContext = Depends(require(Perm.MAPPINGS_REPAIR)), db: Session = Depends(get_db)):
    """Add what PowerCenter gave back: an export made after the import, or the session log of a test run."""
    r = _get(repair_id, ctx, db)
    if not not_production:
        raise HTTPException(422, "Confirm that this was done outside production. An unapproved repair must not be tested in production.")
    try:
        zone = ZoneInfo(time_zone)
    except Exception as exc:  # noqa: BLE001 - several error types for a bad name
        raise HTTPException(422, "This time zone is not known.") from exc
    limit = mapping_store.MAX_EXPORT_BYTES if kind == "import" else get_settings().max_upload_bytes
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {limit // 1048576} MB.")
    try:
        run = validation.add_evidence(db, r, kind, data, file.filename or "", redact(environment.strip()), zone, decode, (ctx.user.id, ctx.user.email))
    except validation.NotReady as exc:
        raise HTTPException(409, str(exc)) from exc
    except (NotEvidence, ExtractError, MappingParseError, LosslessError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except mapping_store.NotStored as exc:
        raise HTTPException(507, str(exc)) from exc
    except (EncryptionUnavailable, mapping_store.Damaged) as exc:
        raise HTTPException(503, "The proposed file can't be opened. Downloading it shows the reason.") from exc
    db.flush()
    out = validation.report(db, r)
    audit.record(db, ctx, "mapping.repair_evidence_added", target_type="mapping_repair", target_id=r.id,
                 details={"kind": kind, "environment": run.environment, "sha256": run.sha256, "state": out["state"]})
    db.commit()
    return out


def _asset(asset_id: uuid.UUID, ctx: AuthContext, db: Session) -> MappingAsset:
    a = db.scalar(select(MappingAsset).where(MappingAsset.id == asset_id, MappingAsset.tenant_id == ctx.tenant_id))
    if a is None:
        raise HTTPException(404, "Mapping not found.")
    return a


@router.get("/mappings/{asset_id}/regression-cases", response_model=list[CaseOut])
def list_cases(asset_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return [_case(c) for c in validation.cases(db, _asset(asset_id, ctx, db).id)]


@router.post("/mappings/{asset_id}/regression-cases", response_model=CaseOut, status_code=201)
def add_case(asset_id: uuid.UUID, body: CaseIn, ctx: AuthContext = Depends(require(Perm.MAPPINGS_REPAIR)), db: Session = Depends(get_db)):
    a = _asset(asset_id, ctx, db)
    if len(validation.cases(db, a.id)) >= 100:
        raise HTTPException(409, "A mapping can have 100 regression cases. Remove one first.")
    v = db.scalars(select(MappingVersion).where(MappingVersion.asset_id == a.id).order_by(MappingVersion.version_no.desc()).limit(1)).one()
    analysis = mapping_index.read_now(db, v)
    if analysis is None or analysis.status != "ready":
        raise HTTPException(409, "The newest version of this mapping can't be read yet. Try again in a minute.")
    t = mapping_index.load(db, v, a, analysis).transformation(body.transformation)
    p = t.port(body.port) if t else None
    if p is None or p.is_input or not p.expression.strip():
        raise HTTPException(422, f"{body.transformation}.{body.port} has no expression to check.")
    for name, value in body.inputs.items():
        q = t.port(name)
        if q is None or not q.is_input:
            raise HTTPException(422, f"{body.transformation} has no input port {name}.")
        try:
            read(value, q.datatype)
        except ValueError as exc:
            raise HTTPException(422, f"{name}: {exc}") from exc
    if body.expected is not None and type_of(p.datatype) == NUMBER:
        try:
            read(body.expected, p.datatype)
        except ValueError as exc:
            raise HTTPException(422, f"Expected value: {exc}") from exc
    if any(redact(x) != x for x in [body.name, body.expected or "", *(x or "" for x in body.inputs.values())]):
        raise HTTPException(422, "A value looks like a password or key. Use made-up values.")
    c = MappingRegressionCase(tenant_id=ctx.tenant_id, asset_id=a.id, created_by_user_id=ctx.user.id, created_by_email=ctx.user.email,
                              **{**body.model_dump(), "transformation": t.name, "port": p.name})
    db.add(c)
    db.flush()
    audit.record(db, ctx, "mapping.regression_case_added", target_type="mapping", target_id=a.id, details={"case": c.name, "port": f"{t.name}.{p.name}"})
    db.commit()
    return _case(c)


@router.delete("/mappings/{asset_id}/regression-cases/{case_id}", status_code=204)
def remove_case(asset_id: uuid.UUID, case_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_REPAIR)), db: Session = Depends(get_db)):
    """Stop using a case. It is kept, because earlier results were made with it."""
    a = _asset(asset_id, ctx, db)
    c = next((c for c in validation.cases(db, a.id) if c.id == case_id), None)
    if c is None:
        raise HTTPException(404, "Regression case not found.")
    c.archived_at = utcnow()
    audit.record(db, ctx, "mapping.regression_case_removed", target_type="mapping", target_id=a.id, details={"case": c.name})
    db.commit()
