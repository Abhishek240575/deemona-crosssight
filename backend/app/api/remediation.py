"""Remediation API. Proposing, approving, executing and verifying actions are separate, permissioned
and audited steps; see app/services/remediation.py for the lifecycle and the allowed actions."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..models import Incident, RemediationAction, RemediationSettings
from ..security import audit
from ..security.crypto import EncryptionUnavailable, encrypt
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import remediation as svc
from ..services import webhooks

router = APIRouter(prefix="/api/remediation", tags=["remediation"])
CHANNELS = ("support", "escalation", "ticket")


# --- settings ---------------------------------------------------------------------------------------

def _settings_out(cfg: RemediationSettings | None) -> dict[str, Any]:
    return {"webhook_format": cfg.webhook_format if cfg else "generic",
            "notify_auto_investigations": bool(cfg and cfg.notify_auto_investigations),
            "notify_repeats": bool(cfg and cfg.notify_repeats),
            **{f"{c}_webhook_set": bool(cfg and getattr(cfg, f"{c}_webhook_ciphertext")) for c in CHANNELS}}


class SettingsIn(BaseModel):
    webhook_format: Literal["slack", "teams", "generic"] = "generic"
    # None keeps the stored URL, "" removes it.
    support_webhook_url: str | None = Field(None, max_length=2000)
    escalation_webhook_url: str | None = Field(None, max_length=2000)
    ticket_webhook_url: str | None = Field(None, max_length=2000)
    # None keeps the stored value.
    notify_auto_investigations: bool | None = None
    notify_repeats: bool | None = None


@router.get("/settings")
def get_settings_(ctx: AuthContext = Depends(require(Perm.REMEDIATION_SETTINGS)), db: Session = Depends(get_db)):
    return _settings_out(db.get(RemediationSettings, ctx.tenant_id))


@router.put("/settings")
def put_settings(body: SettingsIn, ctx: AuthContext = Depends(require(Perm.REMEDIATION_SETTINGS)),
                 db: Session = Depends(get_db)):
    cfg = db.get(RemediationSettings, ctx.tenant_id)
    if cfg is None:
        cfg = RemediationSettings(tenant_id=ctx.tenant_id)
        db.add(cfg)
    changes: dict[str, str] = {}
    if cfg.webhook_format != body.webhook_format:
        changes["webhook_format"] = body.webhook_format
    cfg.webhook_format = body.webhook_format
    for flag in ("notify_auto_investigations", "notify_repeats"):
        value = getattr(body, flag)
        if value is not None and bool(getattr(cfg, flag)) != value:
            setattr(cfg, flag, value)
            changes[flag] = "on" if value else "off"
    for c in CHANNELS:
        url = getattr(body, f"{c}_webhook_url")
        if url is None:
            continue
        if url == "":
            setattr(cfg, f"{c}_webhook_ciphertext", None)
            changes[f"{c}_webhook"] = "removed"
            continue
        try:
            setattr(cfg, f"{c}_webhook_ciphertext", encrypt(webhooks.check_url(url)))
        except webhooks.WebhookError as exc:
            raise HTTPException(422, f"{c.capitalize()} webhook: {exc}") from exc
        except EncryptionUnavailable as exc:
            raise HTTPException(422, str(exc)) from exc
        changes[f"{c}_webhook"] = "set"
    audit.record(db, ctx, "remediation.settings", target_type="tenant", target_id=ctx.tenant_id, details=changes)
    db.commit()
    return _settings_out(cfg)


@router.post("/settings/test")
def test_settings(channel: Literal["support", "escalation", "ticket"], ctx: AuthContext = Depends(require(Perm.REMEDIATION_SETTINGS)),
                  db: Session = Depends(get_db)):
    cfg = db.get(RemediationSettings, ctx.tenant_id)
    url = svc._hook(cfg, channel)
    if not url:
        raise HTTPException(404, f"No {channel} webhook is configured.")
    try:
        r = webhooks.post(url, webhooks.payload(cfg.webhook_format, "[CrossSight] Test message",
                                                [f"This {channel} webhook works. Sent by {ctx.user.email}."], None, {"test": True}))
        ok, err = True, None
    except webhooks.WebhookError as exc:
        r, ok, err = {}, False, str(exc)
    audit.record(db, ctx, "remediation.settings_test", target_type="tenant", target_id=ctx.tenant_id,
                 outcome="success" if ok else "failure", details={"channel": channel, "error": err})
    db.commit()
    return {"ok": ok, "error": err, **r}


# --- actions ----------------------------------------------------------------------------------------

def _incident(db: Session, ctx: AuthContext, incident_id: uuid.UUID) -> Incident:
    i = db.get(Incident, incident_id)
    if i is None or i.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Incident not found.")
    return i


def _action(db: Session, ctx: AuthContext, action_id: uuid.UUID) -> RemediationAction:
    a = db.get(RemediationAction, action_id)
    if a is None or a.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Action not found.")
    return a


def _out(a: RemediationAction, title: str | None = None) -> dict[str, Any]:
    return {
        "id": str(a.id), "incident_id": str(a.incident_id), "incident_title": title, "action_type": a.action_type,
        "label": svc.LABELS.get(a.action_type, a.action_type), "params": a.params, "reason": a.reason, "source": a.source,
        "status": a.status, "requested_by": a.requested_by_email, "decided_by": a.decided_by_email, "decided_at": a.decided_at,
        "decision_note": a.decision_note, "attempts": a.attempts, "executed_at": a.executed_at, "result": a.result,
        "error": a.error, "verified_at": a.verified_at, "verification": a.verification,
        "ticket": f"CS-{a.ticket_number}" if a.ticket_number else None, "created_at": a.created_at,
        "requires_second_person": a.action_type == "retry_job",
        "events": [{"kind": e.kind, "actor": e.actor_email, "details": e.details, "at": e.created_at} for e in a.events],
    }


@router.get("/incidents/{incident_id}/recommendations")
def recommendations(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                    db: Session = Depends(get_db)):
    i = _incident(db, ctx, incident_id)
    return {"items": svc.recommendations(db, i),
            "note": "Suggestions come from fixed rules (SLA escalations, severity, failure category, what the IICS API "
                    "supports). The investigation's remediation steps are advice for people and are never executed."}


@router.get("/actions")
def list_actions(status: str | None = None, incident_id: uuid.UUID | None = None, limit: int = Query(100, ge=1, le=500),
                 ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)), db: Session = Depends(get_db)):
    q = (select(RemediationAction, Incident.title).join(Incident, Incident.id == RemediationAction.incident_id)
         .where(RemediationAction.tenant_id == ctx.tenant_id).options(selectinload(RemediationAction.events))
         .order_by(RemediationAction.created_at.desc()).limit(limit))
    if status:
        q = q.where(RemediationAction.status.in_(status.split(",")))
    if incident_id:
        q = q.where(RemediationAction.incident_id == incident_id)
    counts = dict(db.execute(select(RemediationAction.status, func.count()).where(RemediationAction.tenant_id == ctx.tenant_id)
                             .group_by(RemediationAction.status)).all())
    return {"items": [_out(a, t) for a, t in db.execute(q).all()], "counts": counts}


class ProposeIn(BaseModel):
    incident_id: uuid.UUID
    action_type: Literal["notify_support", "create_ticket", "escalate", "verify_configuration", "retry_job"]
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field("", max_length=2000)
    source: Literal["recommendation", "manual"] = "manual"


@router.post("/actions", status_code=201)
def propose(body: ProposeIn, ctx: AuthContext = Depends(require(Perm.REMEDIATION_PROPOSE)), db: Session = Depends(get_db)):
    i = _incident(db, ctx, body.incident_id)
    a = svc.propose(db, ctx, i, body.action_type, body.params, body.reason, body.source)
    db.commit()
    return _out(a, i.title)


class NoteIn(BaseModel):
    note: str = Field("", max_length=2000)


class VerifyIn(BaseModel):
    outcome: Literal["passed", "failed"] | None = None
    note: str = Field("", max_length=2000)


@router.post("/actions/{action_id}/approve")
def approve(action_id: uuid.UUID, body: NoteIn, ctx: AuthContext = Depends(require(Perm.REMEDIATION_APPROVE)),
            db: Session = Depends(get_db)):
    return _out(svc.approve(db, ctx, _action(db, ctx, action_id), body.note))


@router.post("/actions/{action_id}/reject")
def reject(action_id: uuid.UUID, body: NoteIn, ctx: AuthContext = Depends(require(Perm.REMEDIATION_APPROVE)),
           db: Session = Depends(get_db)):
    return _out(svc.reject(db, ctx, _action(db, ctx, action_id), body.note))


@router.post("/actions/{action_id}/cancel")
def cancel(action_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.REMEDIATION_PROPOSE)), db: Session = Depends(get_db)):
    a = _action(db, ctx, action_id)
    if a.requested_by_user_id != ctx.user.id and not ctx.can(Perm.REMEDIATION_APPROVE):
        raise HTTPException(403, "Only the person who proposed it or an approver can cancel this action.")
    return _out(svc.cancel(db, ctx, a))


@router.post("/actions/{action_id}/rerun")
def rerun(action_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.REMEDIATION_APPROVE)), db: Session = Depends(get_db)):
    return _out(svc.rerun(db, ctx, _action(db, ctx, action_id)))


@router.post("/actions/{action_id}/verify")
def verify(action_id: uuid.UUID, body: VerifyIn, ctx: AuthContext = Depends(require(Perm.REMEDIATION_PROPOSE)),
           db: Session = Depends(get_db)):
    return _out(svc.verify(db, ctx, _action(db, ctx, action_id), body.outcome, body.note))
