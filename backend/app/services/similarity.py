"""Similar-incident lookup.

Two signals, both deterministic and explainable:
  * exact: same error fingerprint (same platform, Informatica code, external codes and
    normalised message), i.e. the same failure recurring;
  * fuzzy: PostgreSQL trigram similarity between normalised primary-error texts, which
    catches the same failure on a different object or with slightly different wording.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Incident


@dataclass
class SimilarIncident:
    id: uuid.UUID
    title: str
    status: str
    platform: str
    category: str | None
    primary_error_code: str | None
    primary_error_message: str | None
    resolution_notes: str | None
    created_at: str
    similarity: float
    exact_match: bool
    # How that incident was really resolved, when an engineer recorded it (see services/rca.py).
    confirmed_root_cause: str | None = None
    cause_verified: bool = False
    applied_solution: str | None = None
    outcome: str | None = None
    minutes_to_resolve: int | None = None


_SQL = text(
    """
    SELECT i.id, title, status, platform, COALESCE(category, preliminary_category) AS category,
           primary_error_code, primary_error_message, resolution_notes, i.created_at,
           r.confirmed_root_cause, r.cause_verified, r.applied_solution, r.outcome, r.minutes_to_resolve,
           similarity(normalized_error, :ne) AS sim,
           (fingerprint = :fp) AS exact
    FROM incidents i
    LEFT JOIN LATERAL (SELECT * FROM incident_resolutions WHERE incident_id = i.id
                       ORDER BY created_at DESC LIMIT 1) r ON true
    WHERE i.id <> :id
      AND i.tenant_id = :tenant
      AND normalized_error IS NOT NULL
      AND (fingerprint = :fp OR similarity(normalized_error, :ne) >= :threshold)
    ORDER BY exact DESC, (COALESCE(r.outcome, '') = 'worked') DESC, (resolution_notes IS NOT NULL) DESC, sim DESC, i.created_at DESC
    LIMIT :limit
    """
)


def find_similar(db: Session, incident: Incident, limit: int | None = None) -> list[SimilarIncident]:
    if not incident.normalized_error:
        return []
    settings = get_settings()
    rows = db.execute(
        _SQL,
        {
            "ne": incident.normalized_error,
            "fp": incident.fingerprint or "",
            "id": incident.id,
            "tenant": incident.tenant_id,
            "threshold": settings.similarity_threshold,
            "limit": limit or settings.similar_limit,
        },
    ).all()
    return [
        SimilarIncident(
            id=r.id,
            title=r.title,
            status=r.status,
            platform=r.platform,
            category=r.category,
            primary_error_code=r.primary_error_code,
            primary_error_message=r.primary_error_message,
            resolution_notes=r.resolution_notes,
            created_at=r.created_at.isoformat(),
            similarity=1.0 if r.exact else round(float(r.sim), 3),
            exact_match=bool(r.exact),
            confirmed_root_cause=r.confirmed_root_cause,
            cause_verified=bool(r.cause_verified),
            applied_solution=r.applied_solution,
            outcome=r.outcome,
            minutes_to_resolve=r.minutes_to_resolve,
        )
        for r in rows
    ]


def recurrence_count(db: Session, incident: Incident) -> int:
    if not incident.fingerprint:
        return 0
    return db.execute(
        text("SELECT count(*) FROM incidents WHERE fingerprint = :fp AND id <> :id AND tenant_id = :tenant"),
        {"fp": incident.fingerprint, "id": incident.id, "tenant": incident.tenant_id},
    ).scalar_one()
