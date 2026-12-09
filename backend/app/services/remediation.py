"""Remediation: recommendation, human approval, execution, audit and post-action verification.

Only these action types exist. Each has a fixed, validated parameter schema; none can carry SQL,
shell commands or configuration changes, and none is produced by the language model.

  notify_support         post a message to the tenant's support webhook (Slack, Teams or generic)
  create_ticket          open a CrossSight ticket (CS-<n>) and post it to the ticket webhook if one is set
  escalate               raise the incident's escalation level and notify the escalation webhook
  verify_configuration   assign a configuration checklist; a person records whether it passed
  retry_job              re-run the failed IICS task through POST /api/v2/job (IICS task types
                         DMASK, DRS, DSS, MTT, PCS, WORKFLOW only; PowerCenter has no REST API for it)

Lifecycle:  proposed -> approved -> executing -> verified | executed | failed
            proposed -> rejected | cancelled
            executed -> verified | verification_failed   (post-action verification)
            failed   -> executing (re-run after a new explicit request, at most MAX_ATTEMPTS)
Every action needs approval by a user with remediation:approve. retry_job, the only action that
touches a production system, must be approved by someone other than the person who proposed it."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..connectors.iics import RETRYABLE_TASK_TYPES, IICSClient, IICSError
from ..models import Analysis, Connector, Incident, RemediationAction, RemediationEvent, RemediationSettings
from ..security import audit
from ..security.crypto import EncryptionUnavailable, decrypt
from . import sla as sla_service
from . import webhooks

MAX_ATTEMPTS = 3
ACTIVE = {"proposed", "executing", "executed"}
TRANSIENT = {"database_connectivity", "network", "timeout", "agent_or_service_unavailable", "resource_exhaustion"}
CONFIG_CATEGORIES = {"authentication", "permission", "configuration_or_parameter", "database_connectivity",
                     "file_not_found", "schema_mismatch", "network"}

LABELS = {
    "notify_support": "Notify the support team",
    "create_ticket": "Create an incident ticket",
    "escalate": "Escalate the incident",
    "verify_configuration": "Verify the configuration",
    "retry_job": "Retry the failed IICS task",
}


class _P(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotifyParams(_P):
    message: str = Field("", max_length=2000)


class TicketParams(_P):
    summary: str = Field(min_length=1, max_length=300)
    priority: Literal["P1", "P2", "P3", "P4"] = "P3"


class EscalateParams(_P):
    level: int = Field(1, ge=1, le=5)
    contact: str = Field("", max_length=300)
    message: str = Field("", max_length=2000)


class VerifyConfigParams(_P):
    checks: list[str] = Field(min_length=1, max_length=20)


class RetryParams(_P):
    connector_id: uuid.UUID
    task_id: str = Field(min_length=1, max_length=100)
    task_type: str = Field(min_length=1, max_length=20)


PARAMS: dict[str, type[_P]] = {
    "notify_support": NotifyParams, "create_ticket": TicketParams, "escalate": EscalateParams,
    "verify_configuration": VerifyConfigParams, "retry_job": RetryParams,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _event(action: RemediationAction, kind: str, actor: str | None, **details: Any) -> None:
    action.events.append(RemediationEvent(kind=kind, actor_email=actor, details=details))


def settings_for(db: Session, tenant_id: uuid.UUID) -> RemediationSettings | None:
    return db.get(RemediationSettings, tenant_id)


def _hook(cfg: RemediationSettings | None, which: str) -> str | None:
    if cfg is None:
        return None
    ct = getattr(cfg, f"{which}_webhook_ciphertext")
    if not ct:
        return None
    try:
        return decrypt(ct)
    except EncryptionUnavailable:
        return None


# --- validation -------------------------------------------------------------------------------------

def _retry_target(db: Session, incident: Incident) -> tuple[RetryParams | None, str | None]:
    """The retry parameters for an incident, taken from what the IICS connector imported, or why
    retry is not possible."""
    if incident.platform != "iics":
        return None, "PowerCenter has no REST API to restart a session; use Workflow Manager or pmcmd."
    if incident.source != "iics_api" or not incident.connector_id:
        return None, "Retry needs an incident imported through an IICS connector (uploaded logs do not carry the task id)."
    facts = incident.facts or {}
    task_id, task_type = facts.get("iics_task_id"), (facts.get("iics_task_type") or "").upper()
    if not task_id:
        return None, "The IICS activity log entry did not include the task id (imported before this version)."
    if task_type not in RETRYABLE_TASK_TYPES:
        return None, f"IICS documents starting jobs only for {', '.join(sorted(RETRYABLE_TASK_TYPES))}; this task is {task_type or 'unknown'}."
    c = db.get(Connector, incident.connector_id)
    if c is None or c.tenant_id != incident.tenant_id or not c.enabled:
        return None, "The IICS connector that imported this incident no longer exists or is disabled."
    return RetryParams(connector_id=c.id, task_id=task_id, task_type=task_type), None


def validate(db: Session, incident: Incident, action_type: str, params: dict[str, Any]) -> dict[str, Any]:
    """Raise 422 unless the action can be carried out for this incident right now."""
    if action_type not in PARAMS:
        raise HTTPException(422, f"Unknown action type {action_type!r}.")
    try:
        p = PARAMS[action_type].model_validate(params or {})
    except ValidationError as exc:
        raise HTTPException(422, f"Invalid parameters: {exc.errors()[0]['msg']}") from exc
    cfg = settings_for(db, incident.tenant_id)
    if action_type == "notify_support" and not _hook(cfg, "support"):
        raise HTTPException(422, "No support webhook is configured. Add one in Remediation settings.")
    if action_type == "retry_job":
        target, why = _retry_target(db, incident)
        if target is None:
            raise HTTPException(422, why)
        if (p.connector_id, p.task_id, p.task_type.upper()) != (target.connector_id, target.task_id, target.task_type):
            raise HTTPException(422, "Retry can only re-run the task that failed in this incident.")
    if incident.status == "resolved" and action_type in ("retry_job", "escalate"):
        raise HTTPException(422, "The incident is resolved.")
    return p.model_dump(mode="json")


# --- recommendations ------------------------------------------------------------------------------

def recommendations(db: Session, incident: Incident) -> list[dict[str, Any]]:
    """Deterministic suggestions with their reason. The model's free-text remediation steps are shown
    to people as advice only; they never become actions."""
    active = {a.action_type for a in db.scalars(select(RemediationAction).where(
        RemediationAction.incident_id == incident.id, RemediationAction.status.in_(ACTIVE | {"verified"})))}
    cfg = settings_for(db, incident.tenant_id)
    category = incident.category or incident.preliminary_category
    evaluation = sla_service.evaluate_incident(db, incident.tenant_id, incident.id)
    out: list[dict[str, Any]] = []

    def add(t: str, params: dict[str, Any], reason: str, recommended: bool = True, unavailable: str | None = None):
        out.append({"action_type": t, "label": LABELS[t], "params": params, "reason": reason, "recommended": recommended,
                    "available": unavailable is None, "unavailable_reason": unavailable, "already_active": t in active})

    if incident.status != "resolved":
        add("notify_support", {"message": ""}, "The incident is open.",
            unavailable=None if _hook(cfg, "support") else "No support webhook is configured.")
        high = incident.severity in ("critical", "high")
        sla_bad = evaluation.get("status") in ("breached", "at_risk")
        add("create_ticket", {"summary": incident.title[:300], "priority": "P1" if incident.severity == "critical" or evaluation.get("status") == "breached" else "P2" if high or sla_bad else "P3"},
            "Severity is " + (incident.severity or "not analysed") + (f"; SLA is {evaluation['status'].replace('_', ' ')}" if sla_bad else "") + ".",
            recommended=high or sla_bad)
        due = evaluation.get("escalations_due") or []
        if due:
            top = due[-1]
            if top["level"] > (incident.escalation_level or 0):
                add("escalate", {"level": top["level"], "contact": top["notify"], "message": ""},
                    f"The SLA escalation rule for level {top['level']} ({top['trigger'].replace('_', ' ')}) is due.")
        else:
            add("escalate", {"level": (incident.escalation_level or 0) + 1, "contact": "", "message": ""},
                "No SLA escalation is due; escalate only if needed.", recommended=False)
    checks = _checks(db, incident, category)
    add("verify_configuration", {"checks": checks},
        f"The failure category is {category.replace('_', ' ')}." if category in CONFIG_CATEGORIES else "Checks from the investigation.",
        recommended=category in CONFIG_CATEGORIES)
    target, why = _retry_target(db, incident)
    if incident.status != "resolved":
        add("retry_job", target.model_dump(mode="json") if target else {},
            f"The failure looks transient ({category.replace('_', ' ')})." if category in TRANSIENT
            else "The failure does not look transient; fix the cause before re-running.",
            recommended=target is not None and category in TRANSIENT, unavailable=why)
    return out


def _checks(db: Session, incident: Incident, category: str) -> list[str]:
    latest = db.scalar(select(Analysis).where(Analysis.incident_id == incident.id, Analysis.status == "succeeded")
                       .order_by(Analysis.created_at.desc()).limit(1))
    checks = [f"{c['check']}: {c['how']}"[:500] for c in ((latest.result or {}).get("verification_checks") or [])] if latest else []
    defaults = {
        "authentication": "Confirm the connection's user name and password (or key) are current and not locked.",
        "permission": "Confirm the connection's user has the privileges the session needs on the source and target objects.",
        "configuration_or_parameter": "Confirm the parameter file exists, is readable by the agent, and defines every parameter used.",
        "database_connectivity": "Confirm the database listener and connection string in the connection object.",
        "file_not_found": "Confirm the source file name, directory and arrival time.",
        "schema_mismatch": "Compare source and target column definitions with the mapping.",
        "network": "Confirm the Secure Agent / Integration Service host can reach the endpoint.",
    }
    if category in defaults:
        checks.insert(0, defaults[category])
    return (checks or ["Review the connection, parameter and runtime settings named in the primary error."])[:20]


# --- workflow -------------------------------------------------------------------------------------

def propose(db: Session, ctx: Any, incident: Incident, action_type: str, params: dict[str, Any], reason: str,
            source: str) -> RemediationAction:
    clean = validate(db, incident, action_type, params)
    dup = db.scalar(select(RemediationAction.id).where(
        RemediationAction.incident_id == incident.id, RemediationAction.action_type == action_type,
        RemediationAction.status.in_(ACTIVE)))
    if dup:
        raise HTTPException(409, "The same action is already pending for this incident.")
    a = RemediationAction(tenant_id=incident.tenant_id, incident_id=incident.id, action_type=action_type, params=clean,
                          reason=reason[:2000], source=source, status="proposed", requested_by_user_id=ctx.user.id,
                          requested_by_email=ctx.user.email)
    db.add(a)
    _event(a, "proposed", ctx.user.email, params=clean, source=source)
    db.flush()
    audit.record(db, ctx, "remediation.propose", target_type="remediation_action", target_id=a.id,
                 details={"incident_id": str(incident.id), "action_type": action_type, "params": clean})
    return a


def _require(a: RemediationAction, *states: str) -> None:
    if a.status not in states:
        raise HTTPException(409, f"The action is {a.status.replace('_', ' ')}; this step is not possible now.")


def approve(db: Session, ctx: Any, a: RemediationAction, note: str) -> RemediationAction:
    _require(a, "proposed")
    incident = db.get(Incident, a.incident_id)
    if a.action_type == "retry_job" and a.requested_by_user_id == ctx.user.id:
        audit.record(db, ctx, "remediation.approve", target_type="remediation_action", target_id=a.id, outcome="denied",
                     details={"reason": "same_person_as_requester", "action_type": a.action_type})
        _event(a, "approval_denied", ctx.user.email, reason="The proposer cannot approve their own production retry.")
        db.commit()
        raise HTTPException(403, "A production retry must be approved by someone other than the person who proposed it.")
    validate(db, incident, a.action_type, a.params)  # still valid now?
    a.status, a.decided_by_user_id, a.decided_by_email, a.decided_at, a.decision_note = (
        "approved", ctx.user.id, ctx.user.email, _now(), note[:2000] or None)
    _event(a, "approved", ctx.user.email, note=note)
    audit.record(db, ctx, "remediation.approve", target_type="remediation_action", target_id=a.id,
                 details={"action_type": a.action_type, "incident_id": str(a.incident_id)})
    db.commit()
    return execute(db, ctx, a, incident)


def reject(db: Session, ctx: Any, a: RemediationAction, note: str) -> RemediationAction:
    _require(a, "proposed")
    a.status, a.decided_by_user_id, a.decided_by_email, a.decided_at, a.decision_note = (
        "rejected", ctx.user.id, ctx.user.email, _now(), note[:2000] or None)
    _event(a, "rejected", ctx.user.email, note=note)
    audit.record(db, ctx, "remediation.reject", target_type="remediation_action", target_id=a.id,
                 details={"action_type": a.action_type, "note": note[:500]})
    db.commit()
    return a


def cancel(db: Session, ctx: Any, a: RemediationAction) -> RemediationAction:
    _require(a, "proposed")
    a.status = "cancelled"
    _event(a, "cancelled", ctx.user.email)
    audit.record(db, ctx, "remediation.cancel", target_type="remediation_action", target_id=a.id)
    db.commit()
    return a


def rerun(db: Session, ctx: Any, a: RemediationAction) -> RemediationAction:
    """Execute a failed action again. Needs remediation:approve, a new explicit request, and for a
    production retry someone other than the proposer."""
    _require(a, "failed")
    if a.attempts >= MAX_ATTEMPTS:
        raise HTTPException(409, f"This action already failed {a.attempts} times. Propose a new one after fixing the cause.")
    if a.action_type == "retry_job" and a.requested_by_user_id == ctx.user.id:
        raise HTTPException(403, "A production retry must be approved by someone other than the person who proposed it.")
    incident = db.get(Incident, a.incident_id)
    validate(db, incident, a.action_type, a.params)
    _event(a, "rerun_requested", ctx.user.email)
    audit.record(db, ctx, "remediation.rerun", target_type="remediation_action", target_id=a.id,
                 details={"attempt": a.attempts + 1})
    db.commit()
    return execute(db, ctx, a, incident)


def _link(incident: Incident) -> str | None:
    base = get_settings().ui_url
    return f"{base}/incidents/{incident.id}" if base else None


def _message_lines(db: Session, incident: Incident, extra: str = "") -> list[str]:
    ev = sla_service.evaluate_incident(db, incident.tenant_id, incident.id)
    lines = [f"Severity: {incident.severity or 'not analysed'} · Category: {(incident.category or incident.preliminary_category).replace('_', ' ')}"]
    if ev.get("pipeline"):
        lines.append(f"Pipeline: {ev['pipeline']} ({incident.platform})")
    if ev.get("status"):
        lines.append(f"SLA: {ev['status'].replace('_', ' ')}" + (f", deadline {ev['deadline']:%Y-%m-%d %H:%M} UTC" if ev.get("deadline") else ""))
    if incident.primary_error_code:
        lines.append(f"Error: {incident.primary_error_code}")
    if extra.strip():
        lines.append(extra.strip())
    return lines


def execute(db: Session, ctx: Any, a: RemediationAction, incident: Incident) -> RemediationAction:
    """Run an approved action. Never called without an approval on record."""
    if a.decided_by_user_id is None or a.status not in ("approved", "failed"):
        raise HTTPException(409, "The action has not been approved.")
    a.status, a.attempts, a.error = "executing", a.attempts + 1, None
    _event(a, "executing", ctx.user.email, attempt=a.attempts)
    db.commit()
    cfg = settings_for(db, a.tenant_id)
    fmt = cfg.webhook_format if cfg else "generic"
    try:
        result, verification = _run(db, a, incident, cfg, fmt)
    except (webhooks.WebhookError, IICSError, EncryptionUnavailable, HTTPException) as exc:
        msg = exc.detail if isinstance(exc, HTTPException) else str(exc)
        a.status, a.error = "failed", str(msg)[:2000]
        _event(a, "failed", ctx.user.email, error=a.error, attempt=a.attempts)
        audit.record(db, ctx, "remediation.execute", target_type="remediation_action", target_id=a.id, outcome="failure",
                     details={"action_type": a.action_type, "error": a.error[:500], "attempt": a.attempts})
        db.commit()
        return a
    a.executed_at, a.result = _now(), result
    if verification is not None:
        a.status, a.verified_at, a.verification = "verified", _now(), verification
        _event(a, "executed", ctx.user.email, result=result)
        _event(a, "verified", None, **verification)
    else:
        a.status = "executed"
        _event(a, "executed", ctx.user.email, result=result)
    audit.record(db, ctx, "remediation.execute", target_type="remediation_action", target_id=a.id,
                 details={"action_type": a.action_type, "result": result, "attempt": a.attempts})
    db.commit()
    return a


def _run(db: Session, a: RemediationAction, incident: Incident, cfg: RemediationSettings | None,
         fmt: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(result, verification or None when verification comes later)."""
    t, p = a.action_type, a.params
    title = f"[CrossSight] {incident.title}"
    if t == "notify_support":
        url = _hook(cfg, "support")
        if not url:
            raise webhooks.WebhookError("No support webhook is configured.")
        r = webhooks.post(url, webhooks.payload(fmt, title, _message_lines(db, incident, p.get("message", "")), _link(incident),
                                                {"incident_id": str(incident.id), "action": t}))
        return r, {"method": "delivery_acknowledged", "http_status": r["http_status"]}
    if t == "create_ticket":
        if a.ticket_number is None:
            a.ticket_number = (db.scalar(select(func.max(RemediationAction.ticket_number))
                                         .where(RemediationAction.tenant_id == a.tenant_id)) or 0) + 1
            db.flush()
        result: dict[str, Any] = {"ticket": f"CS-{a.ticket_number}", "priority": p["priority"]}
        url = _hook(cfg, "ticket")
        if url:
            r = webhooks.post(url, webhooks.payload(fmt, f"{result['ticket']} {p['summary']}",
                                                    [f"Priority: {p['priority']}", *_message_lines(db, incident)], _link(incident),
                                                    {"ticket": result["ticket"], "priority": p["priority"],
                                                     "summary": p["summary"], "incident_id": str(incident.id)}))
            result.update(r)
            return result, {"method": "delivery_acknowledged", "http_status": r["http_status"],
                            "external_reference": r.get("external_reference")}
        return result, {"method": "recorded_in_crosssight"}
    if t == "escalate":
        before = incident.escalation_level or 0
        incident.escalation_level = max(before, p["level"])
        url = _hook(cfg, "escalation") or _hook(cfg, "support")
        result = {"escalation_level": {"from": before, "to": incident.escalation_level}, "contact": p.get("contact", "")}
        if url:
            r = webhooks.post(url, webhooks.payload(
                fmt, f"Escalation level {p['level']}: {incident.title}",
                [*(([f"For: {p['contact']}"]) if p.get("contact") else []), *_message_lines(db, incident, p.get("message", ""))],
                _link(incident), {"incident_id": str(incident.id), "level": p["level"], "contact": p.get("contact", "")}))
            result.update(r)
        db.flush()
        db.refresh(incident)
        ok = incident.escalation_level >= p["level"]
        return result, {"method": "incident_state", "escalation_level": incident.escalation_level,
                        "notified": bool(url), "ok": ok}
    if t == "verify_configuration":
        return {"checks_assigned": len(p["checks"])}, None
    if t == "retry_job":
        c = db.get(Connector, uuid.UUID(p["connector_id"]))
        if c is None or c.tenant_id != a.tenant_id or not c.enabled:
            raise IICSError("The IICS connector is missing or disabled.")
        pw = decrypt(c.secret_ciphertext) if c.secret_ciphertext else None
        with IICSClient.from_connector(c.config, c.secret_env, transport=iics_transport, password=pw) as client:
            job = client.start_job(p["task_id"], p["task_type"])
        if job.get("runId") is None:
            raise IICSError("IICS accepted the request but returned no run id.")
        return {"run_id": str(job["runId"]), "task_name": job.get("taskName")}, None
    raise HTTPException(422, f"Unknown action type {t!r}.")


iics_transport = None  # tests inject an httpx.MockTransport


def verify(db: Session, ctx: Any, a: RemediationAction, outcome: str | None, note: str) -> RemediationAction:
    """Post-action verification. retry_job: read the run's result from IICS. verify_configuration:
    a person records whether the checks passed."""
    _require(a, "executed")
    if a.action_type == "verify_configuration":
        if outcome not in ("passed", "failed"):
            raise HTTPException(422, "Record whether the checks passed or failed.")
        a.status = "verified" if outcome == "passed" else "verification_failed"
        a.verified_at, a.verification = _now(), {"method": "human_check", "outcome": outcome, "note": note[:2000],
                                                 "by": ctx.user.email}
    elif a.action_type == "retry_job":
        c = db.get(Connector, uuid.UUID(a.params["connector_id"]))
        if c is None or c.tenant_id != a.tenant_id:
            raise HTTPException(422, "The IICS connector no longer exists.")
        try:
            pw = decrypt(c.secret_ciphertext) if c.secret_ciphertext else None
            with IICSClient.from_connector(c.config, c.secret_env, transport=iics_transport, password=pw) as client:
                entry = client.find_run(a.params["task_id"], a.result["run_id"])
        except (IICSError, EncryptionUnavailable) as exc:
            raise HTTPException(502, str(exc)) from exc
        if entry is None:
            _event(a, "verification_pending", ctx.user.email, reason="The run has not completed yet.")
            audit.record(db, ctx, "remediation.verify", target_type="remediation_action", target_id=a.id,
                         details={"state": "running"})
            db.commit()
            return a
        ok = entry.state == 1
        a.status = "verified" if ok else "verification_failed"
        a.verified_at, a.verification = _now(), {"method": "iics_activity_log", "state": entry.state,
                                                 "activity_log_id": entry.id, "end_time_utc": entry.end_time_utc,
                                                 "error": entry.error_msg}
    else:
        raise HTTPException(409, "This action is verified when it is executed.")
    _event(a, a.status, ctx.user.email, **a.verification)
    audit.record(db, ctx, "remediation.verify", target_type="remediation_action", target_id=a.id,
                 outcome="success" if a.status == "verified" else "failure",
                 details={"action_type": a.action_type, "result": a.status})
    db.commit()
    return a
