"""Mapping exports: upload, browse, inspect, trace fields, download the unchanged original. No Claude call."""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..mapping.powercenter_xml import MappingParseError, read_root
from ..mapping.graph import Graph
from ..models import Incident, MappingAnalysis, MappingAsset, MappingFile, MappingVersion
from ..security import audit
from ..security.crypto import EncryptionUnavailable
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import mapping_index, mapping_store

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
    # Structural check results; null while the version has not been read.
    status: str | None = None
    errors: int | None = None
    warnings: int | None = None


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


class ModelOut(BaseModel):
    """The canonical model of one version. `status` is pending (not read yet), ready or failed."""

    version: VersionOut
    asset_id: uuid.UUID
    name: str
    folder: str
    repository: str
    platform: str
    status: str
    error: str | None = None
    transformations: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    parameters: list[dict[str, Any]] = []
    dependencies: list[dict[str, Any]] = []
    settings: dict[str, str] = {}
    not_modelled: dict[str, int] = {}
    findings: list[dict[str, Any]] = []


class TracedPort(BaseModel):
    transformation: str
    port: str
    certain: bool  # false: passes through something whose inside the export does not show


class LineageOut(BaseModel):
    upstream: list[TracedPort]
    downstream: list[TracedPort]


def _version(v: MappingVersion, f: MappingFile, a: MappingAnalysis | None = None) -> VersionOut:
    found = [x["severity"] for x in a.findings] if a and a.status == "ready" else None
    return VersionOut(
        id=v.id, version_no=v.version_no, origin=v.origin, filename=f.filename, sha256=f.sha256, size_bytes=f.size_bytes, details=v.details,
        created_by_email=v.created_by_email, created_at=v.created_at, status=a.status if a else None,
        errors=None if found is None else found.count("error"), warnings=None if found is None else found.count("warning"))


@router.post("", response_model=UploadOut, status_code=201)
@router.post("/import", response_model=UploadOut, status_code=201)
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
    mapping_index.read_now(db, stored[0]["version"])
    return UploadOut(sha256=sha, mappings=[
        UploadedMapping(asset_id=s["asset"].id, version_id=s["version"].id, name=s["asset"].name, folder=s["asset"].folder,
                        version_no=s["version"].version_no, created=s["created"]) for s in stored])


@router.get("", response_model=AssetList)
def list_mappings(q: str = Query("", max_length=200), uses: str = Query("", max_length=1000),
                  limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """`latest` is the newest uploaded version; proposed repairs are listed on the mapping itself.
    `uses`: only mappings whose latest version depends on that table, session, mapplet, connection..."""
    newest = (select(MappingVersion.asset_id, func.max(MappingVersion.version_no).label("no"), func.count().label("n"))
              .where(MappingVersion.tenant_id == ctx.tenant_id, MappingVersion.origin == "original").group_by(MappingVersion.asset_id).subquery())
    where = [MappingAsset.tenant_id == ctx.tenant_id]
    if q.strip():
        where.append(MappingAsset.name.icontains(q.strip(), autoescape=True) | MappingAsset.folder.icontains(q.strip(), autoescape=True))
    if uses.strip():
        where.append(MappingAsset.id.in_(
            select(MappingVersion.asset_id)
            .join(newest, (newest.c.asset_id == MappingVersion.asset_id) & (newest.c.no == MappingVersion.version_no))
            .where(MappingVersion.id.in_(mapping_index.versions_using(uses.strip())))))
    rows = db.execute(
        select(MappingAsset, MappingVersion, MappingFile, newest.c.n, MappingAnalysis)
        .join(newest, newest.c.asset_id == MappingAsset.id)
        .join(MappingVersion, (MappingVersion.asset_id == MappingAsset.id) & (MappingVersion.version_no == newest.c.no))
        .join(MappingFile, MappingFile.id == MappingVersion.file_id)
        .outerjoin(MappingAnalysis, MappingAnalysis.version_id == MappingVersion.id)
        .where(*where).order_by(MappingVersion.created_at.desc(), MappingAsset.name, MappingAsset.id).limit(limit).offset(offset)
    ).all()
    return AssetList(
        items=[AssetOut(id=a.id, platform=a.platform, repository=a.repository, folder=a.folder, name=a.name, versions=n, latest=_version(v, f, an))
               for a, v, f, n, an in rows],
        total=db.scalar(select(func.count()).select_from(MappingAsset).where(*where)) or 0,
        storage_used_bytes=mapping_store.storage_used(db, ctx.tenant_id),
        storage_limit_bytes=get_settings().mapping_storage_mb_per_tenant * 1024 * 1024,
    )


@router.get("/{asset_id}", response_model=AssetDetail)
def get_mapping(asset_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    a = db.scalar(select(MappingAsset).where(MappingAsset.id == asset_id, MappingAsset.tenant_id == ctx.tenant_id))
    if a is None:
        raise HTTPException(404, "Mapping not found.")
    versions = db.execute(select(MappingVersion, MappingFile, MappingAnalysis).join(MappingFile, MappingFile.id == MappingVersion.file_id)
                          .outerjoin(MappingAnalysis, MappingAnalysis.version_id == MappingVersion.id)
                          .where(MappingVersion.asset_id == a.id).order_by(MappingVersion.version_no.desc())).all()
    incidents = db.execute(
        select(Incident.id, Incident.title, Incident.status, Incident.created_at, MappingVersion.version_no)
        .join(MappingVersion, MappingVersion.id == Incident.mapping_version_id)
        .where(MappingVersion.asset_id == a.id, Incident.tenant_id == ctx.tenant_id).order_by(Incident.created_at.desc()).limit(50)).all()
    return AssetDetail(id=a.id, platform=a.platform, repository=a.repository, folder=a.folder, name=a.name,
                       versions=[_version(*row) for row in versions],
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
                    headers={"Content-Disposition": f'attachment; filename="{name}_v{v.version_no}{"_proposed" if v.origin == "proposed" else ""}.xml"', "X-Content-SHA256": f.sha256})


@router.get("/{asset_id}/versions", response_model=list[VersionOut])
def list_versions(asset_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    return get_mapping(asset_id, ctx, db).versions


def _read(version_id: uuid.UUID, ctx: AuthContext, db: Session) -> tuple[MappingVersion, MappingAsset, MappingAnalysis | None]:
    row = db.execute(select(MappingVersion, MappingAsset).join(MappingAsset, MappingAsset.id == MappingVersion.asset_id)
                     .where(MappingVersion.id == version_id, MappingVersion.tenant_id == ctx.tenant_id)).first()
    if row is None:
        raise HTTPException(404, "Mapping version not found.")
    return row[0], row[1], mapping_index.read_now(db, row[0])


@router.get("/versions/{version_id}/model", response_model=ModelOut)
def get_model(version_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """What is in the mapping, and what its structural checks found."""
    v, a, analysis = _read(version_id, ctx, db)
    out = ModelOut(version=_version(v, db.get(MappingFile, v.file_id), analysis), asset_id=a.id, name=a.name, folder=a.folder, repository=a.repository,
                   platform=a.platform, status=analysis.status if analysis else "pending", error=analysis.error if analysis else None)
    if analysis is not None and analysis.status == "ready":
        m = asdict(mapping_index.load(db, v, a, analysis))
        for k in ("transformations", "links", "parameters", "dependencies", "settings", "not_modelled"):
            setattr(out, k, m[k])
        out.findings = analysis.findings
    return out


@router.get("/versions/{version_id}/lineage", response_model=LineageOut)
def get_lineage(version_id: uuid.UUID, transformation: str = Query(max_length=1000), port: str = Query(max_length=1000),
                ctx: AuthContext = Depends(require(Perm.MAPPINGS_READ)), db: Session = Depends(get_db)):
    """Where a port's value comes from, and where it goes."""
    v, a, analysis = _read(version_id, ctx, db)
    if analysis is None or analysis.status != "ready":
        raise HTTPException(409, "This version has not been read yet.")
    m = mapping_index.load(db, v, a, analysis)
    t = m.transformation(transformation)
    if t is None or t.port(port) is None:
        raise HTTPException(404, "The mapping has no such port.")
    g = Graph(m)
    return LineageOut(upstream=g.trace(transformation, port, "upstream"), downstream=g.trace(transformation, port, "downstream"))
