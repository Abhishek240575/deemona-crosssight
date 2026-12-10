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
from ..schemas import ActivityOut, AutoImportIn, ConnectorCredentialIn, ConnectorIn, ConnectorOut, ImportIn, ImportResult
from ..security import audit
from ..security.crypto import EncryptionUnavailable, decrypt, encrypt
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import ingestion, iics_poller
from ..services.incidents import analysis_task, create_incident

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


def _get(db: Session, connector_id: uuid.UUID, ctx: AuthContext) -> Connector:
    c = db.get(Connector, connector_id)
    if c is None or c.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Connector not found.")
    return c


def _client(c: Connector) -> IICSClient:
    if c.platform != "iics":
        raise HTTPException(422, f"Retrieval is not supported for platform {c.platform!r}.")
    try:
        if c.secret_ciphertext:
            return IICSClient.from_connector(c.config, c.secret_env, password=decrypt(c.secret_ciphertext))
        return IICSClient.from_connector(c.config, c.secret_env)
    except (IICSError, EncryptionUnavailable) as exc:
        raise HTTPException(422, str(exc)) from exc


def _encrypt(password: str) -> str:
    try:
        return encrypt(password)
    except EncryptionUnavailable as exc:
        raise HTTPException(422, f"{exc} Until then, use an environment variable for the password.") from exc


@router.get("", response_model=list[ConnectorOut])
def list_connectors(ctx: AuthContext = Depends(require(Perm.CONNECTORS_READ)), db: Session = Depends(get_db)):
    rows = db.scalars(select(Connector).where(Connector.tenant_id == ctx.tenant_id).order_by(Connector.name))
    return [ConnectorOut.from_row(c) for c in rows]


@router.post("", response_model=ConnectorOut, status_code=201)
def create_connector(body: ConnectorIn, ctx: AuthContext = Depends(require(Perm.CONNECTORS_MANAGE)),
                     db: Session = Depends(get_db)):
    if db.scalar(select(Connector).where(Connector.tenant_id == ctx.tenant_id, Connector.name == body.name)):
        raise HTTPException(409, "A connector with this name already exists.")
    c = Connector(
        tenant_id=ctx.tenant_id,
        name=body.name,
        platform=body.platform,
        config={"login_url": body.login_url.rstrip("/"), "username": body.username},
        secret_env=body.secret_env,
        secret_ciphertext=_encrypt(body.password) if body.password else None,
    )
    db.add(c)
    db.flush()
    audit.record(db, ctx, "connector.create", target_type="connector", target_id=c.id,
                 details={"name": c.name, "login_url": c.config["login_url"], "username": body.username,
                          "credential_source": "encrypted" if body.password else "environment"})
    db.commit()
    db.refresh(c)
    return ConnectorOut.from_row(c)


@router.put("/{connector_id}/credential", response_model=ConnectorOut)
def set_credential(connector_id: uuid.UUID, body: ConnectorCredentialIn,
                   ctx: AuthContext = Depends(require(Perm.CONNECTORS_MANAGE)), db: Session = Depends(get_db)):
    """Store (or replace) the connector's password, encrypted. Takes precedence over secret_env."""
    c = _get(db, connector_id, ctx)
    c.secret_ciphertext = _encrypt(body.password)
    audit.record(db, ctx, "connector.credential_set", target_type="connector", target_id=c.id, details={"name": c.name})
    db.commit()
    return ConnectorOut.from_row(c)


@router.delete("/{connector_id}", status_code=204)
def delete_connector(connector_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.CONNECTORS_MANAGE)),
                     db: Session = Depends(get_db)):
    c = _get(db, connector_id, ctx)
    for incident in db.scalars(select(Incident).where(Incident.connector_id == c.id)):
        incident.connector_id = None
    audit.record(db, ctx, "connector.delete", target_type="connector", target_id=c.id, details={"name": c.name})
    db.delete(c)
    db.commit()


@router.post("/{connector_id}/test")
def test_connector(connector_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.CONNECTORS_USE)),
                   db: Session = Depends(get_db)):
    client = _client(_get(db, connector_id, ctx))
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
    ctx: AuthContext = Depends(require(Perm.CONNECTORS_USE)),
    db: Session = Depends(get_db),
):
    c = _get(db, connector_id, ctx)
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
def import_jobs(connector_id: uuid.UUID, body: ImportIn, background: BackgroundTasks,
                ctx: AuthContext = Depends(require(Perm.INCIDENTS_CREATE)), db: Session = Depends(get_db)):
    if not ctx.can(Perm.CONNECTORS_USE):
        raise HTTPException(403, "Your role does not allow this action.")
    c = _get(db, connector_id, ctx)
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
                        "failed_at_utc": entry.end_time_utc or "",
                        "iics_activity_error": entry.error_msg or "",
                        "iics_task_type": entry.task_type or "",
                        "iics_task_id": entry.object_id or "",
                    },
                    connector_id=c.id,
                    external_ref=log_id,
                    tenant_id=ctx.tenant_id,
                    created_by_user_id=ctx.user.id,
                )
                audit.record(db, ctx, "incident.create", target_type="incident", target_id=incident.id,
                             details={"source": "iics_api", "connector": c.name, "log_id": log_id})
                db.commit()
                if body.analyze and get_settings().analysis_enabled and ctx.can(Perm.INCIDENTS_ANALYZE):
                    incident.status = "analyzing"
                    db.commit()
                    background.add_task(analysis_task, incident.id)
                results.append(ImportResult(log_id=log_id, incident_id=incident.id, status="imported"))
            except IICSError as exc:
                results.append(ImportResult(log_id=log_id, incident_id=None, status="failed", error=str(exc)))
    finally:
        client.__exit__(None, None, None)
    return results


@router.put("/{connector_id}/auto-import", response_model=ConnectorOut)
def set_auto_import(connector_id: uuid.UUID, body: AutoImportIn, ctx: AuthContext = Depends(require(Perm.CONNECTORS_MANAGE)),
                    db: Session = Depends(get_db)):
    """Switch automatic import of failed runs on or off. Only runs that end after it is switched on
    are imported; each one is investigated automatically, within the tenant's monthly budget."""
    c = _get(db, connector_id, ctx)
    if c.platform != "iics":
        raise HTTPException(422, "Automatic import is available for IICS connectors only.")
    if body.enabled and not c.auto_import:
        c.auto_import_since = iics_poller.now()
        c.next_poll_at = iics_poller.now()
        c.last_poll_error = None
    c.auto_import = body.enabled
    c.poll_interval_minutes = body.interval_minutes
    audit.record(db, ctx, "connector.auto_import", target_type="connector", target_id=c.id,
                 details={"name": c.name, "enabled": body.enabled, "interval_minutes": body.interval_minutes})
    db.commit()
    return ConnectorOut.from_row(c)


@router.post("/{connector_id}/poll", response_model=ConnectorOut)
def poll_now(connector_id: uuid.UUID, background: BackgroundTasks, ctx: AuthContext = Depends(require(Perm.CONNECTORS_USE)),
             db: Session = Depends(get_db)):
    """Poll now instead of waiting for the next scheduled poll."""
    c = _get(db, connector_id, ctx)
    if not c.auto_import:
        raise HTTPException(409, "Switch on automatic import first.")
    iics_poller.poll_due(c.id, force=True)
    audit.record(db, ctx, "connector.poll_now", target_type="connector", target_id=c.id, details={"name": c.name})
    db.commit()
    db.refresh(c)
    background.add_task(ingestion.run_due, 20)
    return ConnectorOut.from_row(c)
