"""Performance findings and impact reports for a stored mapping version. Read only, no Claude call."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..mapping import performance
from ..mapping.model import Mapping
from ..models import Incident, MappingAsset, MappingVersion
from ..parsing.extract import ExtractError, decode
from ..parsing.parser import parse_log
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import mapping_impact, mapping_index
from .mappings import _read

router = APIRouter(prefix="/api/v1/mappings/versions", tags=["mapping reports"])


class AdviceOut(BaseModel):
    rule: str
    transformation: str
    title: str
    current: str
    proposed: str
    reasoning: str
    benefit: str
    side_effects: str
    validation: str
    source: str
    line: int


class RunOut(BaseModel):
    origin: str  # where the log came from
    incident_id: uuid.UUID | None
    threads: list[dict[str, Any]]
    busiest: dict[str, Any] | None
    source: str


class PerformanceOut(BaseModel):
    mapping: str
    version_no: int
    transformations: int
    findings: list[AdviceOut]
    run: RunOut | None
    not_seen: list[str]


class ReportOut(BaseModel):
    key: str
    title: str
    rows: list[dict[str, Any]]
    not_seen: list[str]


class ImpactOut(BaseModel):
    mapping: str
    version_no: int
    transformation: str
    transformations: list[str]
    reports: list[ReportOut]
    unread_versions: int


def _load(version_id: uuid.UUID, ctx: AuthContext, db: Session) -> tuple[MappingVersion, MappingAsset, Mapping]:
    v, a, analysis = _read(version_id, ctx, db)
    if analysis is None:
        raise HTTPException(409, "This version is still being read. Try again in a minute.")
    if analysis.status != "ready":
        raise HTTPException(409, f"This version could not be read. {analysis.error or ''}".strip())
    return v, a, mapping_index.load(db, v, a, analysis)


def _run(text: str, origin: str, incident_id: uuid.UUID | None) -> RunOut | None:
    found = performance.threads(text)
    return RunOut(origin=origin, incident_id=incident_id, threads=found, busiest=performance.busiest(found), source=performance.THREADS) if found else None


def _out(v: MappingVersion, a: MappingAsset, m: Mapping, run: RunOut | None) -> PerformanceOut:
    extra = [] if run else ["How long each part of a run takes: no log with thread statistics was given."]
    return PerformanceOut(mapping=a.name, version_no=v.version_no, transformations=len(m.transformations), findings=[AdviceOut(**x.to_dict()) for x in performance.advise(m)],
                          run=run, not_seen=[*extra, *performance.not_seen(m)])


@router.get("/{version_id}/performance", response_model=PerformanceOut)
def get_performance(version_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """Findings from the design, and thread figures from the newest incident log of this mapping that has them."""
    v, a, m = _load(version_id, ctx, db)
    run = None
    if ctx.can(Perm.INCIDENTS_READ):
        rows = db.execute(select(Incident.id, Incident.title, Incident.raw_log).where(
            Incident.tenant_id == ctx.tenant_id, Incident.mapping == a.name, Incident.platform == "powercenter", Incident.raw_log.contains("Busy Percentage"))
            .order_by(Incident.created_at.desc()).limit(3))
        run = next((x for i, title, text in rows if (x := _run(text, title, i))), None)
    return _out(v, a, m, run)


@router.post("/{version_id}/performance", response_model=PerformanceOut)
def measure(version_id: uuid.UUID, file: UploadFile = File(...), ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """The same report with the thread figures of a session log. The log is not stored."""
    v, a, m = _load(version_id, ctx, db)
    limit = get_settings().max_upload_bytes
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {limit // 1048576} MB.")
    try:
        text = decode(data)
    except ExtractError as exc:
        raise HTTPException(422, str(exc)) from exc
    name = parse_log(text).facts.get("mapping")
    if name != a.name:
        raise HTTPException(422, f"The log {'is for the mapping ' + name if name else 'does not name its mapping'}, not {a.name}.")
    run = _run(text, (file.filename or "log")[:300], None)
    if run is None:
        raise HTTPException(422, "The log has no thread statistics. PowerCenter writes them at the end of a complete session log.")
    return _out(v, a, m, run)


@router.get("/{version_id}/impact", response_model=ImpactOut)
def get_impact(version_id: uuid.UUID, transformation: str = Query("", max_length=1000), ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """What this mapping, or one transformation in it, depends on and what depends on it."""
    v, a, m = _load(version_id, ctx, db)
    if transformation and m.transformation(transformation) is None:
        raise HTTPException(404, "The mapping has no such transformation.")
    return ImpactOut(mapping=a.name, version_no=v.version_no, transformation=transformation, transformations=[t.name for t in m.transformations],
                     reports=[ReportOut(**r) for r in mapping_impact.reports(db, v, m, transformation)], unread_versions=mapping_impact.unread(db, v))
