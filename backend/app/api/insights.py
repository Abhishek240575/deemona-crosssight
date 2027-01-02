"""Investigations, Pipelines and Incident Intelligence: views over incidents and analyses that
CrossSight already records. Everything is tenant-scoped and computed at request time."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.deps import AuthContext, require
from ..security.rbac import Perm
from ..services import patterns, rca

router = APIRouter(prefix="/api", tags=["insights"])

OBJECT = "COALESCE(NULLIF(i.workflow, ''), NULLIF(i.session, ''))"


def _rows(db: Session, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


# --- Investigations --------------------------------------------------------------------------------

@router.get("/investigations")
def list_investigations(
    status: str | None = Query(None, pattern="^(succeeded|failed)$"),
    evidence_status: str | None = None,
    category: str | None = None,
    latest_only: bool = False,
    days: int = Query(90, ge=1, le=3650),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    where = ["i.tenant_id = :t", "a.created_at >= :since"]
    p: dict[str, Any] = {"t": ctx.tenant_id, "since": _since(days), "limit": limit, "offset": offset}
    if status:
        where.append("a.status = :status")
        p["status"] = status
    if evidence_status:
        where.append("a.result -> 'root_cause' ->> 'evidence_status' = :ev")
        p["ev"] = evidence_status
    if category:
        where.append("a.result ->> 'category' = :cat")
        p["cat"] = category
    if latest_only:
        where.append("a.id = (SELECT id FROM analyses WHERE incident_id = i.id ORDER BY created_at DESC LIMIT 1)")
    cond = " AND ".join(where)
    base = f"FROM analyses a JOIN incidents i ON i.id = a.incident_id WHERE {cond}"
    total = db.execute(text(f"SELECT count(*) {base}"), p).scalar_one()
    rows = _rows(
        db,
        f"""
        SELECT a.id, a.incident_id, i.title AS incident_title, i.platform, a.status, a.model, a.created_at,
               a.input_tokens, a.output_tokens, a.error,
               a.result ->> 'severity' AS severity, a.result ->> 'category' AS category,
               a.result ->> 'summary' AS summary,
               a.result -> 'root_cause' ->> 'evidence_status' AS evidence_status,
               a.result -> 'root_cause' ->> 'statement' AS root_cause,
               jsonb_array_length(COALESCE(a.result -> 'alternatives', '[]'::jsonb)) AS alternatives,
               COALESCE((a.result -> 'human_review' ->> 'required')::boolean, false) AS needs_review,
               (SELECT count(*) FROM analyses x WHERE x.incident_id = a.incident_id) AS runs_for_incident,
               (SELECT count(*) FROM analyses x WHERE x.incident_id = a.incident_id AND x.created_at < a.created_at) + 1 AS run_number
        {base}
        ORDER BY a.created_at DESC LIMIT :limit OFFSET :offset
        """,
        **p,
    )
    summary = _rows(
        db,
        f"""
        SELECT count(*) AS total, count(*) FILTER (WHERE a.status = 'succeeded') AS succeeded,
               count(*) FILTER (WHERE a.status = 'failed') AS failed,
               count(*) FILTER (WHERE a.result -> 'root_cause' ->> 'evidence_status' = 'confirmed') AS confirmed,
               count(*) FILTER (WHERE COALESCE((a.result -> 'human_review' ->> 'required')::boolean, false)) AS needs_review,
               count(DISTINCT a.incident_id) AS incidents
        {base}
        """,
        **p,
    )[0]
    return {"items": rows, "total": total, "summary": summary}


# --- Pipelines -------------------------------------------------------------------------------------

@router.get("/pipelines")
def list_pipelines(
    days: int = Query(90, ge=1, le=3650),
    q: str | None = None,
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    p: dict[str, Any] = {"t": ctx.tenant_id, "since": _since(days)}
    extra = ""
    if q:
        extra = f"AND {OBJECT} ILIKE :q"
        p["q"] = f"%{q}%"
    rows = _rows(
        db,
        f"""
        SELECT {OBJECT} AS name, i.platform, count(*) AS incidents,
               count(*) FILTER (WHERE i.status <> 'resolved') AS open,
               count(*) FILTER (WHERE i.severity IN ('critical', 'high')) AS critical_high,
               count(DISTINCT i.fingerprint) AS distinct_failures,
               min(i.created_at) AS first_seen, max(i.created_at) AS last_seen,
               mode() WITHIN GROUP (ORDER BY COALESCE(i.category, i.preliminary_category)) AS top_category,
               mode() WITHIN GROUP (ORDER BY i.primary_error_code) AS top_error_code,
               array_agg(DISTINCT NULLIF(i.folder, '')) FILTER (WHERE NULLIF(i.folder, '') IS NOT NULL) AS folders
        FROM incidents i
        WHERE i.tenant_id = :t AND i.created_at >= :since AND {OBJECT} IS NOT NULL {extra}
        GROUP BY 1, 2 ORDER BY count(*) FILTER (WHERE i.status <> 'resolved') DESC, count(*) DESC, 1
        """,
        **p,
    )
    unnamed = db.execute(
        text(f"SELECT count(*) FROM incidents i WHERE i.tenant_id = :t AND i.created_at >= :since AND {OBJECT} IS NULL"),
        {"t": ctx.tenant_id, "since": p["since"]},
    ).scalar_one()
    return {
        "items": rows,
        "incidents_without_pipeline_name": unnamed,
        "note": "Pipelines are the workflows, sessions and IICS tasks named in incident logs. CrossSight sees only "
                "failed runs, so pipelines that never failed are not listed and success rates are not available.",
    }


@router.get("/pipelines/detail")
def pipeline_detail(
    name: str,
    platform: str,
    days: int = Query(365, ge=1, le=3650),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    p = {"t": ctx.tenant_id, "since": _since(days), "name": name, "platform": platform}
    scope = f"i.tenant_id = :t AND i.created_at >= :since AND i.platform = :platform AND {OBJECT} = :name"
    incidents = _rows(
        db,
        f"""
        SELECT i.id, i.title, i.status, i.severity, COALESCE(i.category, i.preliminary_category) AS category,
               i.primary_error_code, i.fingerprint, i.created_at, i.resolved_at, i.session, i.mapping
        FROM incidents i WHERE {scope} ORDER BY i.created_at DESC LIMIT 500
        """,
        **p,
    )
    if not incidents:
        raise HTTPException(404, "No incidents for this pipeline in the period.")
    failures = _rows(
        db,
        f"""
        SELECT i.fingerprint, i.primary_error_code AS code, count(*) AS n, max(i.created_at) AS last_seen,
               (array_agg(i.title ORDER BY i.created_at DESC))[1] AS title,
               (array_agg(i.resolution_notes ORDER BY i.resolved_at DESC NULLS LAST))[1] AS fix
        FROM incidents i WHERE {scope} AND i.fingerprint IS NOT NULL
        GROUP BY 1, 2 ORDER BY 3 DESC, 4 DESC
        """,
        **p,
    )
    categories = _rows(
        db,
        f"SELECT COALESCE(i.category, i.preliminary_category) AS key, count(*) AS count FROM incidents i "
        f"WHERE {scope} GROUP BY 1 ORDER BY 2 DESC",
        **p,
    )
    return {"name": name, "platform": platform, "incidents": incidents, "failures": failures, "categories": categories}


# --- Knowledge base --------------------------------------------------------------------------------

@router.get("/knowledge-base")
def knowledge_base(
    q: str | None = Query(None, max_length=200),
    outcome: str | None = Query(None, pattern="^(worked|partly_worked|did_not_work|not_verified)$"),
    limit: int = Query(100, ge=1, le=500),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    """How this tenant's incidents were really resolved, next to what CrossSight had suggested."""
    return rca.knowledge_base(db, ctx.tenant_id, q, outcome, limit)


# --- Incident Intelligence --------------------------------------------------------------------------

@router.get("/intelligence")
def intelligence(
    days: int = Query(90, ge=14, le=730),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    half = now - timedelta(days=days / 2)
    p = {"t": ctx.tenant_id, "since": since, "half": half}

    # Open incidents whose failure has been fixed before: the recorded fix is the first thing to try.
    known_fixes = _rows(
        db,
        """
        SELECT i.id, i.title, i.created_at, i.primary_error_code, i.severity,
               r.id AS fixed_incident_id, r.title AS fixed_title, r.resolved_at AS fixed_at, r.resolution_notes AS fix
        FROM incidents i
        JOIN LATERAL (SELECT id, title, resolved_at, resolution_notes FROM incidents r
                      WHERE r.tenant_id = i.tenant_id AND r.fingerprint = i.fingerprint AND r.id <> i.id
                        AND r.resolution_notes IS NOT NULL
                      ORDER BY r.resolved_at DESC LIMIT 1) r ON true
        WHERE i.tenant_id = :t AND i.status <> 'resolved' AND i.fingerprint IS NOT NULL
        ORDER BY i.created_at DESC LIMIT 50
        """,
        **p,
    )
    repeating = _rows(
        db,
        """
        SELECT fingerprint, count(*) AS n, min(created_at) AS first_seen, max(created_at) AS last_seen,
               count(*) FILTER (WHERE created_at >= :half) AS recent, count(*) FILTER (WHERE created_at < :half) AS earlier,
               count(*) FILTER (WHERE status <> 'resolved') AS open,
               count(DISTINCT COALESCE(NULLIF(workflow, ''), NULLIF(session, ''))) AS pipelines,
               (array_agg(title ORDER BY created_at DESC))[1] AS title,
               (array_agg(id::text ORDER BY created_at DESC))[1] AS latest_incident_id,
               (array_agg(primary_error_code ORDER BY created_at DESC))[1] AS code,
               bool_or(resolution_notes IS NOT NULL) AS has_fix,
               bool_or(resolved_at IS NOT NULL AND resolution_notes IS NOT NULL)
                 AND max(created_at) > max(resolved_at) FILTER (WHERE resolution_notes IS NOT NULL) AS recurred_after_fix
        FROM incidents WHERE tenant_id = :t AND created_at >= :since AND fingerprint IS NOT NULL
        GROUP BY fingerprint HAVING count(*) > 1 ORDER BY count(*) DESC, max(created_at) DESC LIMIT 25
        """,
        **p,
    )
    trends = _rows(
        db,
        """
        SELECT COALESCE(category, preliminary_category) AS category,
               count(*) FILTER (WHERE created_at < :half) AS earlier,
               count(*) FILTER (WHERE created_at >= :half) AS recent
        FROM incidents WHERE tenant_id = :t AND created_at >= :since
        GROUP BY 1 ORDER BY (count(*) FILTER (WHERE created_at >= :half)) - (count(*) FILTER (WHERE created_at < :half)) DESC, 1
        """,
        **p,
    )
    codes = _rows(
        db,
        """
        SELECT primary_error_code AS code, platform, count(*) AS n,
               count(*) FILTER (WHERE created_at >= :half) AS recent, count(*) FILTER (WHERE created_at < :half) AS earlier,
               count(DISTINCT COALESCE(NULLIF(workflow, ''), NULLIF(session, ''))) AS pipelines
        FROM incidents WHERE tenant_id = :t AND created_at >= :since AND primary_error_code IS NOT NULL
        GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT 20
        """,
        **p,
    )
    weak = _rows(
        db,
        """
        SELECT i.id, i.title, i.created_at, a.result -> 'root_cause' ->> 'evidence_status' AS evidence_status,
               a.result -> 'missing_information' AS missing
        FROM incidents i
        JOIN LATERAL (SELECT result FROM analyses WHERE incident_id = i.id AND status = 'succeeded'
                      ORDER BY created_at DESC LIMIT 1) a ON true
        WHERE i.tenant_id = :t AND i.status <> 'resolved'
          AND a.result -> 'root_cause' ->> 'evidence_status' IN ('possible', 'insufficient_evidence')
        ORDER BY i.created_at DESC LIMIT 25
        """,
        **p,
    )
    return {
        "window": {"days": days, "since": since, "half": half},
        "known_fixes_for_open_incidents": known_fixes,
        "repeating_failures": repeating,
        "category_trends": trends,
        "error_codes": codes,
        "open_with_weak_evidence": weak,
        "notes": [
            "Two incidents are the same failure when their error fingerprints match (platform, error code, external "
            "codes and normalised message).",
            f"Trends compare the first and second halves of the last {days} days.",
        ],
    }


# --- Pattern intelligence ----------------------------------------------------------------------------

@router.get("/intelligence/patterns")
def list_error_patterns(
    days: int = Query(60, ge=7, le=730),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    """Error codes that occurred in two or more incidents in the period."""
    return {"window": {"days": days}, "items": patterns.list_patterns(db, ctx.tenant_id, days),
            "definitions": patterns.DEFINITIONS}


@router.get("/intelligence/patterns/detail")
def error_pattern_detail(
    code: str = Query(..., min_length=1, max_length=200),
    days: int = Query(60, ge=7, le=730),
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    """Frequency trend, affected jobs, affected systems and recurring owner of one error code."""
    d = patterns.pattern_detail(db, ctx.tenant_id, code.strip(), days)
    if d is None:
        raise HTTPException(404, f"{code.strip()} did not occur in the last {days} days.")
    return d
