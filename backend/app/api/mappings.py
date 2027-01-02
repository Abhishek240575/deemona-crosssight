"""Mapping exports: upload, browse, download the unchanged original. No Claude call."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..mapping.powercenter_xml import MappingParseError, read_root
from ..models import Incident, MappingAsset, MappingFile, MappingVersion
from ..security import audit
from ..security.crypto import EncryptionUnavailable
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import mapping_store

router = APIRouter(prefix="/api/v1/mappings", tags=["mappings"])


class VersionOut(BaseModel):
    id: uuid.UUID
    version_no: int
    origin: str
    filename: str
    sha256: str
    size_bytes: int
    details: dict[str, Any]
    created_by_email: str | None
    created_at: datetime


class AssetOut(BaseModel):
    id: uuid.UUID
    platform: str
    repository: str
    folder: str
    name: str
    versions: int
    latest: VersionOut


class AssetList(BaseModel):
    items: list[AssetOut]
    total: int
    storage_used_bytes: int
    storage_limit_bytes: int


class LinkedIncident(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    version_no: int
    created_at: datetime


class AssetDetail(BaseModel):
    id: uuid.UUID
    platform: str
    repository: str
    folder: str
    name: str
    versions: list[VersionOut]
    incidents: list[LinkedIncident]


class UploadedMapping(BaseModel):
    asset_id: uuid.UUID
    version_id: uuid.UUID
    name: str
    folder: str
    version_no: int
    created: bool


class UploadOut(BaseModel):
    sha256: str
    mappings: list[UploadedMapping]


def _version(v: MappingVersion, f: MappingFile) -> VersionOut:
    return VersionOut(id=v.id, version_no=v.version_no, origin=v.origin, filename=f.filename, sha256=f.sha256, size_bytes=f.size_bytes,
                      details=v.details, created_by_email=v.created_by_email, created_at=v.created_at)


@router.post("", response_model=UploadOut, status_code=201)
def upload(file: UploadFile = File(...), ctx: AuthContext = Depends(require(Perm.MAPPINGS_UPLOAD)), db: Session = Depends(get_db)):
    """Store a PowerCenter export (XML). Every mapping in it gets a version. A plain function, so
    reading a large file does not hold up other requests."""
    data = file.file.read(mapping_store.MAX_EXPORT_BYTES + 1)
    if len(data) > mapping_store.MAX_EXPORT_BYTES:
        raise HTTPException(413, "The export is larger than 20 MB. Export fewer mappings at a time.")
    try:
        stored = mapping_store.store(db, ctx.tenant_id, data, read_root(data), filename=file.filename,
                                     user_id=ctx.user.id, user_email=ctx.user.email)
    except MappingParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    except mapping_store.NotStored as exc:
        raise HTTPException(507, str(exc)) from exc
    sha = db.get(MappingFile, stored[0]["version"].file_id).sha256
    for s in stored:
        if s["created"]:
            audit.record(db, ctx, "mapping.version_stored", target_type="mapping", target_id=s["asset"].id,
                         details={"mapping": s["asset"].name, "version": s["version"].version_no, "sha256": sha})
    db.commit()
    return UploadOut(sha256=sha, mappings=[
        UploadedMapping(asset_id=s["asset"].id, version_id=s["version"].id, name=s["asset"].name, folder=s["asset"].folder,
                        version_no=s["version"].version_no, created=s["created"]) for s in stored])


@router.get("", response_model=AssetList)
def list_mappings(q: str = Query("", max_length=200), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    newest = (select(MappingVersion.asset_id, func.max(MappingVersion.version_no).label("no"), func.count().label("n"))
              .where(MappingVersion.tenant_id == ctx.tenant_id).group_by(MappingVersion.asset_id).subquery())
    where = [MappingAsset.tenant_id == ctx.tenant_id]
    if q.strip():
        where.append(MappingAsset.name.icontains(q.strip(), autoescape=True) | MappingAsset.folder.icontains(q.strip(), autoescape=True))
    rows = db.execute(
        select(MappingAsset, MappingVersion, MappingFile, newest.c.n)
        .join(newest, newest.c.asset_id == MappingAsset.id)
        .join(MappingVersion, (MappingVersion.asset_id == MappingAsset.id) & (MappingVersion.version_no == newest.c.no))
        .join(MappingFile, MappingFile.id == MappingVersion.file_id)
        .where(*where).order_by(MappingVersion.created_at.desc(), MappingAsset.name, MappingAsset.id).limit(limit).offset(offset)
    ).all()
    return AssetList(
        items=[AssetOut(id=a.id, platform=a.platform, repository=a.repository, folder=a.folder, name=a.name, versions=n, latest=_version(v, f))
               for a, v, f, n in rows],
        total=db.scalar(select(func.count()).select_from(MappingAsset).where(*where)) or 0,
        storage_used_bytes=mapping_store.storage_used(db, ctx.tenant_id),
        storage_limit_bytes=get_settings().mapping_storage_mb_per_tenant * 1024 * 1024,
    )


@router.get("/{asset_id}", response_model=AssetDetail)
def get_mapping(asset_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    a = db.scalar(select(MappingAsset).where(MappingAsset.id == asset_id, MappingAsset.tenant_id == ctx.tenant_id))
    if a is None:
        raise HTTPException(404, "Mapping not found.")
    versions = db.execute(select(MappingVersion, MappingFile).join(MappingFile, MappingFile.id == MappingVersion.file_id)
                          .where(MappingVersion.asset_id == a.id).order_by(MappingVersion.version_no.desc())).all()
    incidents = db.execute(
        select(Incident.id, Incident.title, Incident.status, Incident.created_at, MappingVersion.version_no)
        .join(MappingVersion, MappingVersion.id == Incident.mapping_version_id)
        .where(MappingVersion.asset_id == a.id, Incident.tenant_id == ctx.tenant_id).order_by(Incident.created_at.desc()).limit(50)).all()
    return AssetDetail(id=a.id, platform=a.platform, repository=a.repository, folder=a.folder, name=a.name,
                       versions=[_version(v, f) for v, f in versions],
                       incidents=[LinkedIncident(id=i.id, title=i.title, status=i.status, created_at=i.created_at, version_no=i.version_no)
                                  for i in incidents])


@router.get("/versions/{version_id}/original")
def download_original(version_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """The export exactly as uploaded. Its SHA-256 is checked before anything is sent."""
    row = db.execute(select(MappingVersion, MappingFile, MappingAsset).join(MappingFile, MappingFile.id == MappingVersion.file_id)
                     .join(MappingAsset, MappingAsset.id == MappingVersion.asset_id)
                     .where(MappingVersion.id == version_id, MappingVersion.tenant_id == ctx.tenant_id)).first()
    if row is None:
        raise HTTPException(404, "Mapping version not found.")
    v, f, a = row
    try:
        data = mapping_store.read_original(f)
    except EncryptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except mapping_store.Damaged as exc:
        raise HTTPException(500, "The stored file does not match its SHA-256, so it was not sent. Restore the database from a backup.") from exc
    audit.record(db, ctx, "mapping.downloaded", target_type="mapping", target_id=a.id,
                 details={"mapping": a.name, "version": v.version_no, "sha256": f.sha256})
    db.commit()
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", a.name)[:100]
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}_v{v.version_no}.xml"', "X-Content-SHA256": f.sha256})
