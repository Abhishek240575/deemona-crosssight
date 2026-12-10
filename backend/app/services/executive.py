"""Executive dashboards: the same incident, SLA and AI-usage records, cut for three readers.

* CIO: is the data estate getting more reliable, what does failure cost the business (SLA
  breaches, owners affected), and what does CrossSight itself cost.
* Data Platform Head: which platforms, error codes and pipelines keep failing, and how good the
  root causes and recorded fixes are.
* Operations Head: what is open and at risk now, how fast the team detects and recovers, the
  backlog, and what waits for an approval.

Every figure is counted from the tenant's rows at request time and compared with the previous
period of the same length. Nothing is estimated. Figures the records cannot support are listed
under `not_measured` with the reason, never shown as zero.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import patterns
from . import sla as sla_service
from .pricing import estimate_usd, price_table

VIEWS = ("cio", "platform", "operations")
VIEW_TITLES = {"cio": "CIO", "platform": "Data Platform Head", "operations": "Operations Head"}

NOT_MEASURED_AVOIDED = {
    "metric": "SLA breaches avoided by CrossSight",
    "reason": "Avoiding a breach can only be shown against a baseline: the breach rate of the same pipelines before "
              "CrossSight, or of pipelines it does not watch. Neither is recorded. Shown instead: failures on SLA "
              "pipelines that were recovered before their deadline, which is a measured fact but does not say what "
              "would have happened without CrossSight.",
}
NOT_MEASURED_SUCCESS = {
    "metric": "Job success rate and availability",
    "reason": "Only failed runs reach CrossSight. Successful runs are not ingested.",
}
NOT_MEASURED_MONEY = {
    "metric": "Cost of downtime in money",
    "reason": "SLAs record the business owner and the service that depends on each pipeline, not a cost per hour.",
}


def _rows(db: Session, sql: str, **p: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in db.execute(text(sql), p)]


def _one(db: Session, sql: str, **p: Any) -> dict[str, Any]:
    return dict(db.execute(text(sql), p).one()._mapping)


def _change(now: float | int | None, before: float | int | None) -> dict[str, Any]:
    """Current and previous value with the plain difference. Percent change only when the previous
    value is not zero."""
    out: dict[str, Any] = {"value": now, "previous": before, "delta": None, "pct": None}
    if now is not None and before is not None:
        out["delta"] = round(now - before, 1)
        if before:
            out["pct"] = round(100 * (now - before) / before, 1)
    return out


def _sla_block(s: dict[str, Any]) -> dict[str, Any]:
    c = s["sla_status_counts"]
    return {
        "configured_slas": s["configured_slas"],
        "compliance_pct": s["sla_compliance_pct"],
        "met": c["met"], "breached": c["breached"], "unknown": c["unknown"],
        "recovered_before_deadline": c["met"],
        "mttd": s["mttd"], "mttr": s["mttr"],
        "repeat_failures": s["repeat_failures"],
        "incidents_without_failure_time": s["incidents_without_failure_time"],
    }


def _weekly(db: Session, tenant_id: uuid.UUID, since: datetime, until: datetime) -> list[dict[str, Any]]:
    """Incidents logged and resolved per 7-day bucket counted from `since` (UTC)."""
    rows = _rows(db, """
        SELECT created_at, resolved_at, severity FROM incidents
        WHERE tenant_id = :t AND ((created_at >= :s AND created_at < :u) OR (resolved_at >= :s AND resolved_at < :u))""",
                 t=tenant_id, s=since, u=until)
    n = max(1, int(((until - since).total_seconds() + 7 * 86400 - 1) // (7 * 86400)))
    out = [{"day": (since + timedelta(days=7 * i)).date().isoformat(), "created": 0, "resolved": 0, "critical_high": 0}
           for i in range(n)]
    for r in rows:
        if since <= r["created_at"] < until:
            b = out[min(n - 1, int((r["created_at"] - since).total_seconds() // (7 * 86400)))]
            b["created"] += 1
            b["critical_high"] += r["severity"] in ("critical", "high")
        if r["resolved_at"] and since <= r["resolved_at"] < until:
            out[min(n - 1, int((r["resolved_at"] - since).total_seconds() // (7 * 86400)))]["resolved"] += 1
    return out


def _counts(db: Session, tenant_id: uuid.UUID, since: datetime, until: datetime) -> dict[str, Any]:
    return _one(db, """
        SELECT count(*) AS incidents,
               count(*) FILTER (WHERE severity IN ('critical', 'high')) AS critical_high,
               count(DISTINCT COALESCE(NULLIF(workflow, ''), NULLIF(session, ''))) AS pipelines_failed
        FROM incidents WHERE tenant_id = :t AND created_at >= :s AND created_at < :u""",
                t=tenant_id, s=since, u=until)


def _top_causes(db: Session, tenant_id: uuid.UUID, since: datetime, until: datetime, limit: int = 5) -> list[dict[str, Any]]:
    """Root-cause categories (the investigation's, otherwise the parser's), most frequent first."""
    return _rows(db, """
        SELECT COALESCE(category, preliminary_category) AS cause, count(*) AS incidents,
               count(DISTINCT fingerprint) AS distinct_failures,
               count(*) FILTER (WHERE status <> 'resolved') AS open
        FROM incidents WHERE tenant_id = :t AND created_at >= :s AND created_at < :u
        GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT :l""", t=tenant_id, s=since, u=until, l=limit)


def _breaches_by_owner(s: dict[str, Any]) -> list[dict[str, Any]]:
    by: dict[str, dict[str, Any]] = {}
    for b in s["breaches"]:
        o = by.setdefault(b["business_owner"] or "not recorded",
                          {"owner": b["business_owner"] or "not recorded", "breaches": 0, "services": set(),
                           "pipelines": set()})
        o["breaches"] += 1
        if b["business_service"]:
            o["services"].add(b["business_service"])
        o["pipelines"].add(b["pipeline"])
    return sorted(({**o, "services": sorted(o["services"]), "pipelines": sorted(o["pipelines"])} for o in by.values()),
                  key=lambda o: (-o["breaches"], o["owner"]))


def _ai_cost(db: Session, tenant_id: uuid.UUID, since: datetime, until: datetime) -> dict[str, Any]:
    table = price_table()
    total, unpriced, calls = 0.0, 0, 0
    for r in _rows(db, """
        SELECT model, count(*) AS calls, COALESCE(sum(input_tokens), 0) AS i, COALESCE(sum(output_tokens), 0) AS o
        FROM ai_usage_events WHERE tenant_id = :t AND created_at >= :s AND created_at < :u GROUP BY 1""",
                   t=tenant_id, s=since, u=until):
        calls += r["calls"]
        c = estimate_usd(r["model"], r["i"], r["o"], table)
        if c is None:
            unpriced += r["calls"]
        else:
            total += c
    return {"calls": calls, "estimated_cost_usd": round(total, 2), "unpriced_calls": unpriced,
            "note": "Estimated at Anthropic list prices from recorded token counts; the invoice is authoritative."}


def build(db: Session, tenant_id: uuid.UUID, view: str, days: int, include_cost: bool,
          now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    prev_since = since - timedelta(days=days)
    cur = sla_service.summary(db, tenant_id, since, now, now)
    prev = sla_service.summary(db, tenant_id, prev_since, since, now)
    c_now, c_prev = _counts(db, tenant_id, since, now), _counts(db, tenant_id, prev_since, since)
    sla_now, sla_prev = _sla_block(cur), _sla_block(prev)

    headline = {
        "incidents": _change(c_now["incidents"], c_prev["incidents"]),
        "critical_high": _change(c_now["critical_high"], c_prev["critical_high"]),
        "mttd_minutes": _change(sla_now["mttd"]["mean_minutes"], sla_prev["mttd"]["mean_minutes"]),
        "mttr_minutes": _change(sla_now["mttr"]["mean_minutes"], sla_prev["mttr"]["mean_minutes"]),
        "sla_breaches": _change(sla_now["breached"], sla_prev["breached"]) if cur["configured_slas"] else None,
        "sla_compliance_pct": _change(sla_now["compliance_pct"], sla_prev["compliance_pct"]) if cur["configured_slas"] else None,
        "recovered_before_deadline": _change(sla_now["recovered_before_deadline"], sla_prev["recovered_before_deadline"])
        if cur["configured_slas"] else None,
        "repeat_rate_pct": _change(sla_now["repeat_failures"]["rate_pct"], sla_prev["repeat_failures"]["rate_pct"]),
    }
    not_measured = [NOT_MEASURED_AVOIDED]
    if not cur["configured_slas"]:
        not_measured.insert(0, {"metric": "SLA breaches and compliance",
                                "reason": "No SLA is configured yet. Add one per pipeline under SLA & Business Impact."})

    out: dict[str, Any] = {
        "view": view, "title": VIEW_TITLES[view],
        "window": {"days": days, "since": since, "until": now, "previous_since": prev_since},
        "headline": headline,
        "sla": sla_now,
        "failure_trend": _weekly(db, tenant_id, since, now),
        "top_recurring_causes": _top_causes(db, tenant_id, since, now),
        "top_recurring_codes": patterns.list_patterns(db, tenant_id, days, now=now, limit=5),
        "definitions": {
            **sla_service.DEFINITIONS,
            "comparison": f"Each figure is compared with the previous {days} days.",
            "recovered_before_deadline": "Failures on pipelines with an SLA whose data was delivered again before the "
                                         "SLA deadline (SLA status 'met').",
            "causes": "Root-cause category from the latest investigation, or the parser's preliminary category when "
                      "there is none.",
        },
    }

    if view == "cio":
        out["business_impact"] = {"breaches_by_owner": _breaches_by_owner(cur),
                                  "pipelines_failed": _change(c_now["pipelines_failed"], c_prev["pipelines_failed"])}
        if include_cost:
            out["ai_cost"] = {"current": _ai_cost(db, tenant_id, since, now), "previous": _ai_cost(db, tenant_id, prev_since, since)}
        not_measured += [NOT_MEASURED_MONEY, NOT_MEASURED_SUCCESS]

    elif view == "platform":
        p = {"t": tenant_id, "s": since, "u": now}
        out["by_platform"] = _rows(db, """
            SELECT platform, count(*) AS incidents, count(*) FILTER (WHERE status <> 'resolved') AS open,
                   count(DISTINCT fingerprint) AS distinct_failures,
                   count(DISTINCT COALESCE(NULLIF(workflow, ''), NULLIF(session, ''))) AS pipelines
            FROM incidents WHERE tenant_id = :t AND created_at >= :s AND created_at < :u GROUP BY 1 ORDER BY 2 DESC""", **p)
        out["repeat_pipelines"] = sorted((x for x in cur["pipelines"] if x["repeat_failures"]),
                                         key=lambda x: (-x["repeat_failures"], -x["incidents"]))[:10]
        out["root_cause_quality"] = _rows(db, """
            SELECT COALESCE(a.result -> 'root_cause' ->> 'evidence_status', 'not investigated') AS evidence_status,
                   count(*) AS incidents
            FROM incidents i
            LEFT JOIN LATERAL (SELECT result FROM analyses WHERE incident_id = i.id AND status = 'succeeded'
                               ORDER BY created_at DESC LIMIT 1) a ON true
            WHERE i.tenant_id = :t AND i.created_at >= :s AND i.created_at < :u GROUP BY 1 ORDER BY 2 DESC""", **p)
        out["fix_coverage"] = _one(db, """
            WITH f AS (SELECT fingerprint, bool_or(resolution_notes IS NOT NULL) AS has_fix FROM incidents
                       WHERE tenant_id = :t AND created_at >= :s AND created_at < :u AND fingerprint IS NOT NULL
                       GROUP BY 1 HAVING count(*) > 1)
            SELECT count(*) AS repeating_failures, count(*) FILTER (WHERE has_fix) AS with_recorded_fix FROM f""", **p)
        not_measured += [NOT_MEASURED_SUCCESS]

    else:  # operations
        p = {"t": tenant_id, "now": now}
        out["now"] = {
            **_one(db, """
                SELECT count(*) FILTER (WHERE status <> 'resolved') AS open,
                       count(*) FILTER (WHERE status <> 'resolved' AND severity IN ('critical', 'high')) AS open_critical_high,
                       count(*) FILTER (WHERE status <> 'resolved' AND created_at < :now - interval '24 hours') AS open_over_24h,
                       count(*) FILTER (WHERE status <> 'resolved' AND created_at < :now - interval '7 days') AS open_over_7d,
                       count(*) FILTER (WHERE status IN ('new', 'analysis_failed')) AS not_investigated
                FROM incidents WHERE tenant_id = :t""", **p),
            "sla_breached_open": sum(1 for x in cur["open_on_sla_pipelines"] if x["status"] == "breached"),
            "sla_at_risk": sum(1 for x in cur["open_on_sla_pipelines"] if x["status"] == "at_risk"),
            "escalations_due": sum(len(x["escalations_due"]) for x in cur["open_on_sla_pipelines"]),
            "awaiting_approval": _one(db, "SELECT count(*) AS n FROM remediation_actions WHERE tenant_id = :t AND status = 'proposed'",
                                      t=tenant_id)["n"],
        }
        out["at_risk"] = [x for x in cur["open_on_sla_pipelines"] if x["status"] in ("breached", "at_risk")][:10]
        out["by_source"] = _rows(db, """
            SELECT source, count(*) AS incidents FROM incidents
            WHERE tenant_id = :t AND created_at >= :s AND created_at < :u GROUP BY 1 ORDER BY 2 DESC""",
                                 t=tenant_id, s=since, u=now)
        out["mttr_by_pipeline"] = sorted((x for x in cur["pipelines"] if x["mttr_minutes"] is not None),
                                         key=lambda x: -x["mttr_minutes"])[:10]
        not_measured += [NOT_MEASURED_SUCCESS]

    out["not_measured"] = not_measured
    return out
