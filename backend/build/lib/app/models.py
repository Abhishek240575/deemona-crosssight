from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


JsonType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class Connector(Base):
    """A configured source system. Holds non-secret settings only; the password is read
    at call time from the environment variable named in `secret_env`."""

    __tablename__ = "connectors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    platform: Mapped[str] = mapped_column(String(20))  # iics
    config: Mapped[dict] = mapped_column(JsonType, default=dict)  # login_url, username
    secret_env: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(300))
    platform: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(30))  # upload | iics_api | paste
    status: Mapped[str] = mapped_column(String(20), default="new")  # new|analyzing|analyzed|analysis_failed|resolved
    connector_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("connectors.id"), nullable=True)
    external_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)  # e.g. IICS activity log id

    # Facts from parsing / source metadata
    workflow: Mapped[str | None] = mapped_column(String(300), nullable=True)
    session: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mapping: Mapped[str | None] = mapped_column(String(300), nullable=True)
    folder: Mapped[str | None] = mapped_column(String(300), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    occurred_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    facts: Mapped[dict] = mapped_column(JsonType, default=dict)

    # Log and parse result
    log_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    raw_log: Mapped[str] = mapped_column(Text)
    log_format: Mapped[str] = mapped_column(String(40))
    total_lines: Mapped[int] = mapped_column(Integer, default=0)

    # Deterministic triage
    primary_evidence_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    primary_error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    primary_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_codes: Mapped[list] = mapped_column(JsonType, default=list)
    preliminary_category: Mapped[str] = mapped_column(String(60), default="unknown")
    fingerprint: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    normalized_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Latest analysis (full history in `analyses`)
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    category: Mapped[str | None] = mapped_column(String(60), nullable=True)
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Resolution, feeds future similar-incident lookups
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    events: Mapped[list[LogEventRow]] = relationship(
        back_populates="incident", cascade="all, delete-orphan", order_by="LogEventRow.line_start"
    )
    analyses: Mapped[list[Analysis]] = relationship(
        back_populates="incident", cascade="all, delete-orphan", order_by="Analysis.created_at.desc()"
    )


class LogEventRow(Base):
    __tablename__ = "log_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    evidence_id: Mapped[str] = mapped_column(String(20))
    line_start: Mapped[int] = mapped_column(Integer)
    line_end: Mapped[int] = mapped_column(Integer)
    severity: Mapped[str] = mapped_column(String(10))
    code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    timestamp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    thread: Mapped[str | None] = mapped_column(String(200), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    external_codes: Mapped[list] = mapped_column(JsonType, default=list)

    incident: Mapped[Incident] = relationship(back_populates="events")

    __table_args__ = (Index("ix_log_events_incident_evidence", "incident_id", "evidence_id", unique=True),)


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20))  # succeeded | failed
    model: Mapped[str] = mapped_column(String(60))
    result: Mapped[dict | None] = mapped_column(JsonType, nullable=True)
    validation_warnings: Mapped[list] = mapped_column(JsonType, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    similar_incident_ids: Mapped[list] = mapped_column(JsonType, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    incident: Mapped[Incident] = relationship(back_populates="analyses")
