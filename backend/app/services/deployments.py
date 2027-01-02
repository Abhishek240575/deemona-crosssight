"""Approval and deployment of a repaired mapping, for PowerCenter.

CrossSight has no connection to PowerCenter: a person imports the approved file by hand. What is controlled
here is which file may be taken for which folder, who agreed to it, and what may be called a success: only
an export from that folder, made afterwards, that holds the approved mapping. Nothing is rolled back by itself;
a rollback is a deployment of the backup with an approval of its own."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..mapping.graph import Graph
from ..mapping.model import Mapping
from ..mapping.powercenter_xml import read_root
from ..mapping.validation import evidence
from ..mapping.validation.levels import LEVELS, overall
from ..models import (DeploymentApproval, DeploymentAudit, DeploymentJob, MappingAsset, MappingFile, MappingRepairChange, MappingRepairJob, MappingVersion, utcnow)
from ..security.redact import redact
from . import mapping_index, mapping_store, validation

OPEN = ("awaiting_approval", "approved", "released")
PRODUCTION = "production"


class Refused(Exception):
    """This step is not allowed now; the message says why."""


def event(db: Session, j: DeploymentJob, name: str, user: Any, **details: Any) -> None:
    db.add(DeploymentAudit(tenant_id=j.tenant_id, deployment_id=j.id, event=name, status=j.status, details=details, user_id=user.id, user_email=user.email))


def _changes(db: Session, repair_id: uuid.UUID) -> list[MappingRepairChange]:
    return list(db.scalars(select(MappingRepairChange).where(MappingRepairChange.repair_id == repair_id).order_by(MappingRepairChange.id)))


def risks(changes: list[MappingRepairChange], levels: dict[str, str]) -> list[str]:
    """Why a repair counts as high risk. Fixed rules, no judgement by Claude."""
    out = []
    if x := sorted({c.transformation for c in changes if c.field in ("port", "link", "transformation")}):
        out.append(f"The structure changes in {', '.join(x[:10])}: ports, links or transformations are put back or removed.")
    if x := sorted({f"{c.transformation} ({c.name})" for c in changes if c.field in ("property", "group_condition")}):
        out.append(f"A condition or setting changes that decides which rows pass or match: {', '.join(x[:10])}.")
    if any(c.basis == "general_knowledge" for c in changes):
        out.append("A change rests on general knowledge only, not on the mapping, the log or an engineer's answer.")
    if x := [LEVELS[k] for k, s in levels.items() if s == "incomplete"]:
        out.append(f"Not everything could be checked in: {', '.join(x)}.")
    return out


def impact(m: Mapping, changes: list[MappingRepairChange]) -> dict[str, Any]:
    """What the changed places lead to, as far as this export shows it."""
    graph, ts = Graph(m), {t.name: t for t in m.transformations}
    reached: set[tuple[str, str]] = set()
    for c in changes:
        t = ts.get(c.transformation)
        if t is None:
            continue
        # A condition decides about whole rows, so it reaches everything the transformation puts out.
        ports = [c.name] if c.field in ("expression", "default", "datatype", "precision", "scale", "port", "link") else [p.name for p in t.ports if p.is_output]
        for p in ports:
            reached |= {(x["transformation"], x["port"]) for x in graph.trace(t.name, p, "downstream")} if t.port(p) else set()
            reached.add((t.name, p))
    targets = sorted(f"{t}.{p}" for t, p in reached if t in ts and ts[t].kind == "target")
    used = {k: sorted({d.name for d in m.dependencies if d.kind == k}) for k in ("session", "workflow", "connection", "parameter_file")}
    return {"changed": sorted({c.transformation for c in changes}), "target_fields": targets[:300], **used,
            "note": "Worked out from this export only. Sessions, workflows and jobs that are not in it are not known here."}


def ready(kind: str, levels: dict[str, str]) -> str | None:
    """Why this repair can't go to that kind of environment yet, or None."""
    state, text = overall(levels)
    if state in ("failed", "not_run"):
        return f"{text} See the Validation Centre."
    if kind == PRODUCTION and state not in ("validated", "incomplete"):
        return f"{text} Production needs a successful import and test run outside production first."
    return None


def request(db: Session, r: MappingRepairJob, *, environment_kind: str, environment: str, repository: str, folder: str, comment: str, high_risk: bool, user: Any) -> DeploymentJob:
    """Ask for approval to bring a proposed repair into one folder. The caller commits."""
    if r.status != "proposed" or r.proposed_version_id is None:
        raise Refused("This repair has no proposed file, so there is nothing to deploy.")
    levels = validation.latest(db, [r.id]).get(r.id, {})
    if why := ready(environment_kind, levels):
        raise Refused(why)
    version = db.get(MappingVersion, r.proposed_version_id)
    asset = db.get(MappingAsset, version.asset_id)
    analysis = mapping_index.read_now(db, version)
    if analysis is None or analysis.status != "ready":
        raise Refused("The proposed file is still being read. Try again in a minute.")
    changes = _changes(db, r.id)
    found = risks(changes, levels) + (["The person who asked for it marked it as high risk."] if high_risk else [])
    return _add(db, DeploymentJob(
        tenant_id=r.tenant_id, kind="repair", repair_id=r.id, asset_id=asset.id, environment_kind=environment_kind, environment=environment, repository=repository,
        folder=folder, file_id=version.file_id, sha256=db.get(MappingFile, version.file_id).sha256, high_risk=bool(found), risks=found,
        approvals_needed=2 if found and environment_kind == PRODUCTION else 1, impact=impact(mapping_index.load(db, version, asset, analysis), changes),
        comment=comment, author_user_id=r.created_by_user_id), user)


def request_rollback(db: Session, parent: DeploymentJob, comment: str, user: Any) -> DeploymentJob:
    """Ask for approval to put back what the folder held before `parent`. The caller commits."""
    if parent.status not in ("succeeded", "failed"):
        raise Refused("Only a finished deployment can be rolled back. Record its result first.")
    if parent.backup_file_id is None:
        raise Refused("No backup was taken before this deployment, so there is nothing to put back.")
    return _add(db, DeploymentJob(
        tenant_id=parent.tenant_id, kind="rollback", repair_id=parent.repair_id, asset_id=parent.asset_id, rollback_of=parent.id, environment_kind=parent.environment_kind,
        environment=parent.environment, repository=parent.repository, folder=parent.folder, file_id=parent.backup_file_id,
        sha256=db.get(MappingFile, parent.backup_file_id).sha256, high_risk=False, risks=[], approvals_needed=1, impact=parent.impact, comment=comment), user)


def _add(db: Session, j: DeploymentJob, user: Any) -> DeploymentJob:
    # One at a time per mapping and folder, also when two people ask at once (a unique index holds it too).
    db.scalars(select(MappingAsset).where(MappingAsset.id == j.asset_id).with_for_update()).one()
    if db.scalar(select(DeploymentJob.id).where(DeploymentJob.asset_id == j.asset_id, DeploymentJob.repository == j.repository, DeploymentJob.folder == j.folder,
                                                DeploymentJob.status.in_(OPEN))):
        raise Refused("Another deployment of this mapping to this folder is still open. Finish or cancel it first.")
    j.status, j.requested_by_user_id, j.requested_by_email = "awaiting_approval", user.id, user.email
    db.add(j)
    db.flush()
    event(db, j, "requested", user, sha256=j.sha256, risks=j.risks)
    return j


def _artifact(db: Session, j: DeploymentJob) -> bytes:
    """The file of this deployment, checked against the hash that was asked for."""
    f = db.get(MappingFile, j.file_id)
    data = mapping_store.read_original(f)
    if f.sha256 != j.sha256:
        raise mapping_store.Damaged
    return data


def _still_good(db: Session, j: DeploymentJob, user: Any) -> None:
    """Withdraws the deployment for good when its file or its validation no longer holds."""
    why = None
    try:
        _artifact(db, j)
    except mapping_store.Damaged:
        why = "The stored file does not match the SHA-256 that was asked for."
    if why is None and j.kind == "repair":
        why = ready(j.environment_kind, validation.latest(db, [j.repair_id]).get(j.repair_id, {}))
    if why:
        j.status, j.status_reason, j.completed_at = "invalidated", why, utcnow()
        event(db, j, "invalidated", user, reason=why)
        db.commit()
        raise Refused(f"This deployment was withdrawn. {why} Ask for a new one once that is solved.")


def not_allowed(j: DeploymentJob, approvals: list[DeploymentApproval], user_id: uuid.UUID) -> str | None:
    """Why this person can't approve, or None."""
    if any(a.user_id == user_id for a in approvals):
        return "You have already decided on this deployment."
    if j.environment_kind == PRODUCTION and user_id == j.requested_by_user_id:
        return "You asked for this deployment, so someone else has to approve it."
    if j.environment_kind == PRODUCTION and user_id == j.author_user_id:
        return "You had this repair made, so someone else has to approve it for production."
    return None


def approvals(db: Session, deployment_id: uuid.UUID) -> list[DeploymentApproval]:
    return list(db.scalars(select(DeploymentApproval).where(DeploymentApproval.deployment_id == deployment_id).order_by(DeploymentApproval.id)))


def decide(db: Session, j: DeploymentJob, decision: str, sha256: str, comment: str, user: Any) -> None:
    """Approve or reject. `sha256` is the file the person looked at. The caller holds the row and commits."""
    if j.status != "awaiting_approval":
        raise Refused("This deployment is not waiting for a decision any more.")
    if sha256 != j.sha256:
        raise Refused("The SHA-256 you looked at is not the one of this deployment. Reload the page and check it again.")
    given = approvals(db, j.id)
    if decision == "approved":
        if why := not_allowed(j, given, user.id):
            raise Refused(why)
        _still_good(db, j, user)
    elif any(a.user_id == user.id for a in given):
        raise Refused("You have already decided on this deployment.")
    levels = validation.latest(db, [j.repair_id]).get(j.repair_id, {}) if j.kind == "repair" else {}
    db.add(DeploymentApproval(tenant_id=j.tenant_id, deployment_id=j.id, decision=decision, sha256=j.sha256, environment=j.environment, comment=comment,
                              validation=levels, user_id=user.id, user_email=user.email))
    db.flush()
    if decision == "rejected":
        j.status, j.status_reason, j.completed_at = "rejected", comment, utcnow()
    elif sum(a.decision == "approved" for a in given) + 1 >= j.approvals_needed:
        j.status, j.approved_at = "approved", utcnow()
    event(db, j, decision, user, sha256=j.sha256, comment=comment)


def release(db: Session, j: DeploymentJob, backup: bytes | None, filename: str, zone: ZoneInfo, user: Any) -> None:
    """Hand out the approved file, after a look at what the folder holds now. The caller holds the row and commits."""
    if j.status != "approved":
        raise Refused("Only an approved deployment can be started.")
    _still_good(db, j, user)
    facts: dict[str, Any] = {}
    if backup is None and j.environment_kind == PRODUCTION:
        raise evidence.NotEvidence("Upload an export of what production holds now. It is the backup for a rollback, and shows that nobody changed the mapping since.")
    if backup is not None:
        read_root(backup)
        asset = db.get(MappingAsset, j.asset_id)
        facts, off = evidence.current(backup, asset.name, (j.repository, j.folder), _expected_now(db, j), j.approved_at, zone)
        if off and j.environment_kind == PRODUCTION:
            raise evidence.NotEvidence(f"Production does not hold what was expected. It differs in {', '.join(off[:10])}. Importing now would overwrite someone's change. "
                                       "Cancel this deployment and repair the current version.")
        facts = {**facts, "differs_in": off[:50]}
        j.backup_file_id = mapping_store._file(db, j.tenant_id, backup, filename, user.id).id
        db.flush()
    j.status, j.released_at = "released", utcnow()
    event(db, j, "released", user, sha256=j.sha256, backup_sha256=db.get(MappingFile, j.backup_file_id).sha256 if j.backup_file_id else None, **facts)


def _expected_now(db: Session, j: DeploymentJob) -> bytes | None:
    """What the folder should hold before the import: the original of the repair, or what the deployment to undo brought in."""
    if j.kind == "repair":
        return mapping_store.read_original(db.get(MappingFile, db.get(MappingVersion, db.get(MappingRepairJob, j.repair_id).version_id).file_id))
    parent = db.get(DeploymentJob, j.rollback_of)
    return mapping_store.read_original(db.get(MappingFile, parent.file_id)) if parent.status == "succeeded" else None


def record_export(db: Session, j: DeploymentJob, data: bytes, filename: str, zone: ZoneInfo, user: Any) -> None:
    """The only way to a success: an export of the folder, made after the file was handed out. The caller holds the row and commits."""
    if j.status != "released":
        raise Refused("Start the deployment first." if j.status in ("awaiting_approval", "approved") else "This deployment is already finished.")
    read_root(data)
    asset = db.get(MappingAsset, j.asset_id)
    found = evidence.imported(data, _artifact(db, j), asset.name, j.released_at, zone, (j.repository, j.folder), "the deployment was started")
    j.result_file_id = mapping_store._file(db, j.tenant_id, data, filename, user.id).id
    j.result = {"filename": mapping_store.clean_filename(filename), "facts": {k: redact(v) for k, v in found.facts.items()}}
    db.flush()
    j.status, j.completed_at = "succeeded" if found.level.status == "passed" else "failed", utcnow()
    j.status_reason = redact(found.level.summary if j.status == "succeeded" else found.level.items[0]["text"])
    event(db, j, "import_confirmed" if j.status == "succeeded" else "import_failed", user, sha256=db.get(MappingFile, j.result_file_id).sha256, **j.result["facts"])


def record_failure(db: Session, j: DeploymentJob, reason: str, user: Any) -> None:
    """PowerCenter refused the import, or the import was not done. Needs no evidence. The caller holds the row and commits."""
    if j.status != "released":
        raise Refused("Only a started deployment can be recorded as failed.")
    j.status, j.status_reason, j.completed_at = "failed", reason, utcnow()
    event(db, j, "import_failed", user, reason=reason)


def record_run(db: Session, j: DeploymentJob, text: str, filename: str, sha256: str, zone: ZoneInfo, user: Any) -> None:
    """The log of a run after the import. The newest one counts. The caller holds the row and commits."""
    if j.status != "succeeded":
        raise Refused("Confirm the import first. Without it, a log does not show that the new mapping was the one that ran.")
    found = evidence.ran(text, db.get(MappingAsset, j.asset_id).name, j.released_at, zone, "the deployment was started")
    j.execution = {"status": found.level.status, "summary": redact(found.level.summary), "items": [{"kind": i["kind"], "text": redact(i["text"])} for i in found.level.items],
                   "filename": mapping_store.clean_filename(filename), "sha256": sha256, "at": utcnow().isoformat(), "by": user.email}
    event(db, j, "run_recorded", user, status=found.level.status, sha256=sha256)


def cancel(db: Session, j: DeploymentJob, reason: str, user: Any) -> None:
    if j.status not in ("awaiting_approval", "approved"):
        raise Refused("The file was already handed out. Record what happened with it instead." if j.status == "released" else "This deployment is already finished.")
    j.status, j.status_reason, j.completed_at = "cancelled", reason, utcnow()
    event(db, j, "cancelled", user, reason=reason)


def rollback_plan(db: Session, j: DeploymentJob) -> dict[str, Any]:
    """How to get back to what the folder held before. Only a plan: nothing is done."""
    name = db.get(MappingAsset, j.asset_id).name
    backup = db.get(MappingFile, j.backup_file_id) if j.backup_file_id else None
    where = f"folder {j.folder} of repository {j.repository}"
    if backup is None:
        why = ("No backup was taken before this deployment." if j.status in ("released", "succeeded", "failed") else "Nothing was imported with this deployment, so there is nothing to undo.")
        return {"available": False, "why": why, "backup_sha256": None, "backup_filename": None, "deployed_sha256": j.sha256, "steps": []}
    steps = [f"Ask for the rollback here. It needs an approval of its own{' by someone other than the person who asks' if j.environment_kind == PRODUCTION else ''}.",
             f"Export {name} from {where} again. CrossSight compares it with what was deployed, so that a later change by someone else is not lost.",
             f"Download the backup from the approved rollback and check its SHA-256: {backup.sha256}.",
             f"Import it into {where} with the Repository Manager, and choose Replace for {name}. Choose Reuse for other objects in the file unless they were changed too.",
             f"Validate {name} in Designer, refresh the sessions that use it, and save.",
             f"Export {name} again and upload that export. The rollback counts as done only when it equals the backup.",
             "Run the session and check the rows. Rows that were loaded after the deployment are not undone by this."]
    return {"available": True, "why": "", "backup_sha256": backup.sha256, "backup_filename": backup.filename, "deployed_sha256": j.sha256, "steps": steps}
