from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..connectors.iics import IICSClient, IICSError
from ..db import get_db
from ..models import Connector, Incident
from ..parsing.base import Platform
from ..schemas import ActivityOut, ConnectorIn, ConnectorOut, ImportIn, ImportResult
from ..services.incidents import analysis_task, create_incident

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


def _get(db: Session, connector_id: uuid.UUID) -> Connector:
    c = db.get(Connector, connector_id)
    if c is None:
        raise HTTPException(404, "Connector not found.")
    return c


def _client(c: Connector) -> IICSClient:
    if c.platform != "iics":
        raise HTTPException(422, f"Retrieval is not supported for platform {c.platform!r}.")
    try:
        return IICSClient.from_connector(c.config, c.secret_env)
    except IICSError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[ConnectorOut])
def list_connectors(db: Session = Depends(get_db)):
    return [ConnectorOut.model_validate(c) for c in db.scalars(select(Connector).order_by(Connector.name))]


@router.post("", response_model=ConnectorOut, status_code=201)
def create_connector(body: ConnectorIn, db: Session = Depends(get_db)):
    if db.scalar(select(Connector).where(Connector.name == body.name)):
        raise HTTPException(409, "A connector with this name already exists.")
    c = Connector(
        name=body.name,
        platform=body.platform,
        config={"login_url": body.login_url.rstrip("/"), "username": body.username},
        secret_env=body.secret_env,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return ConnectorOut.model_validate(c)


@router.delete("/{connector_id}", status_code=204)
def delete_connector(connector_id: uuid.UUID, db: Session = Depends(get_db)):
    c = _get(db, connector_id)
    for incident in db.scalars(select(Incident).where(Incident.connector_id == c.id)):
        incident.connector_id = None
    db.delete(c)
    db.commit()


@router.post("/{connector_id}/test")
def test_connector(connector_id: uuid.UUID, db: Session = Depends(get_db)):
    client = _client(_get(db, connector_id))
    try:
        with client:
            return {"ok": True, "server_url": client.server_url}
    except Exception as exc:  # IICSError and network errors
        return {"ok": False, "error": str(exc)}


@router.get("/{connector_id}/activity", response_model=list[ActivityOut])
def list_failed_jobs(
    connector_id: uuid.UUID,
    row_limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    failed_only: bool = True,
    db: Session = Depends(get_db),
):
    c = _get(db, connector_id)
    try:
        with _client(c) as client:
            entries = client.list_activity(row_limit=row_limit, offset=offset, failed_only=failed_only)
    except IICSError as exc:
        raise HTTPException(502, str(exc)) from exc
    imported = {
        ref: iid
        for ref, iid in db.execute(
            select(Incident.external_ref, Incident.id).where(
                Incident.connector_id == c.id, Incident.external_ref.in_([e.id for e in entries])
            )
        ).all()
    }
    return [
        ActivityOut(
            id=e.id,
            object_name=e.object_name,
            task_type=e.task_type,
            run_id=e.run_id,
            state=e.state,
            start_time_utc=e.start_time_utc,
            end_time_utc=e.end_time_utc,
            error_msg=e.error_msg,
            imported_incident_id=imported.get(e.id),
        )
        for e in entries
    ]


@router.post("/{connector_id}/import", response_model=list[ImportResult])
def import_jobs(connector_id: uuid.UUID, body: ImportIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    c = _get(db, connector_id)
    results: list[ImportResult] = []
    try:
        client = _client(c).__enter__()
    except IICSError as exc:
        raise HTTPException(502, str(exc)) from exc
    try:
        for log_id in body.log_ids:
            existing = db.scalar(
                select(Incident.id).where(Incident.connector_id == c.id, Incident.external_ref == log_id)
            )
            if existing:
                results.append(ImportResult(log_id=log_id, incident_id=existing, status="already_imported"))
                continue
            try:
                entry = client.get_activity(log_id)
                text = client.get_session_log(log_id)
                if not text.strip():
                    # Some job types have no session log; the activity entry's errorMsg is the evidence.
                    text = entry.error_msg or ""
                if not text.strip():
                    raise IICSError("The job has neither a session log nor an error message.")
                incident = create_incident(
                    db,
                    text=text,
                    platform=Platform.IICS,
                    source="iics_api",
                    filename=f"{entry.object_name or log_id}.log",
                    metadata={
                        "task": entry.object_name,
                        "run_id": entry.run_id or "",
                        "occurred_at": entry.start_time_utc or "",
                        "iics_activity_error": entry.error_msg or "",
                        "iics_task_type": entry.task_type or "",
                    },
                    connector_id=c.id,
                    external_ref=log_id,
                )
                if body.analyze and get_settings().analysis_enabled:
                    incident.status = "analyzing"
                    db.commit()
                    background.add_task(analysis_task, incident.id)
                results.append(ImportResult(log_id=log_id, incident_id=incident.id, status="imported"))
            except IICSError as exc:
                results.append(ImportResult(log_id=log_id, incident_id=None, status="failed", error=str(exc)))
    finally:
        client.__exit__(None, None, None)
    return results
