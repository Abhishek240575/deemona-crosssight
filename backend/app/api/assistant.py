"""AI Assistant API. Conversations belong to one user and are visible only to that user; the
assistant reads only the caller's tenant's incidents; every Claude call is recorded in the AI usage
ledger (purpose "assistant") and counted against the tenant's monthly token limit."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..analysis.analyzer import AnalysisError
from ..config import get_settings
from ..db import get_db
from ..models import AIUsageEvent, AssistantConversation, AssistantLimit, AssistantMessage, Tenant
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import assistant, copilot

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

# Tests replace this with a fake; production uses the real Claude call.
answer_call: assistant.AnswerCall | None = None


def _conv_out(c: AssistantConversation) -> dict:
    return {"id": str(c.id), "title": c.title, "incident_id": str(c.incident_id) if c.incident_id else None,
            "created_at": c.created_at, "updated_at": c.updated_at}


def _msg_out(m: AssistantMessage) -> dict:
    return {"id": m.id, "role": m.role, "content": m.content, "citations": m.citations or [],
            "warnings": (m.details or {}).get("warnings", []),
            "insufficient_evidence": (m.details or {}).get("insufficient_evidence", False),
            "records_considered": (m.details or {}).get("records_considered"),
            "run_history": (m.details or {}).get("run_history"),
            "created_at": m.created_at}


def _own(db: Session, ctx: AuthContext, conversation_id: uuid.UUID) -> AssistantConversation:
    c = db.get(AssistantConversation, conversation_id)
    if c is None or c.tenant_id != ctx.tenant_id or c.user_id != ctx.user.id:
        raise HTTPException(404, "Conversation not found.")
    return c


@router.get("/usage")
def get_usage(ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE)), db: Session = Depends(get_db)):
    return assistant.usage(db, ctx.tenant_id)


@router.get("/conversations")
def list_conversations(incident_id: uuid.UUID | None = None, ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE)),
                       db: Session = Depends(get_db)):
    """The caller's conversations; with incident_id, only their Incident Copilot conversations about it."""
    q = select(AssistantConversation).where(AssistantConversation.tenant_id == ctx.tenant_id,
                                            AssistantConversation.user_id == ctx.user.id)
    if incident_id:
        q = q.where(AssistantConversation.incident_id == incident_id)
    rows = db.scalars(q.order_by(AssistantConversation.updated_at.desc()).limit(100))
    return [_conv_out(c) for c in rows]


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE)),
                     db: Session = Depends(get_db)):
    c = _own(db, ctx, conversation_id)
    return _conv_out(c) | {"messages": [_msg_out(m) for m in c.messages]}


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: uuid.UUID, ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE)),
                        db: Session = Depends(get_db)):
    c = _own(db, ctx, conversation_id)
    audit.record(db, ctx, "assistant.conversation_deleted", target_type="assistant_conversation", target_id=c.id,
                 details={"messages": len(c.messages)})
    db.delete(c)
    db.commit()


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=assistant.MAX_QUESTION_CHARS)
    conversation_id: uuid.UUID | None = None
    # Incident Copilot: ask about this incident. A conversation started this way stays about it.
    incident_id: uuid.UUID | None = None

    @field_validator("question")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Ask a question.")
        return v


@router.post("/ask")
def ask(body: AskIn, ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE)), db: Session = Depends(get_db)):
    """One Claude call per question. Refused with 429 once the tenant's monthly token limit is used."""
    if not ctx.can(Perm.INCIDENTS_READ):
        raise HTTPException(403, "Your role does not allow reading incidents.")
    conv = _own(db, ctx, body.conversation_id) if body.conversation_id else None

    u = assistant.usage(db, ctx.tenant_id)
    if u["exhausted"]:
        audit.record(db, ctx, "assistant.ask", outcome="denied",
                     details={"reason": "monthly_limit", "tokens_used": u["tokens_used"], "limit": u["monthly_token_limit"]})
        db.commit()
        raise HTTPException(429, "This organisation has used its AI Assistant allowance for this month. "
                                 "A Super Administrator can raise the limit.")

    incident_id = conv.incident_id if conv else body.incident_id
    if conv is not None and body.incident_id and conv.incident_id != body.incident_id:
        raise HTTPException(422, "This conversation is about a different incident.")
    incident = copilot.ensure_incident(db, ctx.tenant_id, incident_id) if incident_id else None
    if incident_id and incident is None:
        raise HTTPException(404, "Incident not found.")

    history = [(m.role, m.content) for m in conv.messages] if conv else []
    try:
        if incident is not None:
            records, blocks = copilot.build_context(db, incident, body.question)
            result, model, tin, tout = copilot.answer(body.question, records, blocks, history, call=answer_call)
        else:
            records, stats = assistant.retrieve(db, ctx.tenant_id, body.question)
            result, model, tin, tout, _ = assistant.answer(body.question, records, stats, history, call=answer_call)
    except AnalysisError as exc:
        db.add(AIUsageEvent(tenant_id=ctx.tenant_id, user_id=ctx.user.id, purpose=assistant.PURPOSE,
                            model=get_settings().claude_model, status="failed"))
        audit.record(db, ctx, "assistant.ask", outcome="failure", details={"error": str(exc)})
        db.commit()
        raise HTTPException(502, str(exc)) from exc

    if incident is not None:
        citations, warnings = copilot.validate(result, records, incident)
    else:
        citations, warnings = assistant.validate(result, records)
    if conv is None:
        title = body.question if len(body.question) <= 80 else body.question[:77] + "…"
        if incident is not None:
            title = (f"{incident.title[:60]}: {title}")[:200]
        conv = AssistantConversation(tenant_id=ctx.tenant_id, user_id=ctx.user.id, title=title, incident_id=incident_id)
        db.add(conv)
        db.flush()
    db.add(AssistantMessage(conversation_id=conv.id, role="user", content=body.question))
    reply = AssistantMessage(
        conversation_id=conv.id, role="assistant", content=result.answer, citations=citations,
        details={"model": model, "input_tokens": tin, "output_tokens": tout, "warnings": warnings,
                 "insufficient_evidence": result.insufficient_evidence,
                 "records_considered": len(records),
                 "records_matched": sum(1 for r in records if r.matched),
                 # Shown with the answer when the question was about runs, so the user sees the record itself.
                 **({"run_history": blocks["runs"]} if incident is not None and copilot.wants_run_history(body.question) else {})},
    )
    db.add(reply)
    db.add(AIUsageEvent(tenant_id=ctx.tenant_id, user_id=ctx.user.id, purpose=assistant.PURPOSE, model=model,
                        status="succeeded", input_tokens=tin, output_tokens=tout))
    conv.updated_at = datetime.now(timezone.utc)
    # The question text is not copied into the audit log; the conversation holds it for its owner.
    audit.record(db, ctx, "assistant.ask", target_type="assistant_conversation", target_id=conv.id,
                 details={"model": model, "input_tokens": tin, "output_tokens": tout, "records_considered": len(records),
                          **({"incident_id": str(incident_id), "copilot": True} if incident is not None else {}),
                          "cited_incidents": sorted({c["incident_id"] for c in citations if c["incident_id"]}),
                          "warnings": len(warnings)})
    db.commit()
    db.refresh(reply)
    return {"conversation": _conv_out(conv), "message": _msg_out(reply), "usage": assistant.usage(db, ctx.tenant_id)}


# --- per-tenant limit (Super Administrator) ---------------------------------------------------------------

class LimitIn(BaseModel):
    monthly_token_limit: int | None = Field(None, ge=0, le=1_000_000_000,
                                            description="null returns the tenant to the platform default")


@router.get("/limits")
def list_limits(ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)), db: Session = Depends(get_db)):
    default = get_settings().assistant_monthly_tokens
    out = []
    for t in db.scalars(select(Tenant).order_by(Tenant.name)):
        u = assistant.usage(db, t.id)
        out.append({"tenant_id": str(t.id), "tenant_name": t.name, **u})
    return {"default_monthly_tokens": default, "tenants": out}


@router.put("/limits/{tenant_id}")
def set_limit(tenant_id: uuid.UUID, body: LimitIn, ctx: AuthContext = Depends(require(Perm.TENANTS_MANAGE)),
              db: Session = Depends(get_db)):
    if db.get(Tenant, tenant_id) is None:
        raise HTTPException(404, "Tenant not found.")
    row = db.get(AssistantLimit, tenant_id)
    before = row.monthly_token_limit if row else None
    if body.monthly_token_limit is None:
        if row:
            db.delete(row)
    elif row:
        row.monthly_token_limit = body.monthly_token_limit
    else:
        db.add(AssistantLimit(tenant_id=tenant_id, monthly_token_limit=body.monthly_token_limit))
    audit.record(db, ctx, "assistant.limit_set", target_type="tenant", target_id=tenant_id,
                 details={"from": before, "to": body.monthly_token_limit})
    db.commit()
    return assistant.usage(db, tenant_id)


@router.get("/copilot/suggestions")
def copilot_suggestions(ctx: AuthContext = Depends(require(Perm.ASSISTANT_USE))):
    return {"suggestions": copilot.SUGGESTED}
