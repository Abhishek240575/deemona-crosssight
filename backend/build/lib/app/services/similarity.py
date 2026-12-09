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


_SQL = text(
    """
    SELECT id, title, status, platform, COALESCE(category, preliminary_category) AS category,
           primary_error_code, primary_error_message, resolution_notes, created_at,
           similarity(normalized_error, :ne) AS sim,
           (fingerprint = :fp) AS exact
    FROM incidents
    WHERE id <> :id
      AND tenant_id = :tenant
      AND normalized_error IS NOT NULL
      AND (fingerprint = :fp OR similarity(normalized_error, :ne) >= :threshold)
    ORDER BY exact DESC, (resolution_notes IS NOT NULL) DESC, sim DESC, created_at DESC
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
