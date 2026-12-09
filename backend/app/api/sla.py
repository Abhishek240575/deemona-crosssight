"""SLA & Business Impact. Configuration is per tenant and audited; every status and metric is
computed deterministically in app/services/sla.py. Claude is used only to explain impact."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..analysis.analyzer import AnalysisError
from ..config import get_settings
from ..db import get_db
from ..models import AIUsageEvent, Incident, PipelineSLA
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import impact, sla

router = APIRouter(prefix="/api/sla", tags=["sla"])


class EscalationRule(BaseModel):
    trigger: Literal["minutes_after_failure", "minutes_before_deadline", "on_breach"]
    minutes: int = Field(0, ge=0, le=10080)
    notify: str = Field(min_length=1, max_length=300)


class PolicyIn(BaseModel):
    platform: Literal["powercenter", "iics"]
    pipeline_name: str = Field(min_length=1, max_length=300)
    criticality: Literal["critical", "high", "medium", "low"] = "medium"
    timezone: str = "UTC"
    window_start: str | None = None
    window_end: str | None = None
    deadline: str
    at_risk_minutes: int = Field(60, ge=0, le=1440)
    business_owner: str = Field("", max_length=200)
    business_owner_email: EmailStr | None = None
    business_service: str = Field("", max_length=500)
    escalation_rules: list[EscalationRule] = Field(default_factory=list, max_length=10)
    enabled: bool = True

    @field_validator("pipeline_name", "business_owner", "business_service")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("window_start", "window_end", "deadline")
    @classmethod
    def _hhmm(cls, v: str | None) -> str | None:
        if v == "":
            return None
        if not sla.valid_hhmm(v):
            raise ValueError("Use 24-hour HH:MM, for example 06:30.")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        if not sla.valid_timezone(v):
            raise ValueError("Unknown time zone. Use an IANA name such as Asia/Kolkata or Europe/London.")
        return v

    @model_validator(mode="after")
    def _window(self) -> PolicyIn:
        if self.window_end and not self.window_start:
            raise ValueError("Set the window start when a window end is set.")
        return self


def _out(s: PipelineSLA) -> dict:
    return {**sla.Policy.of(s).public(), "enabled": s.enabled, "created_at": s.created_at, "updated_at": s.updated_at}


def _get_policy(db: Session, ctx: AuthContext, policy_id: uuid.UUID) -> PipelineSLA:
    s = db.get(PipelineSLA, policy_id)
    if s is None or s.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "SLA not found.")
    return s


@router.get("/policies")
def list_policies(ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)), db: Session = Depends(get_db)):
    rows = db.scalars(select(PipelineSLA).where(PipelineSLA.tenant_id == ctx.tenant_id)
                      .order_by(PipelineSLA.platform, PipelineSLA.pipeline_name))
    return [_out(s) for s in rows]


@router.post("/policies", status_code=201)
def create_policy(body: PolicyIn, ctx: AuthContext = Depends(require(Perm.SLA_MANAGE)), db: Session = Depends(get_db)):
    s = PipelineSLA(tenant_id=ctx.tenant_id, created_by_user_id=ctx.user.id, **body.model_dump())
    db.add(s)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This pipeline already has an SLA.") from None
    audit.record(db, ctx, "sla.create", target_type="pipeline_sla", target_id=s.id,
                 details={"pipeline": s.pipeline_name, "platform": s.platform, "criticality": s.criticality,
                          "deadline": s.deadline, "timezone": s.timezone})
    db.commit()
    return _out(s)


@router.put("/policies/{policy_id}")
def update_policy(policy_id: uuid.UUID, body: PolicyIn, ctx: AuthContext = Depends(require(Perm.SLA_MANAGE)),
                  db: Session = Depends(get_db)):
    s = _get_policy(db, ctx, policy_id)
    before = sla.Policy.of(s).public() | {"enabled": s.enabled}
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This pipeline already has an SLA.") from None
    after = sla.Policy.of(s).public() | {"enabled": s.enabled}
    changed = {k: {"from": before[k], "to": after[k]} for k in after if before.get(k) != after[k] and k != "id"}
    audit.record(db, ctx, "sla.update", target_type="pipeline_sla", target_id=s.id,
                 details={"pipeline": s.pipeline_name, "changes": changed})
    db.commit()
    return _out(s)


@router.delete("/policies/{policy_id}", status_code=204)
def delete_policy(policy_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.SLA_MANAGE)), db: Session = Depends(get_db)):
    s = _get_policy(db, ctx, policy_id)
    audit.record(db, ctx, "sla.delete", target_type="pipeline_sla", target_id=s.id,
                 details={"pipeline": s.pipeline_name, "platform": s.platform})
    db.delete(s)
    db.commit()


@router.get("/summary")
def summary(days: int = Query(30, ge=1, le=365), ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
            db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    return sla.summary(db, ctx.tenant_id, now - timedelta(days=days), now, now) | {"days": days}


def _incident(db: Session, ctx: AuthContext, incident_id: uuid.UUID) -> Incident:
    i = db.get(Incident, incident_id)
    if i is None or i.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Incident not found.")
    return i


@router.get("/incidents/{incident_id}")
def incident_sla(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
                 db: Session = Depends(get_db)):
    i = _incident(db, ctx, incident_id)
    return sla.evaluate_incident(db, ctx.tenant_id, i.id) | {"impact_explanation": i.impact_explanation}


class TimelineIn(BaseModel):
    """Set or clear (null) the recorded failure and recovery times. Omitted fields are unchanged."""

    failed_at: datetime | None = None
    recovered_at: datetime | None = None

    @field_validator("failed_at", "recovered_at")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("Include a time zone offset, for example 2026-12-09T06:30:00+05:30.")
        return v.astimezone(timezone.utc) if v else None


@router.put("/incidents/{incident_id}/timeline")
def set_timeline(incident_id: uuid.UUID, body: TimelineIn, ctx: AuthContext = Depends(require(Perm.INCIDENTS_RESOLVE)),
                 db: Session = Depends(get_db)):
    i = _incident(db, ctx, incident_id)
    now = datetime.now(timezone.utc)
    new = {f: getattr(body, f) if f in body.model_fields_set else getattr(i, f) for f in ("failed_at", "recovered_at")}
    for f, v in new.items():
        if v is not None and v > now + timedelta(minutes=5):
            raise HTTPException(422, f"{f.replace('_', ' ')} cannot be in the future.")
    if new["failed_at"] and new["recovered_at"] and new["recovered_at"] < new["failed_at"]:
        raise HTTPException(422, "Recovery cannot be before the failure.")
    changes = {}
    for f, v in new.items():
        if getattr(i, f) != v:
            changes[f] = {"from": getattr(i, f).isoformat() if getattr(i, f) else None, "to": v.isoformat() if v else None}
            setattr(i, f, v)
    if changes:
        audit.record(db, ctx, "incident.timeline_update", target_type="incident", target_id=i.id, details=changes)
    db.commit()
    return sla.evaluate_incident(db, ctx.tenant_id, i.id) | {"impact_explanation": i.impact_explanation}


@router.post("/incidents/{incident_id}/explain")
def explain_impact(incident_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.INCIDENTS_ANALYZE)),
                   db: Session = Depends(get_db)):
    """One Claude call, on request. Recorded in the AI usage ledger with purpose impact_explanation."""
    if not get_settings().analysis_enabled:
        raise HTTPException(503, "AI analysis is turned off on this server.")
    i = _incident(db, ctx, incident_id)
    evaluation = sla.evaluate_incident(db, ctx.tenant_id, i.id)
    facts = impact.facts_for(i, evaluation)
    try:
        result, model, tin, tout = impact.explain(facts)
    except AnalysisError as exc:
        db.add(AIUsageEvent(tenant_id=ctx.tenant_id, incident_id=i.id, user_id=ctx.user.id, purpose="impact_explanation",
                            model=get_settings().claude_model, status="failed"))
        audit.record(db, ctx, "sla.impact_explained", target_type="incident", target_id=i.id, outcome="failure",
                     details={"error": str(exc)})
        db.commit()
        raise HTTPException(502, str(exc)) from exc
    db.add(AIUsageEvent(tenant_id=ctx.tenant_id, incident_id=i.id, user_id=ctx.user.id, purpose="impact_explanation",
                        model=model, status="succeeded", input_tokens=tin, output_tokens=tout))
    i.impact_explanation = {**result.model_dump(), "model": model, "generated_at": datetime.now(timezone.utc).isoformat(),
                            "facts": {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in facts.items()
                                      if k in ("sla_status", "deadline", "minutes_late", "criticality")}}
    audit.record(db, ctx, "sla.impact_explained", target_type="incident", target_id=i.id, details={"model": model})
    db.commit()
    return evaluation | {"impact_explanation": i.impact_explanation}
