"""KPI and AI usage dashboards. Every number is computed from the tenant's rows in the
database at request time; nothing is sampled, cached or invented. Metrics the data model
cannot support yet are listed under `not_available` with the reason, rather than shown as
zero."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import executive
from ..services import sla as sla_service
from ..services.jobs import manual_budget
from ..services.pricing import PRICES_CHECKED, estimate_usd, price_table

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

SLA_NOT_CONFIGURED = {
    "metric": "SLA breaches and SLA compliance",
    "reason": "No SLA is configured yet. Add one per pipeline under SLA & Business Impact.",
}

NOT_AVAILABLE = [
    {
        "metric": "Pipeline run success rate",
        "reason": "Only failed runs reach CrossSight. Successful runs and run schedules are not ingested yet.",
    },
    {
        "metric": "Business impact in money (cost of downtime, revenue at risk)",
        "reason": "SLAs record the business owner and the service that depends on each pipeline, not costs.",
    },
]


def _window(days: int) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    return now - timedelta(days=days), now


def _rows(db: Session, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def _one(db: Session, sql: str, **params: Any) -> dict[str, Any]:
    return dict(db.execute(text(sql), params).one()._mapping)


def _daily_days(since: datetime, days: int) -> str:
    return (
        "SELECT d::date AS day FROM generate_series("
        "(CAST(:since AS timestamptz) AT TIME ZONE 'UTC')::date, "
        "(now() AT TIME ZONE 'UTC')::date, interval '1 day') AS d"
    )


@router.get("/overview")
def overview(
    days: int = Query(30, ge=1, le=365),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    since, until = _window(days)
    p = {"t": ctx.tenant_id, "since": since}

    totals = _one(
        db,
        """
        SELECT
          count(*) AS all_time,
          count(*) FILTER (WHERE created_at >= :since) AS created_in_window,
          count(*) FILTER (WHERE status <> 'resolved') AS open_now,
          count(*) FILTER (WHERE status <> 'resolved' AND severity IN ('critical', 'high')) AS open_critical_high,
          count(*) FILTER (WHERE resolved_at >= :since) AS resolved_in_window,
          count(*) FILTER (WHERE status = 'analysis_failed') AS analysis_failed_now,
          count(*) FILTER (WHERE status = 'new') AS not_analysed_now
        FROM incidents WHERE tenant_id = :t
        """,
        **p,
    )

    recurring = _one(
        db,
        """
        WITH w AS (SELECT fingerprint FROM incidents
                   WHERE tenant_id = :t AND created_at >= :since AND fingerprint IS NOT NULL)
        SELECT count(*) AS incidents_with_fingerprint,
               count(*) FILTER (WHERE fingerprint IN (SELECT fingerprint FROM w GROUP BY 1 HAVING count(*) > 1))
                 AS incidents_in_repeating_failures
        FROM w
        """,
        **p,
    )

    resolution = _one(
        db,
        """
        SELECT count(*) AS n,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS median_hours,
               percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS p90_hours
        FROM incidents WHERE tenant_id = :t AND resolved_at >= :since AND resolved_at >= created_at
        """,
        **p,
    )

    analyses = _one(
        db,
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
               count(*) FILTER (WHERE status = 'failed') AS failed
        FROM ai_usage_events WHERE tenant_id = :t AND created_at >= :since AND purpose IN ('incident_analysis', 'auto_incident_analysis', 'feedback_reanalysis')
        """,
        **p,
    )

    evidence = _rows(
        db,
        """
        SELECT a.result -> 'root_cause' ->> 'evidence_status' AS evidence_status, count(*) AS count
        FROM incidents i
        JOIN LATERAL (SELECT result FROM analyses WHERE incident_id = i.id AND status = 'succeeded'
                      ORDER BY created_at DESC LIMIT 1) a ON true
        WHERE i.tenant_id = :t AND i.created_at >= :since
        GROUP BY 1 ORDER BY 2 DESC
        """,
        **p,
    )

    def breakdown(expr: str) -> list[dict[str, Any]]:
        return _rows(
            db,
            f"SELECT {expr} AS key, count(*) AS count FROM incidents "
            "WHERE tenant_id = :t AND created_at >= :since GROUP BY 1 ORDER BY 2 DESC, 1",
            **p,
        )

    daily = _rows(
        db,
        f"""
        WITH days AS ({_daily_days(since, days)})
        SELECT days.day,
               (SELECT count(*) FROM incidents WHERE tenant_id = :t
                  AND (created_at AT TIME ZONE 'UTC')::date = days.day) AS created,
               (SELECT count(*) FROM incidents WHERE tenant_id = :t
                  AND (resolved_at AT TIME ZONE 'UTC')::date = days.day) AS resolved
        FROM days ORDER BY days.day
        """,
        **p,
    )

    top_failures = _rows(
        db,
        """
        SELECT fingerprint, count(*) AS count, max(created_at) AS last_seen,
               (array_agg(title ORDER BY created_at DESC))[1] AS latest_title,
               (array_agg(id::text ORDER BY created_at DESC))[1] AS latest_incident_id,
               (array_agg(primary_error_code ORDER BY created_at DESC))[1] AS error_code,
               bool_or(resolution_notes IS NOT NULL) AS has_known_fix
        FROM incidents
        WHERE tenant_id = :t AND created_at >= :since AND fingerprint IS NOT NULL
        GROUP BY fingerprint HAVING count(*) > 1
        ORDER BY count(*) DESC, max(created_at) DESC LIMIT 10
        """,
        **p,
    )

    top_objects = _rows(
        db,
        """
        SELECT COALESCE(NULLIF(workflow, ''), NULLIF(session, '')) AS object, platform, count(*) AS count,
               count(*) FILTER (WHERE status <> 'resolved') AS open
        FROM incidents
        WHERE tenant_id = :t AND created_at >= :since AND COALESCE(NULLIF(workflow, ''), NULLIF(session, '')) IS NOT NULL
        GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT 10
        """,
        **p,
    )

    s = sla_service.summary(db, ctx.tenant_id, since, until, until)
    sla_block = {
        "configured_slas": s["configured_slas"],
        "compliance_pct": s["sla_compliance_pct"],
        "status_counts": s["sla_status_counts"],
        "breached_open_now": sum(1 for x in s["open_on_sla_pipelines"] if x["status"] == "breached"),
        "at_risk_now": sum(1 for x in s["open_on_sla_pipelines"] if x["status"] == "at_risk"),
        "mttd": s["mttd"],
        "mttr": s["mttr"],
        "repeat_failures": s["repeat_failures"],
        "incidents_without_failure_time": s["incidents_without_failure_time"],
        "definitions": s["definitions"],
    }
    not_available = ([SLA_NOT_CONFIGURED] if not s["configured_slas"] else []) + NOT_AVAILABLE

    return {
        "tenant_id": str(ctx.tenant_id),
        "window": {"days": days, "since": since, "until": until},
        "totals": totals,
        "sla": sla_block,
        "recurring": recurring,
        "resolution_time": {
            **resolution,
            "definition": "Hours from the incident being logged in CrossSight to being marked resolved, "
                          "for incidents resolved in the window.",
        },
        "analyses": analyses,
        "evidence_status": evidence,
        "by_status": _rows(
            db, "SELECT status AS key, count(*) AS count FROM incidents WHERE tenant_id = :t GROUP BY 1 ORDER BY 2 DESC, 1", **p
        ),
        "by_severity": breakdown("COALESCE(severity, 'not analysed')"),
        "by_category": breakdown("COALESCE(category, preliminary_category)"),
        "by_platform": breakdown("platform"),
        "by_source": breakdown("source"),
        "daily": daily,
        "top_repeating_failures": top_failures,
        "top_objects": top_objects,
        "not_available": not_available,
    }


@router.get("/ai-usage")
def ai_usage(
    days: int = Query(30, ge=1, le=365),
    all_tenants: bool = False,
    ctx: AuthContext = Depends(require(Perm.USAGE_READ)),
    db: Session = Depends(get_db),
):
    since, until = _window(days)
    cross = all_tenants and ctx.can(Perm.TENANTS_MANAGE)
    scope = "TRUE" if cross else "u.tenant_id = :t"
    p = {"t": ctx.tenant_id, "since": since}
    table = price_table()

    # Group by model at the finest grain needed, then price in Python (prices are per model).
    grain = _rows(
        db,
        f"""
        SELECT u.tenant_id::text AS tenant_id, tn.name AS tenant_name, (u.created_at AT TIME ZONE 'UTC')::date AS day,
               u.model, u.purpose, count(*) AS calls,
               count(*) FILTER (WHERE u.status = 'succeeded') AS succeeded,
               count(*) FILTER (WHERE u.input_tokens IS NULL) AS calls_without_usage,
               COALESCE(sum(u.input_tokens), 0) AS input_tokens,
               COALESCE(sum(u.output_tokens), 0) AS output_tokens,
               count(DISTINCT u.incident_id) AS incidents
        FROM ai_usage_events u JOIN tenants tn ON tn.id = u.tenant_id
        WHERE {scope} AND u.created_at >= :since
        GROUP BY 1, 2, 3, 4, 5
        """,
        **p,
    )

    def add(acc: dict[str, Any], r: dict[str, Any], cost: float | None) -> None:
        for k in ("calls", "succeeded", "calls_without_usage", "input_tokens", "output_tokens"):
            acc[k] = acc.get(k, 0) + r[k]
        acc.setdefault("estimated_cost_usd", 0.0)
        if cost is None:
            acc["unpriced_calls"] = acc.get("unpriced_calls", 0) + r["calls"]
        else:
            acc["estimated_cost_usd"] += cost

    totals: dict[str, Any] = {}
    by_model: dict[str, dict[str, Any]] = {}
    by_tenant: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, Any]] = {}
    by_purpose: dict[str, dict[str, Any]] = {}
    for r in grain:
        cost = estimate_usd(r["model"], r["input_tokens"], r["output_tokens"], table)
        add(totals, r, cost)
        add(by_model.setdefault(r["model"], {"model": r["model"]}), r, cost)
        add(by_tenant.setdefault(r["tenant_id"], {"tenant_id": r["tenant_id"], "tenant_name": r["tenant_name"]}), r, cost)
        add(by_purpose.setdefault(r["purpose"], {"purpose": r["purpose"]}), r, cost)
        add(by_day.setdefault(r["day"].isoformat(), {"day": r["day"].isoformat()}), r, cost)

    # Zero-fill the daily series so gaps read as "no usage", not missing data.
    days_list = [d["day"].isoformat() for d in _rows(db, _daily_days(since, days), since=since)]
    daily = [by_day.get(d, {"day": d, "calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0}) for d in days_list]

    incidents = _one(
        db,
        f"SELECT count(DISTINCT u.incident_id) AS n FROM ai_usage_events u WHERE {scope} AND u.created_at >= :since",
        **p,
    )["n"]
    # A tenant with no usage yet still gets every total, as zero.
    for k in ("calls", "succeeded", "calls_without_usage", "input_tokens", "output_tokens"):
        totals.setdefault(k, 0)
    totals.setdefault("estimated_cost_usd", 0.0)
    totals["incidents_analysed"] = incidents
    totals["avg_cost_per_call_usd"] = totals["estimated_cost_usd"] / totals["calls"] if totals["calls"] else None
    # Per-incident cost counts only incident-linked work; AI Assistant questions are not tied to one incident.
    incident_cost = sum(v["estimated_cost_usd"] for k, v in by_purpose.items() if k != "assistant")
    totals["avg_cost_per_incident_usd"] = incident_cost / incidents if incidents else None

    for d in (by_model, by_tenant, by_purpose):
        for v in d.values():
            v.setdefault("unpriced_calls", 0)

    used_models = sorted(by_model)
    return {
        "scope": "all_tenants" if cross else "tenant",
        "tenant_id": str(ctx.tenant_id),
        "window": {"days": days, "since": since, "until": until},
        "totals": totals,
        "by_model": sorted(by_model.values(), key=lambda v: -v["estimated_cost_usd"]),
        "by_tenant": sorted(by_tenant.values(), key=lambda v: -v["estimated_cost_usd"]),
        "by_purpose": sorted(by_purpose.values(), key=lambda v: -v["estimated_cost_usd"]),
        "daily": daily,
        "manual_budget": manual_budget(db, ctx.tenant_id),
        "pricing": {
            "checked": PRICES_CHECKED,
            "currency": "USD",
            "unit": "per million tokens",
            "models": {m: {"input": table[m][0], "output": table[m][1]} for m in used_models if m in table},
            "note": "Estimated from recorded token counts at Anthropic list prices. Excludes prompt caching, "
                    "fast mode, batch discounts and taxes. Your Anthropic invoice is the authoritative figure.",
        },
    }


@router.get("/executive")
def executive_dashboard(
    view: str = Query("cio", pattern="^(cio|platform|operations)$"),
    days: int = Query(90, ge=7, le=365),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    """Role views for the CIO, the Data Platform Head and the Operations Head. AI cost is included
    only for roles allowed to see AI usage."""
    return executive.build(db, ctx.tenant_id, view, days, include_cost=ctx.can(Perm.USAGE_READ))
