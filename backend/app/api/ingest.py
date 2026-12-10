"""Automatic ingestion API.

ETL servers (token auth, no user):
  POST /api/ingest/v1/logs           push a failure log (multipart: `file` or `text`, plus metadata)
  GET  /api/ingest/v1/logs/{job_id}  status of one pushed log

People (sign-in auth):
  GET  /api/ingestion/summary        counts by status and this month's automatic-analysis budget
  GET  /api/ingestion/jobs           pushed logs, newest first
  POST /api/ingestion/jobs/{id}/retry
  GET/POST /api/ingestion/tokens     list / create ingestion tokens (token shown once)
  POST /api/ingestion/tokens/{id}/revoke
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import PurePath
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Incident, IngestionJob, IngestionToken
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.ingest_tokens import IngestContext, display_prefix, hash_token, ingest_context, new_token
from ..security.rbac import Perm
from ..services import ingest_notify, ingestion
from .incidents import decode_log

router = APIRouter(tags=["ingestion"])

ALLOWED_SUFFIXES = {"", ".log", ".txt", ".out", ".err", ".trc"}
_KEY = re.compile(r"^[A-Za-z0-9._:/@=+-]{1,200}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


# --- schemas -----------------------------------------------------------------------------------------

class IngestResult(BaseModel):
    ingestion_id: uuid.UUID
    incident_id: uuid.UUID | None
    status: str
    status_label: str
    status_detail: str | None
    duplicate: bool
    duplicate_of_incident_id: uuid.UUID | None
    incident_url: str | None


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    token_id: uuid.UUID | None
    token_name: str | None = None
    incident_title: str | None = None
    filename: str | None
    size_bytes: int
    source_metadata: dict[str, Any]
    incident_id: uuid.UUID | None
    duplicate_of_incident_id: uuid.UUID | None
    status: str
    status_label: str = ""
    status_detail: str | None
    notified_at: datetime | None = None
    notify_error: str | None = None
    attempts: int
    next_attempt_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class JobList(BaseModel):
    items: list[JobOut]
    total: int


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class IngestTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    token_prefix: str
    created_by_email: str | None
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    revoked_by_email: str | None


class IngestTokenCreated(IngestTokenOut):
    token: str  # shown once


# --- helpers -----------------------------------------------------------------------------------------

def _clean(value: str | None, name: str, max_len: int = 300) -> str:
    v = _CTRL.sub(" ", (value or "")).strip()
    if len(v) > max_len:
        raise HTTPException(422, f"{name} is longer than {max_len} characters.")
    return v


def _incident_url(incident_id: uuid.UUID | None) -> str | None:
    base = get_settings().ui_url
    return f"{base}/incidents/{incident_id}" if incident_id and base else None


def _result(job: IngestionJob, duplicate: bool) -> IngestResult:
    return IngestResult(
        ingestion_id=job.id, incident_id=job.incident_id, status=job.status,
        status_label=ingestion.STATUS_LABELS.get(job.status, job.status), status_detail=job.status_detail,
        duplicate=duplicate, duplicate_of_incident_id=job.duplicate_of_incident_id, incident_url=_incident_url(job.incident_id),
    )


def _job_out(job: IngestionJob, token_names: dict[uuid.UUID, str]) -> JobOut:
    out = JobOut.model_validate(job)
    out.status_label = ingestion.STATUS_LABELS.get(job.status, job.status)
    out.token_name = token_names.get(job.token_id) if job.token_id else None
    return out


# --- ETL servers -------------------------------------------------------------------------------------

@router.post("/api/ingest/v1/logs", response_model=IngestResult, status_code=202)
async def push_log(
    response: Response,
    background: BackgroundTasks,
    file: UploadFile | None = File(None),
    text: str | None = Form(None),
    platform: str | None = Form(None),
    environment: str | None = Form(None),
    workflow: str | None = Form(None),
    session: str | None = Form(None),
    folder: str | None = Form(None),
    task: str | None = Form(None),
    mapping: str | None = Form(None),
    run_id: str | None = Form(None),
    occurred_at: str | None = Form(None),
    idempotency_key: str | None = Form(None),
    idempotency_header: str | None = Header(None, alias="Idempotency-Key"),
    ctx: IngestContext = Depends(ingest_context),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    limit = settings.ingest_max_bytes
    if (file is None) == (text is None):
        raise HTTPException(422, "Send the log either as a file field named 'file' or as a form field named 'text'.")
    filename = None
    if file is not None:
        filename = PurePath(file.filename or "").name[:300] or None
        if PurePath(filename or "").suffix.lower() not in ALLOWED_SUFFIXES:
            raise HTTPException(415, f"Only text logs are accepted ({', '.join(sorted(s for s in ALLOWED_SUFFIXES if s))} or no extension).")
        data = await file.read(limit + 1)
    else:
        data = (text or "").encode("utf-8")
    if len(data) > limit:
        raise HTTPException(413, f"The log is larger than {limit // (1024 * 1024)} MB. Send the head and tail of the log "
                                 "(the sender scripts do this automatically).")
    log_text = decode_log(data)  # 422 for empty or binary logs

    plat = _clean(platform, "platform", 20).lower()
    if plat in ("", "auto"):
        plat = ""
    elif plat not in ("powercenter", "iics"):
        raise HTTPException(422, "platform must be powercenter, iics or auto.")
    meta = {"platform": plat, "environment": _clean(environment, "environment", 60),
            "workflow": _clean(workflow, "workflow"), "session": _clean(session, "session"), "folder": _clean(folder, "folder"),
            "task": _clean(task, "task"), "mapping": _clean(mapping, "mapping"), "run_id": _clean(run_id, "run_id", 100),
            "occurred_at": _clean(occurred_at, "occurred_at", 64)}
    meta = {k: v for k, v in meta.items() if v}
    key = (idempotency_header or idempotency_key or "").strip() or None
    if key is not None and not _KEY.match(key):
        raise HTTPException(422, "Idempotency-Key must be 1-200 characters of letters, digits and ._:/@=+-")

    job, created = ingestion.accept(db, tenant_id=ctx.tenant_id, token_id=ctx.token.id, data=data, text=log_text,
                                    filename=filename, meta=meta, idempotency_key=key)
    actor = f"token:{ctx.token.name}"
    if created:
        audit.record_as(db, "ingest.log_received", tenant_id=ctx.tenant_id, actor=actor, request=ctx.request,
                        target_type="incident", target_id=job.incident_id,
                        details={"ingestion_id": str(job.id), "status": job.status, "bytes": job.size_bytes, **meta})
        db.commit()
        if job.status == "queued":
            background.add_task(ingestion.run_now, job.id)
        elif job.status == "duplicate_skipped":
            background.add_task(ingest_notify.notify_job, job.id)
    else:
        audit.record_as(db, "ingest.duplicate_delivery", tenant_id=ctx.tenant_id, actor=actor, request=ctx.request,
                        target_type="ingestion_job", target_id=job.id)
        db.commit()
        response.status_code = 200
    return _result(job, duplicate=not created)


@router.get("/api/ingest/v1/logs/{job_id}", response_model=IngestResult)
def push_status(job_id: uuid.UUID, ctx: IngestContext = Depends(ingest_context), db: Session = Depends(get_db)):
    job = db.get(IngestionJob, job_id)
    if job is None or job.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Ingestion not found.")
    return _result(job, duplicate=False)


# --- people ------------------------------------------------------------------------------------------

@router.get("/api/ingestion/summary")
def summary(ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)), db: Session = Depends(get_db)):
    rows = db.execute(select(IngestionJob.status, func.count()).where(IngestionJob.tenant_id == ctx.tenant_id)
                      .group_by(IngestionJob.status)).all()
    s = get_settings()
    return {"by_status": {status: n for status, n in rows}, "status_labels": ingestion.STATUS_LABELS,
            "budget": ingestion.budget(db, ctx.tenant_id), "max_bytes": s.ingest_max_bytes,
            "rate_per_minute": s.ingest_rate_per_minute, "dedupe_hours": s.ingest_dedupe_hours,
            "analysis_enabled": s.analysis_enabled}


@router.get("/api/ingestion/jobs", response_model=JobList)
def list_jobs(status: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
              ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)), db: Session = Depends(get_db)):
    stmt = select(IngestionJob).where(IngestionJob.tenant_id == ctx.tenant_id)
    if status:
        stmt = stmt.where(IngestionJob.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    jobs = db.scalars(stmt.order_by(IngestionJob.created_at.desc()).limit(limit).offset(offset)).all()
    names = dict(db.execute(select(IngestionToken.id, IngestionToken.name).where(IngestionToken.tenant_id == ctx.tenant_id)).all())
    ids = [j.incident_id for j in jobs if j.incident_id]
    titles = dict(db.execute(select(Incident.id, Incident.title).where(Incident.tenant_id == ctx.tenant_id, Incident.id.in_(ids))).all()) if ids else {}
    items = []
    for j in jobs:
        out = _job_out(j, names)
        out.incident_title = titles.get(j.incident_id)
        items.append(out)
    return JobList(items=items, total=total)


@router.post("/api/ingestion/jobs/{job_id}/retry", response_model=JobOut)
def retry_job(job_id: uuid.UUID, background: BackgroundTasks, ctx: AuthContext = Depends(require(Perm.INCIDENTS_ANALYZE)),
              db: Session = Depends(get_db)):
    job = db.get(IngestionJob, job_id)
    if job is None or job.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Ingestion not found.")
    if job.status not in ingestion.RETRYABLE or job.incident_id is None:
        raise HTTPException(409, f"This ingestion is {ingestion.STATUS_LABELS.get(job.status, job.status).lower()}; nothing to retry.")
    ingestion.retry(db, job)
    audit.record(db, ctx, "ingest.retry", target_type="ingestion_job", target_id=job.id)
    db.commit()
    background.add_task(ingestion.run_now, job.id)
    return _job_out(job, {})


@router.get("/api/ingestion/tokens", response_model=list[IngestTokenOut])
def list_tokens(ctx: AuthContext = Depends(require(Perm.INGESTION_MANAGE)), db: Session = Depends(get_db)):
    rows = db.scalars(select(IngestionToken).where(IngestionToken.tenant_id == ctx.tenant_id)
                      .order_by(IngestionToken.revoked_at.is_not(None), IngestionToken.created_at.desc()))
    return [IngestTokenOut.model_validate(r) for r in rows]


@router.post("/api/ingestion/tokens", response_model=IngestTokenCreated, status_code=201)
def create_token(body: TokenIn, ctx: AuthContext = Depends(require(Perm.INGESTION_MANAGE)), db: Session = Depends(get_db)):
    raw = new_token()
    row = IngestionToken(tenant_id=ctx.tenant_id, name=body.name.strip(), token_prefix=display_prefix(raw),
                         token_hash=hash_token(raw), created_by_user_id=ctx.user.id, created_by_email=ctx.user.email)
    db.add(row)
    db.flush()
    audit.record(db, ctx, "ingest.token_created", target_type="ingestion_token", target_id=row.id, details={"name": row.name})
    db.commit()
    return IngestTokenCreated(**IngestTokenOut.model_validate(row).model_dump(), token=raw)


@router.post("/api/ingestion/tokens/{token_id}/revoke", response_model=IngestTokenOut)
def revoke_token(token_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INGESTION_MANAGE)), db: Session = Depends(get_db)):
    row = db.get(IngestionToken, token_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Token not found.")
    if row.revoked_at is None:
        row.revoked_at = ingestion.now()
        row.revoked_by_email = ctx.user.email
        audit.record(db, ctx, "ingest.token_revoked", target_type="ingestion_token", target_id=row.id, details={"name": row.name})
        db.commit()
    return IngestTokenOut.model_validate(row)
