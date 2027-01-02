"""Runs and stores the validation levels of a proposed repair. What may be said about a repair is always
worked out from the stored results; nothing else can make a level "passed"."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..mapping.powercenter_xml import read_root
from ..mapping.validation import evidence
from ..mapping.validation.levels import LEVELS, VERSION, Level, overall, validate
from ..models import (MappingAsset, MappingFile, MappingRegressionCase, MappingRepairChange, MappingRepairJob, MappingTestRun, MappingValidationResult, MappingVersion)
from ..security.redact import redact
from . import mapping_index, mapping_store

GUIDE = {"V4": "Import the proposed file into a folder outside production, validate the mapping in Designer, export it again and upload that export here.",
         "V5": "After the import, run the session outside production and upload its complete session log here."}


class NotReady(Exception):
    """This can't be validated yet; the message says why."""


def _save(db: Session, r: MappingRepairJob, sha: str, level: Level, user: tuple[uuid.UUID | None, str | None], test_run_id: uuid.UUID | None = None) -> None:
    db.add(MappingValidationResult(tenant_id=r.tenant_id, repair_id=r.id, sha256=sha, level=level.level, status=level.status, summary=redact(level.summary),
                                   items=[{"kind": i["kind"], "text": redact(i["text"])} for i in level.items], validator_version=VERSION,
                                   test_run_id=test_run_id, created_by_user_id=user[0], created_by_email=user[1]))


def cases(db: Session, asset_id: uuid.UUID) -> list[MappingRegressionCase]:
    return list(db.scalars(select(MappingRegressionCase).where(MappingRegressionCase.asset_id == asset_id, MappingRegressionCase.archived_at.is_(None))
                           .order_by(MappingRegressionCase.created_at, MappingRegressionCase.id)))


def _versions(db: Session, r: MappingRepairJob) -> tuple[MappingVersion, MappingVersion, MappingAsset, str]:
    if r.status != "proposed" or r.proposed_version_id is None:
        raise NotReady("This repair has no proposed file, so there is nothing to validate.")
    original, proposed = db.get(MappingVersion, r.version_id), db.get(MappingVersion, r.proposed_version_id)
    return original, proposed, db.get(MappingAsset, proposed.asset_id), db.get(MappingFile, proposed.file_id).sha256


def run_static(db: Session, r: MappingRepairJob, user: tuple[uuid.UUID | None, str | None]) -> None:
    """V1, V2, V3 and regression, from the stored models. The caller commits."""
    original, proposed, asset, sha = _versions(db, r)
    models = []
    for v in (original, proposed):
        a = mapping_index.read_now(db, v)
        if a is None:
            raise NotReady("The proposed file is still being read. Try again in a minute.")
        if a.status != "ready":
            raise NotReady(f"A version of this mapping could not be read. {a.error or ''}".strip())
        models.append(mapping_index.load(db, v, asset, a))
    listed = {(c.transformation, c.field, c.name) for c in db.scalars(select(MappingRepairChange).where(MappingRepairChange.repair_id == r.id))}
    found = [{k: getattr(c, k) for k in ("name", "transformation", "port", "inputs", "expected_kind", "expected")} for c in cases(db, asset.id)]
    for level in validate(models[0], models[1], listed, found):
        _save(db, r, sha, level, user)


def add_evidence(db: Session, r: MappingRepairJob, kind: str, data: bytes, filename: str, environment: str, zone: ZoneInfo, decode,
                 user: tuple[uuid.UUID | None, str | None]) -> MappingTestRun:
    """Judge an uploaded export or session log and keep the result. The caller commits."""
    _, proposed, asset, sha = _versions(db, r)
    file_id = None
    if kind == "import":
        read_root(data)  # refuses entities and files that are not PowerCenter exports
        found = evidence.imported(data, mapping_store.read_original(db.get(MappingFile, proposed.file_id)), asset.name, r.completed_at, zone)
        file_id = mapping_store._file(db, r.tenant_id, data, filename, user[0]).id
    else:
        if latest(db, [r.id]).get(r.id, {}).get("V4") != "passed":
            raise NotReady("Record a successful import first. Without it, a log does not show that the proposed file was the one that ran.")
        found = evidence.ran(decode(data), asset.name, r.completed_at, zone)
    run = MappingTestRun(tenant_id=r.tenant_id, repair_id=r.id, kind=kind, environment=environment, filename=mapping_store.clean_filename(filename),
                         sha256=hashlib.sha256(data).hexdigest(), file_id=file_id, facts={k: redact(v) if isinstance(v, str) else v for k, v in found.facts.items()},
                         created_by_user_id=user[0], created_by_email=user[1])
    db.add(run)
    db.flush()
    _save(db, r, sha, found.level, user, run.id)
    return run


def _newest(db: Session, repair_ids: list[uuid.UUID]):
    """The newest result per repair and level."""
    t = MappingValidationResult
    return db.scalars(select(t).where(t.id.in_(select(func.max(t.id)).where(t.repair_id.in_(repair_ids)).group_by(t.repair_id, t.level))))


def latest(db: Session, repair_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, str]]:
    out: dict[uuid.UUID, dict[str, str]] = {}
    for x in _newest(db, repair_ids):
        out.setdefault(x.repair_id, {})[x.level] = x.status
    return out


def report(db: Session, r: MappingRepairJob) -> dict[str, Any]:
    """Every level with its newest stored result, or not_run."""
    rows = {x.level: x for x in _newest(db, [r.id])}
    runs = {x.id: x for x in db.scalars(select(MappingTestRun).where(MappingTestRun.repair_id == r.id).order_by(MappingTestRun.created_at))}
    levels = []
    for key, title in LEVELS.items():
        x = rows.get(key)
        run = runs.get(x.test_run_id) if x and x.test_run_id else None
        levels.append({"level": key, "title": title, "status": x.status if x else "not_run", "summary": x.summary if x else GUIDE.get(key, "This level has not run."),
                       "items": x.items if x else [], "at": x.created_at if x else None, "by": x.created_by_email if x else None,
                       "environment": run.environment if run else None, "evidence": run.filename if run else None, "evidence_sha256": run.sha256 if run else None})
    state, text = overall({k: x.status for k, x in rows.items()})
    return {"state": state, "summary": text, "levels": levels, "validator_version": VERSION,
            "history": [{"kind": x.kind, "environment": x.environment, "filename": x.filename, "sha256": x.sha256, "facts": x.facts, "at": x.created_at,
                         "by": x.created_by_email} for x in runs.values()]}
