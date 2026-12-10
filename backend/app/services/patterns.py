"""Pattern intelligence: what a repeated error code has done over a period.

Plain counting only, no AI and no forecasting. For one error code (an Informatica code such as
RR_4036, or a code from the system underneath, such as ORA-12541, wherever it appears in the
primary error) CrossSight reports:

* frequency trend: occurrences per day or per week, zero-filled, and the first half of the
  period compared with the second half;
* affected jobs: the workflows, sessions and IICS tasks that hit it;
* affected systems: the repositories, Integration Services, Secure Agents, runtime environments
  and database connections named in those runs' logs, and the business services recorded on
  the pipelines' SLAs;
* recurring owner: the business owner recorded on the SLAs of the affected pipelines. Pipelines
  without an SLA have no recorded owner, and the count of their incidents is reported as such.

An incident counts once per code, however many times the code appears in its log.
"""

from __future__ import annotations

import json
import statistics
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import sla as sla_service

PIPELINE = sla_service.PIPELINE_EXPR
MAX_INCIDENTS = 5000

# Run facts (app/parsing/parser.py) that name a system a job ran on or connected to.
SYSTEM_FACTS = (
    ("connection", "Database connection"),
    ("repository", "Repository"),
    ("integration_service", "Integration Service"),
    ("secure_agent", "Secure Agent"),
    ("runtime_environment", "Runtime environment"),
)

DEFINITIONS = {
    "occurrence": "An incident whose primary error code is this code, or whose primary error contains it as an "
                  "underlying database or system code (for example ORA-12541 inside RR_4036).",
    "trend": "Occurrences per day (periods up to 31 days) or per 7-day bucket counted from the start of the period, "
             "in UTC. Earlier and recent compare the first and second halves of the period.",
    "systems": "Systems named in the failed runs' own logs (repository, Integration Service, Secure Agent, runtime "
               "environment, database connection), plus the business services recorded on the pipelines' SLAs.",
    "owner": "The business owner recorded on the SLA of each affected pipeline. Pipelines without an SLA have no "
             "recorded owner.",
}

_CODES_OF = "(SELECT array_agg(DISTINCT c) FROM (SELECT i.primary_error_code AS c UNION ALL " \
            "SELECT jsonb_array_elements_text(COALESCE(i.external_codes::jsonb, '[]'::jsonb))) x WHERE c IS NOT NULL)"


_MATCH = "(i.primary_error_code = :code OR COALESCE(i.external_codes::jsonb, '[]'::jsonb) @> CAST(:code_json AS jsonb))"


def list_patterns(db: Session, tenant_id: uuid.UUID, days: int, now: datetime | None = None,
                  min_count: int = 2, limit: int = 50) -> list[dict[str, Any]]:
    """Error codes seen in at least `min_count` incidents in the period, most frequent first."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    half = now - timedelta(days=days / 2)
    rows = db.execute(text(f"""
        WITH coded AS (
          SELECT i.id, i.platform, i.status, i.created_at, {PIPELINE} AS pipeline, c.code,
                 (c.code = i.primary_error_code) AS is_primary
          FROM incidents i
          CROSS JOIN LATERAL unnest({_CODES_OF}) AS c(code)
          WHERE i.tenant_id = :t AND i.created_at >= :since AND i.created_at < :until
        )
        SELECT code, count(DISTINCT id) AS n,
               count(DISTINCT id) FILTER (WHERE created_at >= :half) AS recent,
               count(DISTINCT id) FILTER (WHERE created_at < :half) AS earlier,
               count(DISTINCT id) FILTER (WHERE status <> 'resolved') AS open,
               count(DISTINCT pipeline) AS jobs,
               array_agg(DISTINCT platform) AS platforms,
               bool_or(is_primary) AS seen_as_primary_code,
               min(created_at) AS first_seen, max(created_at) AS last_seen
        FROM coded GROUP BY code HAVING count(DISTINCT id) >= :min
        ORDER BY count(DISTINCT id) DESC, max(created_at) DESC, code LIMIT :limit
    """), {"t": tenant_id, "since": since, "until": now, "half": half, "min": min_count, "limit": limit})
    return [{**dict(r._mapping), "change": _direction(r.earlier, r.recent)} for r in rows]


def _direction(earlier: int, recent: int) -> str:
    if recent > earlier:
        return "rising"
    if recent < earlier:
        return "falling"
    return "steady"


def _buckets(since: datetime, until: datetime, days: int) -> tuple[int, list[datetime]]:
    size = 1 if days <= 31 else 7
    start = since.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    b = start
    while b < until:
        out.append(b)
        b += timedelta(days=size)
    return size, out


def pattern_detail(db: Session, tenant_id: uuid.UUID, code: str, days: int,
                   now: datetime | None = None) -> dict[str, Any] | None:
    """Everything CrossSight can count about one error code in the period. None when the code did
    not occur in the period."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    half = now - timedelta(days=days / 2)
    p = {"t": tenant_id, "since": since, "until": now, "code": code, "code_json": json.dumps([code]),
         "limit": MAX_INCIDENTS}
    rows = [dict(r._mapping) for r in db.execute(text(f"""
        SELECT i.id, i.title, i.platform, i.status, i.severity, i.created_at, i.resolved_at, i.resolution_notes,
               i.primary_error_code, i.workflow, i.session, i.mapping, i.folder, i.facts, {PIPELINE} AS pipeline
        FROM incidents i
        WHERE i.tenant_id = :t AND i.created_at >= :since AND i.created_at < :until AND {_MATCH}
        ORDER BY i.created_at LIMIT :limit
    """), p)]
    if not rows:
        return None

    # --- frequency trend
    size, starts = _buckets(since, now, days)
    counts = [0] * len(starts)
    for r in rows:
        idx = int((r["created_at"] - starts[0]).total_seconds() // (size * 86400))
        if 0 <= idx < len(counts):
            counts[idx] += 1
    series = [{"day": s.date().isoformat(), "occurrences": c} for s, c in zip(starts, counts)]
    earlier = sum(1 for r in rows if r["created_at"] < half)
    recent = len(rows) - earlier
    gaps = [(b["created_at"] - a["created_at"]).total_seconds() / 86400 for a, b in zip(rows, rows[1:])]
    busiest = max(series, key=lambda x: x["occurrences"])

    # --- affected jobs
    jobs: dict[tuple[str, str | None], dict[str, Any]] = {}
    for r in rows:
        key = (r["platform"], r["pipeline"])
        j = jobs.setdefault(key, {"platform": r["platform"], "pipeline": r["pipeline"], "incidents": 0, "open": 0,
                                  "sessions": set(), "mappings": set(), "folders": set(), "last_seen": r["created_at"],
                                  "latest_incident_id": str(r["id"])})
        j["incidents"] += 1
        j["open"] += r["status"] != "resolved"
        for k, col in (("sessions", "session"), ("mappings", "mapping"), ("folders", "folder")):
            if r[col] and r[col] != r["pipeline"]:
                j[k].add(r[col])
        if r["created_at"] >= j["last_seen"]:
            j["last_seen"], j["latest_incident_id"] = r["created_at"], str(r["id"])

    # --- SLA owners and business services of the affected pipelines
    pols = sla_service.policies(db, tenant_id, enabled_only=False)
    owners: dict[str, dict[str, Any]] = {}
    services: Counter[str] = Counter()
    unowned = 0
    for (platform, pipeline), j in jobs.items():
        pol = pols.get((platform, pipeline)) if pipeline else None
        j["business_owner"] = pol.business_owner if pol and pol.business_owner else None
        j["business_service"] = pol.business_service if pol and pol.business_service else None
        j["criticality"] = pol.criticality if pol else None
        j["has_sla"] = pol is not None
        if j["business_owner"]:
            o = owners.setdefault(j["business_owner"], {"owner": j["business_owner"],
                                                        "email": pol.business_owner_email, "pipelines": [],
                                                        "incidents": 0})
            o["pipelines"].append(pipeline)
            o["incidents"] += j["incidents"]
        else:
            unowned += j["incidents"]
        if j["business_service"]:
            services[j["business_service"]] += j["incidents"]
    owner_list = sorted(owners.values(), key=lambda o: (-o["incidents"], o["owner"]))
    recurring_owner = owner_list[0] if owner_list and (len(owner_list) == 1 or owner_list[0]["incidents"] > owner_list[1]["incidents"]) else None

    job_list = []
    for j in jobs.values():
        job_list.append({**j, "sessions": sorted(j["sessions"]), "mappings": sorted(j["mappings"]),
                         "folders": sorted(j["folders"])})
    job_list.sort(key=lambda j: (-j["incidents"], -j["open"], j["pipeline"] or ""))

    # --- affected systems, from the runs' own facts
    systems: dict[tuple[str, str], int] = Counter()
    for r in rows:
        facts = r["facts"] or {}
        for key, label in SYSTEM_FACTS:
            if facts.get(key):
                systems[(label, facts[key])] += 1
    system_list = [{"kind": k, "name": n, "incidents": c} for (k, n), c in systems.items()]
    system_list.sort(key=lambda s: (-s["incidents"], s["kind"], s["name"]))
    platforms = Counter(r["platform"] for r in rows)

    # --- fixes recorded for this code, and whether it came back after the last one
    fixed = [r for r in rows if r["resolution_notes"] and r["resolved_at"]]
    last_fix = max(fixed, key=lambda r: r["resolved_at"]) if fixed else None
    after_fix = sum(1 for r in rows if last_fix and r["created_at"] > last_fix["resolved_at"])
    fixes = []
    seen_notes: set[str] = set()
    for r in sorted(fixed, key=lambda r: r["resolved_at"], reverse=True):
        note = r["resolution_notes"].strip()
        if note.lower() not in seen_notes:
            seen_notes.add(note.lower())
            fixes.append({"incident_id": str(r["id"]), "title": r["title"], "resolved_at": r["resolved_at"], "fix": note})
        if len(fixes) == 3:
            break

    return {
        "code": code,
        "window": {"days": days, "since": since, "until": now, "half": half},
        "occurrences": len(rows),
        "truncated": len(rows) >= MAX_INCIDENTS,
        "as_primary_code": sum(1 for r in rows if r["primary_error_code"] == code),
        "as_underlying_code": sum(1 for r in rows if r["primary_error_code"] != code),
        "open": sum(1 for r in rows if r["status"] != "resolved"),
        "resolved": sum(1 for r in rows if r["status"] == "resolved"),
        "first_seen": rows[0]["created_at"],
        "last_seen": rows[-1]["created_at"],
        "trend": {
            "bucket_days": size,
            "series": series,
            "earlier": earlier,
            "recent": recent,
            "change": _direction(earlier, recent),
            "busiest_bucket": busiest if busiest["occurrences"] else None,
            "median_days_between": round(statistics.median(gaps), 1) if gaps else None,
        },
        "platforms": [{"platform": k, "incidents": v} for k, v in platforms.most_common()],
        "affected_jobs": job_list,
        "affected_systems": system_list,
        "business_services": [{"service": k, "incidents": v} for k, v in services.most_common()],
        "owners": owner_list,
        "recurring_owner": recurring_owner,
        "incidents_without_owner": unowned,
        "fixes": fixes,
        "occurrences_after_last_fix": after_fix if last_fix else None,
        "incidents": [
            {"id": str(r["id"]), "title": r["title"], "status": r["status"], "severity": r["severity"],
             "platform": r["platform"], "pipeline": r["pipeline"], "created_at": r["created_at"],
             "primary_error_code": r["primary_error_code"]}
            for r in reversed(rows[-50:])
        ],
        "definitions": DEFINITIONS,
    }


def codes_for(primary_code: str | None, external_codes: list[str] | None) -> list[str]:
    """The pattern keys of one incident: its primary code and its underlying codes."""
    out = [c for c in [primary_code, *(external_codes or [])] if c]
    return list(dict.fromkeys(out))


def summary_line(d: dict[str, Any]) -> str:
    """One plain sentence about a pattern, for reports and the copilot."""
    t = d["trend"]
    jobs = len([j for j in d["affected_jobs"] if j["pipeline"]])
    s = (f"{d['code']} appeared in {d['occurrences']} incident{'s' if d['occurrences'] != 1 else ''} in the last "
         f"{d['window']['days']} days ({t['earlier']} in the first half, {t['recent']} in the second), "
         f"across {jobs} job{'s' if jobs != 1 else ''}.")
    if d["recurring_owner"]:
        s += f" Most affected business owner: {d['recurring_owner']['owner']}."
    return s

