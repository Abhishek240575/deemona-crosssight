from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Analysis, Incident
from ..parsing.base import Platform
from ..parsing.extract import ExtractError, decode, extract
from ..schemas import (
    AnalysisOut,
    CreatedRef,
    EventOut,
    FeedbackIn,
    MappingDesignOut,
    IncidentDetail,
    IncidentList,
    IncidentSummary,
    LogLines,
    PasteIn,
    ResolutionIn,
    ResolveIn,
    SimilarOut,
    ValidationIn,
)
from ..services.incidents import (
    REJECTING_VERDICTS,
    create_incident,
    record_feedback,
    reinvestigations_used,
    resolve_incident,
)
from ..mapping.powercenter_xml import MappingParseError, parse_export, read_root
from ..services import jobs, mapping_design, mapping_store, rca
from ..services.similarity import find_similar, recurrence_count
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.rbac import Perm

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


def decode_log(data: bytes) -> str:
    try:
        return decode(data)
    except ExtractError as exc:
        raise HTTPException(422, str(exc)) from exc


def _platform(value: str | None) -> Platform | None:
    if not value or value == "auto":
        return None
    try:
        return Platform(value)
    except ValueError as exc:
        raise HTTPException(422, f"Unknown platform {value!r}; use powercenter, iics or auto.") from exc


def schedule_analysis(db: Session, background: BackgroundTasks, incident: Incident, ctx: AuthContext) -> bool:
    """Start the investigation of a new incident when it is allowed and within the month's budget.
    The caller commits; the job starts after the response and survives a restart."""
    if not get_settings().analysis_enabled or not ctx.can(Perm.INCIDENTS_ANALYZE):
        return False
    budget = jobs.manual_budget(db, incident.tenant_id)
    if budget["exhausted"]:
        incident.analysis_error = f"Not analysed yet. {jobs.budget_message(budget)}"
        return False
    job = jobs.enqueue_analysis(db, incident, user_id=ctx.user.id)
    background.add_task(jobs.run_now, job.id)
    return True


def _require_budget(db: Session, ctx: AuthContext) -> None:
    budget = jobs.manual_budget(db, ctx.tenant_id)
    if budget["exhausted"]:
        raise HTTPException(429, jobs.budget_message(budget))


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
        source_format=incident.source_format,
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
        reinvestigations_used=reinvestigations_used(db, incident.id),
        reinvestigations_limit=get_settings().feedback_max_reinvestigations,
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
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_CREATE)),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"Log is larger than {settings.max_upload_bytes // (1024 * 1024)} MB.")
    plat = _platform(platform)
    try:
        # Off the event loop: unpacking and converting a large file takes a while.
        found = await run_in_threadpool(extract, file.filename or "", data, settings.max_upload_bytes)
    except ExtractError as exc:
        raise HTTPException(422, str(exc)) from exc
    created: list[Incident] = []
    for item in found.logs:
        incident = create_incident(
            db,
            text=item.text,
            platform=plat,
            source="upload",
            filename=item.name or None,
            metadata={"workflow": workflow or "", "session": session or "", "folder": folder or ""},
            tenant_id=ctx.tenant_id,
            created_by_user_id=ctx.user.id,
        )
        incident.source_format, incident.original_upload = item.source_format, item.original
        # A log without any problem in it is only worth a Claude call when it was sent on its own.
        started = (analyze and (len(found.logs) == 1 or incident.primary_evidence_id is not None)
                   and schedule_analysis(db, background, incident, ctx))
        audit.record(db, ctx, "incident.create", target_type="incident", target_id=incident.id,
                     details={"source": "upload", "filename": item.name, "analyze": started,
                              **({"archive": file.filename} if len(found.logs) > 1 or item.name != file.filename else {})})
        db.commit()
        created.append(incident)
    # Open on the first log that shows a problem.
    main = next((i for i in created if i.primary_evidence_id), created[0])
    out = _detail(db, main)
    out.also_created = [CreatedRef(id=i.id, title=i.title) for i in created if i is not main]
    out.skipped_files = found.skipped
    return out


@router.post("/paste", response_model=IncidentDetail, status_code=201)
def paste_log(body: PasteIn, background: BackgroundTasks, ctx: AuthContext = Depends(require(Perm.INCIDENTS_CREATE)),
              db: Session = Depends(get_db)):
    incident = create_incident(
        db,
        text=body.text,
        platform=_platform(body.platform),
        source="paste",
        metadata={"workflow": body.workflow or "", "session": body.session or "", "folder": body.folder or ""},
        tenant_id=ctx.tenant_id,
        created_by_user_id=ctx.user.id,
    )
    started = body.analyze and schedule_analysis(db, background, incident, ctx)
    audit.record(db, ctx, "incident.create", target_type="incident", target_id=incident.id,
                 details={"source": "paste", "analyze": started})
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
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    stmt = select(Incident).where(Incident.tenant_id == ctx.tenant_id)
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


def _get(db: Session, incident_id: uuid.UUID, ctx: AuthContext) -> Incident:
    incident = db.get(Incident, incident_id)
    # Another tenant's incident is reported as missing, so its existence is not revealed.
    if incident is None or incident.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Incident not found.")
    return incident


@router.get("/{incident_id}", response_model=IncidentDetail)
def get_incident(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                 db: Session = Depends(get_db)):
    return _detail(db, _get(db, incident_id, ctx))


@router.get("/{incident_id}/log", response_model=LogLines)
def get_log_lines(
    incident_id: uuid.UUID,
    start: int = Query(1, ge=1),
    end: int | None = Query(None, ge=1),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    incident = _get(db, incident_id, ctx)
    lines = incident.raw_log.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    end = min(end or start + 199, len(lines), start + 1999)
    return LogLines(start=start, end=end, total_lines=len(lines), lines=lines[start - 1 : end])


@router.get("/{incident_id}/original")
def download_original(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                      db: Session = Depends(get_db)):
    """The uploaded CSV, JSON or XML file exactly as received (text logs are stored unconverted)."""
    incident = _get(db, incident_id, ctx)
    if incident.original_upload is None:
        raise HTTPException(404, "This log was not converted; the log shown is the original.")
    return Response(incident.original_upload, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="original.{incident.source_format}"'})


@router.get("/{incident_id}/analyses", response_model=list[AnalysisOut])
def list_analyses(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                  db: Session = Depends(get_db)):
    _get(db, incident_id, ctx)
    rows = db.scalars(select(Analysis).where(Analysis.incident_id == incident_id).order_by(Analysis.created_at.desc()))
    return [AnalysisOut.model_validate(r) for r in rows]


@router.post("/{incident_id}/analyze", response_model=IncidentDetail, status_code=202)
def reanalyze(incident_id: uuid.UUID, background: BackgroundTasks,
              ctx: AuthContext = Depends(require(Perm.INCIDENTS_ANALYZE)), db: Session = Depends(get_db)):
    incident = _get(db, incident_id, ctx)
    if incident.status == "analyzing":
        raise HTTPException(409, "An analysis is already running for this incident.")
    if not get_settings().analysis_enabled:
        raise HTTPException(503, "Claude analysis is disabled (CROSSSIGHT_ANALYSIS_ENABLED=false).")
    _require_budget(db, ctx)
    schedule_analysis(db, background, incident, ctx)
    audit.record(db, ctx, "incident.analyze", target_type="incident", target_id=incident.id)
    db.commit()
    return _detail(db, incident)


@router.post("/{incident_id}/analyses/{analysis_id}/feedback", response_model=IncidentDetail, status_code=201)
def give_feedback(incident_id: uuid.UUID, analysis_id: uuid.UUID, body: FeedbackIn, background: BackgroundTasks,
                  ctx: AuthContext = Depends(require(Perm.INCIDENTS_RESOLVE)), db: Session = Depends(get_db)):
    """Record whether an analysis' root cause and fix held up. A rejection (wrong, partly right,
    not helpful) can start a new investigation that is given every rejected attempt and the
    engineer's reasons; each attempt stays in the incident's history."""
    incident = _get(db, incident_id, ctx)
    analysis = db.get(Analysis, analysis_id)
    if analysis is None or analysis.incident_id != incident.id:
        raise HTTPException(404, "Analysis not found.")
    if analysis.status != "succeeded":
        raise HTTPException(409, "Only a completed analysis can be given feedback.")
    settings = get_settings()
    wants_rerun = body.reinvestigate and body.verdict in REJECTING_VERDICTS
    if wants_rerun:
        if not ctx.can(Perm.INCIDENTS_ANALYZE):
            raise HTTPException(403, "You can record feedback, but your role cannot start a new investigation.")
        if not settings.analysis_enabled:
            raise HTTPException(503, "Claude analysis is disabled (CROSSSIGHT_ANALYSIS_ENABLED=false).")
        if incident.status == "analyzing":
            raise HTTPException(409, "An analysis is already running for this incident.")
        _require_budget(db, ctx)
        if reinvestigations_used(db, incident.id) >= settings.feedback_max_reinvestigations:
            raise HTTPException(
                429,
                f"This incident has had {settings.feedback_max_reinvestigations} re-investigations from feedback, the limit "
                "(CROSSSIGHT_FEEDBACK_MAX_REINVESTIGATIONS). Save the feedback without re-investigating, or record the real cause.",
            )
    fb = record_feedback(db, incident=incident, analysis=analysis, verdict=body.verdict, reason=body.reason,
                         tried=body.tried, reinvestigate=wants_rerun, user_id=ctx.user.id, user_email=ctx.user.email)
    audit.record(db, ctx, "incident.feedback", target_type="incident", target_id=incident.id,
                 details={"analysis_id": str(analysis.id), "attempt": analysis.attempt, "verdict": body.verdict,
                          "reinvestigate": wants_rerun})
    if wants_rerun:
        job = jobs.enqueue_analysis(db, incident, user_id=ctx.user.id, feedback_id=fb.id)
        background.add_task(jobs.run_now, job.id)
    db.commit()
    db.refresh(incident)
    return _detail(db, incident)


MAX_MAPPING_EXPORT_BYTES = mapping_store.MAX_EXPORT_BYTES


def _design(incident: Incident, not_stored: str | None = None) -> MappingDesignOut:
    return MappingDesignOut(
        definition=mapping_design.summary(incident),
        findings=[f.to_dict() for f in mapping_design.findings_for(incident, incident.events)],
        migration=[f.to_dict() for f in mapping_design.migration_for(incident, incident.events)],
        not_stored=not_stored,
    )


@router.get("/{incident_id}/mapping-design", response_model=MappingDesignOut)
def get_mapping_design(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                       db: Session = Depends(get_db)):
    """Deterministic datatype / precision / length findings from the log and, when uploaded, the
    mapping definition. No Claude call."""
    return _design(_get(db, incident_id, ctx))


@router.post("/{incident_id}/mapping-definition", response_model=MappingDesignOut, status_code=201)
async def upload_mapping_definition(
    incident_id: uuid.UUID,
    file: UploadFile = File(...),
    mapping: str | None = Form(None),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_CREATE)),
    db: Session = Depends(get_db),
):
    """Attach a PowerCenter mapping export (XML). The mapping named by `mapping`, else the
    incident's mapping from the log, else the first mapping in the file is used. The file is also kept as a mapping version; when that is
    not possible the checks still run and `not_stored` says why."""
    incident = _get(db, incident_id, ctx)
    data = await file.read(MAX_MAPPING_EXPORT_BYTES + 1)
    if len(data) > MAX_MAPPING_EXPORT_BYTES:
        raise HTTPException(413, "The export is larger than 20 MB. Export only the failing mapping and its workflow.")
    try:
        root = read_root(data)
        md = parse_export(data, mapping or incident.mapping, root)
    except MappingParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    incident.mapping_version_id, not_stored, stored = None, None, None
    try:
        versions = mapping_store.store(db, ctx.tenant_id, data, root, filename=file.filename,
                                       user_id=ctx.user.id, user_email=ctx.user.email)
        stored = next(s for s in versions if (s["asset"].repository, s["asset"].folder, s["asset"].name)
                      == (md.repository, md.folder, md.name))
        incident.mapping_version_id = stored["version"].id
    except (mapping_store.NotStored, MappingParseError) as exc:
        not_stored = str(exc)
    incident.mapping_definition = md.to_dict()
    incident.mapping_definition_filename = (file.filename or "mapping.xml")[:300]
    audit.record(db, ctx, "incident.mapping_definition", target_type="incident", target_id=incident.id,
                 details={"filename": file.filename, "mapping": md.name, "stored_version": stored["version"].version_no if stored else None})
    db.commit()
    db.refresh(incident)
    return _design(incident, not_stored)


@router.delete("/{incident_id}/mapping-definition", response_model=MappingDesignOut)
def delete_mapping_definition(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_CREATE)),
                              db: Session = Depends(get_db)):
    incident = _get(db, incident_id, ctx)
    incident.mapping_definition = None
    incident.mapping_definition_filename = None
    incident.mapping_version_id = None  # the stored version itself stays
    audit.record(db, ctx, "incident.mapping_definition_removed", target_type="incident", target_id=incident.id)
    db.commit()
    db.refresh(incident)
    return _design(incident)


@router.get("/{incident_id}/rca")
def get_rca(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)), db: Session = Depends(get_db)):
    """Evidence, inference and validation kept apart (app/services/rca.py). No Claude call; for
    failures CrossSight has a rule for, it also works before or without an investigation."""
    return rca.build(db, _get(db, incident_id, ctx))


@router.post("/{incident_id}/validations", status_code=201)
def record_validation(incident_id: uuid.UUID, body: ValidationIn, ctx: AuthContext = Depends(require(Perm.INCIDENTS_RESOLVE)),
                      db: Session = Depends(get_db)):
    """Record what an engineer found when running one of the checks listed in the RCA."""
    incident = _get(db, incident_id, ctx)
    if incident.status == "analyzing":
        raise HTTPException(409, "An analysis is running and may change the checks. Record the result when it has finished.")
    row = rca.record_validation(db, incident, check_key=body.check_key, outcome=body.outcome, finding=body.finding,
                                user_id=ctx.user.id, user_email=ctx.user.email)
    if row is None:
        raise HTTPException(404, "That check is not part of this incident's current investigation. Reload the page.")
    audit.record(db, ctx, "incident.validation", target_type="incident", target_id=incident.id,
                 details={"check": row.check_text[:300], "outcome": row.outcome})
    db.commit()
    return rca.build(db, incident)


@router.post("/{incident_id}/resolution", status_code=201)
def record_resolution(incident_id: uuid.UUID, body: ResolutionIn, ctx: AuthContext = Depends(require(Perm.INCIDENTS_RESOLVE)),
                      db: Session = Depends(get_db)):
    """Record the actual cause and fix next to what CrossSight suggested. Resolves the incident
    unless the fix did not work, in which case the incident stays (or goes back to) open."""
    incident = _get(db, incident_id, ctx)
    if incident.status == "analyzing":
        raise HTTPException(409, "An analysis is running. Record the resolution when it has finished.")
    row = rca.record_resolution(db, incident, **body.model_dump(), user_id=ctx.user.id, user_email=ctx.user.email)
    audit.record(db, ctx, "incident.resolution", target_type="incident", target_id=incident.id,
                 details={"cause_verified": row.cause_verified, "cause_match": row.cause_match, "solution_match": row.solution_match,
                          "outcome": row.outcome, "minutes_to_resolve": row.minutes_to_resolve})
    db.commit()
    return rca.build(db, incident)


@router.post("/{incident_id}/resolve", response_model=IncidentDetail)
def resolve(incident_id: uuid.UUID, body: ResolveIn, ctx: AuthContext = Depends(require(Perm.INCIDENTS_RESOLVE)),
            db: Session = Depends(get_db)):
    incident = _get(db, incident_id, ctx)
    audit.record(db, ctx, "incident.resolve", target_type="incident", target_id=incident.id)
    incident = resolve_incident(db, incident, body.notes)
    return _detail(db, incident)


@router.delete("/{incident_id}", status_code=204)
def delete_incident(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_DELETE)),
                    db: Session = Depends(get_db)):
    incident = _get(db, incident_id, ctx)
    audit.record(db, ctx, "incident.delete", target_type="incident", target_id=incident.id,
                 details={"title": incident.title})
    db.delete(incident)
    db.commit()
