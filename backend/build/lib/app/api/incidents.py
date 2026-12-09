from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Analysis, Incident
from ..parsing.base import Platform
from ..schemas import (
    AnalysisOut,
    EventOut,
    IncidentDetail,
    IncidentList,
    IncidentSummary,
    LogLines,
    PasteIn,
    ResolveIn,
    SimilarOut,
)
from ..services.incidents import analysis_task, create_incident, resolve_incident
from ..services.similarity import find_similar, recurrence_count

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


def decode_log(data: bytes) -> str:
    if not data.strip():
        raise HTTPException(422, "The log is empty.")
    sample = data[:65536]
    if sample.count(b"\x00") > len(sample) // 20:
        raise HTTPException(
            422,
            "This looks like a binary PowerCenter log (.bin). Export it as text from the Log Viewer, "
            "or enable 'Write Backward Compatible Session Log File' on the session, then upload the text log.",
        )
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _platform(value: str | None) -> Platform | None:
    if not value or value == "auto":
        return None
    try:
        return Platform(value)
    except ValueError as exc:
        raise HTTPException(422, f"Unknown platform {value!r}; use powercenter, iics or auto.") from exc


def _schedule(background: BackgroundTasks, incident: Incident, analyze: bool) -> None:
    if analyze and get_settings().analysis_enabled:
        incident.status = "analyzing"
        background.add_task(analysis_task, incident.id)


def _detail(db: Session, incident: Incident) -> IncidentDetail:
    latest = db.scalars(
        select(Analysis).where(Analysis.incident_id == incident.id).order_by(Analysis.created_at.desc()).limit(1)
    ).first()
    base = IncidentSummary.model_validate(incident).model_dump()
    return IncidentDetail(
        **base,
        mapping=incident.mapping,
        run_id=incident.run_id,
        external_ref=incident.external_ref,
        facts=incident.facts or {},
        log_filename=incident.log_filename,
        log_format=incident.log_format,
        total_lines=incident.total_lines,
        primary_evidence_id=incident.primary_evidence_id,
        primary_error_message=incident.primary_error_message,
        external_codes=incident.external_codes or [],
        analysis_error=incident.analysis_error,
        resolution_notes=incident.resolution_notes,
        resolved_at=incident.resolved_at,
        events=[EventOut.model_validate(e) for e in incident.events],
        latest_analysis=AnalysisOut.model_validate(latest) if latest else None,
        similar=[SimilarOut(**{k: v for k, v in s.__dict__.items() if k != "primary_error_message"}) for s in find_similar(db, incident)],
        recurrence_count=recurrence_count(db, incident),
    )


@router.post("/upload", response_model=IncidentDetail, status_code=201)
async def upload_log(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    platform: str | None = Form(None),
    workflow: str | None = Form(None),
    session: str | None = Form(None),
    folder: str | None = Form(None),
    analyze: bool = Form(True),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"Log is larger than {settings.max_upload_bytes // (1024 * 1024)} MB.")
    text = decode_log(data)
    incident = create_incident(
        db,
        text=text,
        platform=_platform(platform),
        source="upload",
        filename=file.filename,
        metadata={"workflow": workflow or "", "session": session or "", "folder": folder or ""},
    )
    _schedule(background, incident, analyze)
    db.commit()
    return _detail(db, incident)


@router.post("/paste", response_model=IncidentDetail, status_code=201)
def paste_log(body: PasteIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    incident = create_incident(
        db,
        text=body.text,
        platform=_platform(body.platform),
        source="paste",
        metadata={"workflow": body.workflow or "", "session": body.session or "", "folder": body.folder or ""},
    )
    _schedule(background, incident, body.analyze)
    db.commit()
    return _detail(db, incident)


@router.get("", response_model=IncidentList)
def list_incidents(
    q: str | None = None,
    status: str | None = None,
    platform: str | None = None,
    category: str | None = None,
    fingerprint: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    stmt = select(Incident)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                Incident.title.ilike(like),
                Incident.workflow.ilike(like),
                Incident.session.ilike(like),
                Incident.primary_error_code.ilike(like),
                Incident.primary_error_message.ilike(like),
            )
        )
    if status:
        stmt = stmt.where(Incident.status == status)
    if platform:
        stmt = stmt.where(Incident.platform == platform)
    if category:
        stmt = stmt.where(or_(Incident.category == category, Incident.preliminary_category == category))
    if fingerprint:
        stmt = stmt.where(Incident.fingerprint == fingerprint)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Incident.created_at.desc()).limit(limit).offset(offset)).all()
    return IncidentList(items=[IncidentSummary.model_validate(r) for r in rows], total=total)


def _get(db: Session, incident_id: uuid.UUID) -> Incident:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")
    return incident


@router.get("/{incident_id}", response_model=IncidentDetail)
def get_incident(incident_id: uuid.UUID, db: Session = Depends(get_db)):
    return _detail(db, _get(db, incident_id))


@router.get("/{incident_id}/log", response_model=LogLines)
def get_log_lines(
    incident_id: uuid.UUID,
    start: int = Query(1, ge=1),
    end: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    incident = _get(db, incident_id)
    lines = incident.raw_log.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    end = min(end or start + 199, len(lines), start + 1999)
    return LogLines(start=start, end=end, total_lines=len(lines), lines=lines[start - 1 : end])


@router.get("/{incident_id}/analyses", response_model=list[AnalysisOut])
def list_analyses(incident_id: uuid.UUID, db: Session = Depends(get_db)):
    _get(db, incident_id)
    rows = db.scalars(select(Analysis).where(Analysis.incident_id == incident_id).order_by(Analysis.created_at.desc()))
    return [AnalysisOut.model_validate(r) for r in rows]


@router.post("/{incident_id}/analyze", response_model=IncidentDetail, status_code=202)
def reanalyze(incident_id: uuid.UUID, background: BackgroundTasks, db: Session = Depends(get_db)):
    incident = _get(db, incident_id)
    if incident.status == "analyzing":
        raise HTTPException(409, "An analysis is already running for this incident.")
    if not get_settings().analysis_enabled:
        raise HTTPException(503, "Claude analysis is disabled (CROSSSIGHT_ANALYSIS_ENABLED=false).")
    _schedule(background, incident, True)
    db.commit()
    return _detail(db, incident)


@router.post("/{incident_id}/resolve", response_model=IncidentDetail)
def resolve(incident_id: uuid.UUID, body: ResolveIn, db: Session = Depends(get_db)):
    incident = resolve_incident(db, _get(db, incident_id), body.notes)
    return _detail(db, incident)


@router.delete("/{incident_id}", status_code=204)
def delete_incident(incident_id: uuid.UUID, db: Session = Depends(get_db)):
    db.delete(_get(db, incident_id))
    db.commit()
