"""Reads stored mapping versions into the canonical model and keeps the result searchable.

Small files are read when they are uploaded or first opened. Larger ones, and versions read by an
older reader, are picked up by the background worker. The original file is never touched."""

from __future__ import annotations

import logging
from dataclasses import asdict, fields
from typing import Any

from sqlalchemy import delete, func, insert, or_, select
from sqlalchemy.orm import Session

from ..mapping import model
from ..mapping.adapters.powercenter import MappingNotFound, PowerCenterAdapter
from ..mapping.repair.verify import all_findings
from ..mapping.lossless import Document, LosslessError
from ..mapping.powercenter_xml import MappingParseError, read_elements
from ..models import (MappingAnalysis, MappingAsset, MappingDependency, MappingFile, MappingLink, MappingParameter, MappingPort,
                      MappingTransformation, MappingVersion, utcnow)
from ..security.crypto import EncryptionUnavailable
from ..security.redact import redact
from . import mapping_store

log = logging.getLogger(__name__)

READER_VERSION = 2  # raise it when the reader or the checks change, so stored versions are read again
READ_NOW_BYTES = 2 * 1024 * 1024
_CHILDREN = (MappingPort, MappingTransformation, MappingLink, MappingParameter, MappingDependency)


def _clean(value: Any) -> Any:
    """Remove secrets from text written inside expressions, queries and settings."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _save(db: Session, v: MappingVersion, m: model.Mapping) -> None:
    own = {"tenant_id": v.tenant_id, "version_id": v.id}
    if m.transformations:
        rows = [{**own, **_clean({k: x for k, x in asdict(t).items() if k != "ports"})} for t in m.transformations]
        ids = db.scalars(insert(MappingTransformation).returning(MappingTransformation.id, sort_by_parameter_order=True), rows).all()
        ports = [{**own, "transformation_id": i, **_clean(asdict(p))} for i, t in zip(ids, m.transformations, strict=True) for p in t.ports]
        if ports:
            db.execute(insert(MappingPort), ports)
    for table, items in ((MappingLink, m.links), (MappingParameter, m.parameters), (MappingDependency, m.dependencies)):
        if items:
            db.execute(insert(table), [{**own, **_clean(asdict(i))} for i in items])


def _stale():
    return or_(MappingAnalysis.version_id.is_(None), MappingAnalysis.reader_version < READER_VERSION)


def read_file(db: Session, file: MappingFile) -> None:
    """Read every version held in `file` that is not read yet, and commit. A file that can't be read is
    recorded as failed with the reason, so it is not tried for ever."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(file.id), 0))))
    todo = db.execute(select(MappingVersion, MappingAsset).join(MappingAsset, MappingAsset.id == MappingVersion.asset_id)
                      .outerjoin(MappingAnalysis, MappingAnalysis.version_id == MappingVersion.id)
                      .where(MappingVersion.file_id == file.id, _stale())).all()
    if not todo:
        db.commit()
        return
    adapter, problem = None, None
    try:
        data = mapping_store.read_original(file)
        doc = Document(data)
        doc.check_against(data, read_elements(data))
        adapter = PowerCenterAdapter(doc)
    except (LosslessError, MappingParseError) as exc:
        problem = str(exc)
    except (EncryptionUnavailable, mapping_store.Damaged):
        problem = "The stored file can't be opened. Downloading it shows the reason."
    for v, a in todo:
        m, error = None, problem
        if adapter is not None:
            try:
                m = adapter.mapping(a.repository, a.folder, a.name)
            except MappingNotFound as exc:
                error = str(exc)
            except Exception:  # noqa: BLE001 - one odd mapping must not stop the others, or the worker
                log.exception("Reading mapping version %s failed", v.id)
                error = "CrossSight could not read this mapping. The original file is unaffected."
        for table in _CHILDREN:
            db.execute(delete(table).where(table.version_id == v.id))
        db.execute(delete(MappingAnalysis).where(MappingAnalysis.version_id == v.id))
        db.add(MappingAnalysis(
            version_id=v.id, tenant_id=v.tenant_id, reader_version=READER_VERSION, status="ready" if m else "failed", error=error,
            settings=_clean(m.settings) if m else {}, not_modelled=m.not_modelled if m else {},
            findings=_clean([f.to_dict() for f in all_findings(m)]) if m else [], analysed_at=utcnow()))
        if m:
            _save(db, v, m)
    db.commit()


def read_now(db: Session, version: MappingVersion) -> MappingAnalysis | None:
    """The current analysis, reading the file first when it is small. None: the worker will read it."""
    a = db.get(MappingAnalysis, version.id)
    if a is None or a.reader_version < READER_VERSION:
        file = db.get(MappingFile, version.file_id)
        if file.size_bytes > READ_NOW_BYTES:
            return None
        read_file(db, file)
        a = db.get(MappingAnalysis, version.id, populate_existing=True)
    return a


def run_one(db: Session) -> bool:
    """Background worker: read one file that has unread versions."""
    file = db.scalar(select(MappingFile).join(MappingVersion, MappingVersion.file_id == MappingFile.id)
                     .outerjoin(MappingAnalysis, MappingAnalysis.version_id == MappingVersion.id)
                     .where(_stale()).order_by(MappingFile.created_at).limit(1))
    if file is None:
        return False
    read_file(db, file)
    return True


def _as(cls, row, **extra):
    return cls(**{f.name: getattr(row, f.name) for f in fields(cls) if f.name not in extra}, **extra)


def load(db: Session, v: MappingVersion, a: MappingAsset, analysis: MappingAnalysis) -> model.Mapping:
    """The canonical model of a version, from the tables."""
    def rows(table):
        return db.scalars(select(table).where(table.version_id == v.id).order_by(table.id)).all()

    ports: dict[int, list[model.Port]] = {}
    for p in rows(MappingPort):
        ports.setdefault(p.transformation_id, []).append(_as(model.Port, p))
    return model.Mapping(
        name=a.name, platform=a.platform, folder=a.folder, repository=a.repository,
        transformations=[_as(model.Transformation, t, ports=ports.get(t.id, []), rules=[model.Rule(**r) for r in t.rules])
                         for t in rows(MappingTransformation)],
        links=[_as(model.Link, x) for x in rows(MappingLink)], parameters=[_as(model.Parameter, x) for x in rows(MappingParameter)],
        dependencies=[_as(model.Dependency, x) for x in rows(MappingDependency)],
        settings=analysis.settings, not_modelled=analysis.not_modelled)


def versions_using(name: str):
    """Ids of versions that depend on something called `name`, in any letter case."""
    return (select(MappingDependency.version_id)
            .where(func.md5(func.lower(MappingDependency.name)) == func.md5(func.lower(name)), func.lower(MappingDependency.name) == func.lower(name)))


