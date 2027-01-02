from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    ForeignKeyConstraint,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


JsonType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


# Roles, most privileged first. Permissions per role live in app/security/rbac.py.
ROLES = (
    "super_admin",
    "tenant_admin",
    "data_engineering_analyst",
    "etl_operations_operator",
    "change_approver",
    "read_only_auditor",
)


class Tenant(Base):
    """A customer organisation. Every incident, connector and user belongs to exactly one."""

    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)  # stored lower-case
    full_name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(40))
    # NULL means the user can only sign in through SSO.
    password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # "<issuer>|<sub>" once the user has signed in through OpenID Connect.
    oidc_subject: Mapped[str | None] = mapped_column(String(500), nullable=True, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Bumped on deactivation, role change and password change: invalidates issued tokens.
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    tenant: Mapped[Tenant] = relationship(lazy="joined")


class AuditLog(Base):
    """Append-only record of security-relevant actions. A database trigger rejects UPDATE and
    DELETE on this table."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenants.id"), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    action: Mapped[str] = mapped_column(String(80))
    outcome: Mapped[str] = mapped_column(String(20), default="success")  # success|denied|failure
    target_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    details: Mapped[dict] = mapped_column(JsonType, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_audit_logs_tenant_created", "tenant_id", "created_at"),
                      Index("ix_audit_logs_action_created", "action", "created_at"))


class RegistrationRequest(Base):
    """Someone asked for an account from the sign-in page. It is not a user: it has no tenant,
    role or token until a Super Administrator approves it, which creates the user with the
    password chosen here. Rejected and approved requests are kept as a record."""

    __tablename__ = "registration_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), index=True)  # stored lower-case
    full_name: Mapped[str] = mapped_column(String(200), default="")
    organisation: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|rejected
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    decision_note: Mapped[str] = mapped_column(String(500), default="")
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenants.id"), nullable=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    __table_args__ = (
        # One open request per e-mail address.
        Index("uq_registration_requests_pending_email", "email", unique=True,
              postgresql_where=text("status = 'pending'")),
    )


class PasswordResetToken(Base):
    """A "forgot password" link. Only the SHA-256 of the random token is stored, so the database
    alone cannot be used to reset anyone's password. Single-use and short-lived."""

    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Connector(Base):
    """A configured source system. The password is either stored encrypted
    (`secret_ciphertext`, see app/security/crypto.py) or read at call time from the
    environment variable named in `secret_env`. It is never returned by the API."""

    __tablename__ = "connectors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    platform: Mapped[str] = mapped_column(String(20))  # iics
    config: Mapped[dict] = mapped_column(JsonType, default=dict)  # login_url, username
    secret_env: Mapped[str | None] = mapped_column(String(120), nullable=True)
    secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Automatic import: CrossSight polls the activity log for failed runs (app/services/iics_poller.py).
    # Only runs that end after `auto_import_since` (when it was switched on) are imported.
    auto_import: Mapped[bool] = mapped_column(Boolean, default=False)
    poll_interval_minutes: Mapped[int] = mapped_column(Integer, default=10)
    auto_import_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_poll_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_poll_imported: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_connectors_tenant_name"),)


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(300))
    platform: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(30))  # upload | iics_api | paste | ingest_api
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
    # Set when the upload was not a text log: `raw_log` is then the text CrossSight made from it, and
    # `original_upload` is the file exactly as received.
    source_format: Mapped[str] = mapped_column(String(10), default="text")  # text | csv | json | xml
    original_upload: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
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

    # Service timeline for SLA, MTTD and MTTR, recorded by an engineer. When `failed_at` is empty the
    # failure time is read from the source (IICS activity end time, or the primary error's log
    # timestamp); see app/services/sla.py. `recovered_at` is when the data was delivered again.
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Latest Claude explanation of business impact: {"text", "model", "generated_at", "facts"}.
    impact_explanation: Mapped[dict | None] = mapped_column(JsonType, nullable=True)
    # Parsed mapping export uploaded for this incident (app/mapping/definition.py), used by the
    # mapping-design checks. The uploaded file itself is kept as a mapping version, when there is one.
    mapping_definition: Mapped[dict | None] = mapped_column(JsonType, nullable=True)
    mapping_definition_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mapping_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    # Raised by an executed "escalate incident" remediation action; 0 = not escalated.
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)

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
    kind: Mapped[str] = mapped_column(String(20), default="log")  # log | transcribed | note (see parsing/base.py)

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
    # 1 for the first investigation of an incident, then +1 for each later one.
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # The engineer feedback this attempt was asked to address (None for a plain run).
    feedback_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("analysis_feedback.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    incident: Mapped[Incident] = relationship(back_populates="analyses")
    feedback: Mapped[list[AnalysisFeedback]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan", order_by="AnalysisFeedback.created_at",
        foreign_keys="AnalysisFeedback.analysis_id",
    )

    # Not stored: set by run_analysis when the failure is worth retrying unchanged (see AnalysisError).
    transient_error = False


class AnalysisFeedback(Base):
    """An engineer's verdict on one analysis: did the proposed root cause and fix hold up?
    A rejection with a reason is what the next attempt is asked to address."""

    __tablename__ = "analysis_feedback"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    verdict: Mapped[str] = mapped_column(String(20))  # worked | partly_right | wrong | not_helpful
    reason: Mapped[str] = mapped_column(Text, default="")
    tried: Mapped[str] = mapped_column(Text, default="")  # what the engineer tried and what happened
    reinvestigation_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    analysis: Mapped[Analysis] = relationship(back_populates="feedback", foreign_keys=[analysis_id])


class RcaValidationResult(Base):
    """What an engineer found when they ran one of the validation checks of an investigation.
    Results are never edited: a later result for the same check wins."""

    __tablename__ = "rca_validation_results"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    # The investigation whose hypothesis was tested; None when only the deterministic rules had run.
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    check_key: Mapped[str] = mapped_column(String(40))
    check_text: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(20))  # confirmed | refuted | inconclusive
    finding: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        Index("ix_rca_validation_results_incident_created", "incident_id", "created_at"),
        Index("ix_rca_validation_results_tenant_created", "tenant_id", "created_at"),
    )


class IncidentResolution(Base):
    """How an incident was really resolved, next to what CrossSight had suggested. The suggestion is
    copied in when the resolution is recorded, so later investigations don't rewrite history.
    Each recording is a new row; the newest is the incident's current resolution."""

    __tablename__ = "incident_resolutions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    suggested_root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggested_evidence_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    recommended_solution: Mapped[list] = mapped_column(JsonType, default=list)
    confirmed_root_cause: Mapped[str] = mapped_column(Text)
    cause_verified: Mapped[bool] = mapped_column(Boolean, default=False)  # checked, not just believed
    cause_match: Mapped[str] = mapped_column(String(20))  # correct | partly_correct | incorrect | no_suggestion
    applied_solution: Mapped[str] = mapped_column(Text)
    solution_match: Mapped[str] = mapped_column(String(20))  # as_recommended | modified | different | no_suggestion
    outcome: Mapped[str] = mapped_column(String(20))  # worked | partly_worked | did_not_work | not_verified
    outcome_evidence: Mapped[str] = mapped_column(Text, default="")
    minutes_to_resolve: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minutes_source: Mapped[str | None] = mapped_column(String(20), nullable=True)  # engineer | logged_to_now
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        Index("ix_incident_resolutions_incident_created", "incident_id", "created_at"),
        Index("ix_incident_resolutions_tenant_created", "tenant_id", "created_at"),
    )


class AIUsageEvent(Base):
    """One Claude call. Not linked by foreign key, so deleting an incident keeps its cost."""

    __tablename__ = "ai_usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, unique=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    purpose: Mapped[str] = mapped_column(String(40), default="incident_analysis")
    model: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20))
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_ai_usage_tenant_created", "tenant_id", "created_at"),)


class PipelineSLA(Base):
    """A customer's service level for one pipeline (a workflow, session or IICS task as named in
    incident logs). Breach, risk and escalation are computed from it deterministically in
    app/services/sla.py; nothing here is inferred by AI."""

    __tablename__ = "pipeline_slas"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    platform: Mapped[str] = mapped_column(String(20))
    pipeline_name: Mapped[str] = mapped_column(String(300))
    criticality: Mapped[str] = mapped_column(String(20), default="medium")  # critical|high|medium|low
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")  # IANA name; window and deadline are local
    window_start: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"
    window_end: Mapped[str | None] = mapped_column(String(5), nullable=True)
    deadline: Mapped[str] = mapped_column(String(5))  # data must be available by "HH:MM"
    at_risk_minutes: Mapped[int] = mapped_column(Integer, default=60)
    business_owner: Mapped[str] = mapped_column(String(200), default="")
    business_owner_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    business_service: Mapped[str] = mapped_column(String(500), default="")  # what depends on the data
    # [{"trigger": "minutes_after_failure"|"minutes_before_deadline"|"on_breach", "minutes": int, "notify": str}]
    escalation_rules: Mapped[list] = mapped_column(JsonType, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "platform", "pipeline_name", name="uq_pipeline_slas_tenant_pipeline"),
    )


class TenantSSO(Base):
    """A tenant's own OpenID Connect identity provider (Okta, Microsoft Entra ID or another
    standard provider). The client secret is stored encrypted (app/security/crypto.py) and is never
    returned by the API. Users are routed to their tenant's provider by e-mail domain."""

    __tablename__ = "tenant_sso"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), unique=True)
    provider: Mapped[str] = mapped_column(String(20))  # okta | entra | oidc
    display_name: Mapped[str] = mapped_column(String(100), default="Single sign-on")
    issuer: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(300))
    client_secret_ciphertext: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(String(300), default="openid email profile")
    email_domains: Mapped[list] = mapped_column(JsonType, default=list)  # lower-case, e.g. ["acme.com"]
    groups_claim: Mapped[str] = mapped_column(String(100), default="groups")
    # {"<group name or object id>": "<role>"}; empty means roles are managed in CrossSight only.
    role_mapping: Mapped[dict] = mapped_column(JsonType, default=dict)
    auto_provision: Mapped[bool] = mapped_column(Boolean, default=False)
    sso_only: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RemediationSettings(Base):
    """Where a tenant's remediation actions are delivered. Webhook URLs (Slack, Microsoft Teams or a
    generic JSON endpoint such as a ServiceNow or Jira inbound webhook) carry secrets in their path,
    so they are stored encrypted and never returned."""

    __tablename__ = "remediation_settings"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    webhook_format: Mapped[str] = mapped_column(String(20), default="generic")  # slack | teams | generic
    support_webhook_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalation_webhook_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    ticket_webhook_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Post the result of every automatic investigation (pushed or polled logs) to the support webhook.
    notify_auto_investigations: Mapped[bool] = mapped_column(Boolean, default=False)
    # Also post when a received failure repeats an error analysed in the last 24 hours (not re-analysed).
    notify_repeats: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RemediationAction(Base):
    """One proposed remediation step. Only the fixed action types in app/services/remediation.py
    exist; nothing here can carry SQL, shell commands or configuration changes. Every action needs a
    human approval before it is executed."""

    __tablename__ = "remediation_actions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    action_type: Mapped[str] = mapped_column(String(40))
    params: Mapped[dict] = mapped_column(JsonType, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(20), default="manual")  # recommendation | manual
    status: Mapped[str] = mapped_column(String(30), default="proposed")
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    requested_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    decided_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict] = mapped_column(JsonType, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification: Mapped[dict] = mapped_column(JsonType, default=dict)
    ticket_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    events: Mapped[list[RemediationEvent]] = relationship(
        back_populates="action", cascade="all, delete-orphan", order_by="RemediationEvent.id"
    )

    __table_args__ = (UniqueConstraint("tenant_id", "ticket_number", name="uq_remediation_ticket_number"),)


class RemediationEvent(Base):
    """The execution trail of one action: proposed, approved, rejected, executing, executed, failed,
    verified... Kept with the action; security-relevant steps are also in the audit log."""

    __tablename__ = "remediation_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("remediation_actions.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    actor_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    details: Mapped[dict] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    action: Mapped[RemediationAction] = relationship(back_populates="events")


class AssistantLimit(Base):
    """Per-tenant monthly token budget for the AI Assistant, set by a Super Administrator. Tenants
    without a row use CROSSSIGHT_ASSISTANT_MONTHLY_TOKENS."""

    __tablename__ = "assistant_limits"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    monthly_token_limit: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AssistantConversation(Base):
    """A user's conversation with the AI Assistant. Visible only to that user."""

    __tablename__ = "assistant_conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Set for an Incident Copilot conversation (app/services/copilot.py); None for the general assistant.
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"),
                                                          nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    messages: Mapped[list[AssistantMessage]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="AssistantMessage.id"
    )


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assistant_conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    # [{"ref": "I1", "incident_id": "...", "title": "...", "claim": "..."}]
    citations: Mapped[list] = mapped_column(JsonType, default=list)
    details: Mapped[dict] = mapped_column(JsonType, default=dict)  # model, tokens, warnings, records considered
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversation: Mapped[AssistantConversation] = relationship(back_populates="messages")


class IngestionToken(Base):
    """A credential an ETL server uses to push failure logs to CrossSight. Only a SHA-256 hash of
    the token is stored; the token itself is shown once, when it is created. Revoking sets
    `revoked_at`; the row is kept so the ingestion history still names the token."""

    __tablename__ = "ingestion_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    token_prefix: Mapped[str] = mapped_column(String(20))  # first characters, to recognise a token in lists
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IngestionJob(Base):
    """One log pushed by an ETL server, and what CrossSight did with it. The (tenant,
    idempotency_key) pair is unique, so a retried or duplicated delivery never creates a second
    incident. Status values are listed in app/services/ingestion.py."""

    __tablename__ = "ingestion_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    token_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ingestion_tokens.id"), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    content_sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    source_metadata: Mapped[dict] = mapped_column(JsonType, default=dict)  # platform, environment, workflow...
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True)
    duplicate_of_incident_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="received")
    status_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notify_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_ingestion_jobs_tenant_key"),
        Index("ix_ingestion_jobs_tenant_created", "tenant_id", "created_at"),
        Index("ix_ingestion_jobs_status_next", "status", "next_attempt_at"),
        Index("ix_ingestion_jobs_token_created", "token_id", "created_at"),
    )


class BackgroundJob(Base):
    """Work a person started that must survive a restart (app/services/jobs.py). The process running a
    job renews `lease_until`; when that process dies the lease runs out and another one picks the job up."""

    __tablename__ = "background_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))  # incident_analysis | mapping_repair
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JsonType, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | succeeded | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_background_jobs_status_created", "status", "created_at"),)


class MappingFile(Base):
    """One uploaded export, compressed and encrypted, exactly as received. A database trigger refuses
    changes and deletes. `sha256` and `size_bytes` describe the original bytes."""

    __tablename__ = "mapping_files"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(300))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    stored_bytes: Mapped[int] = mapped_column(Integer)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "sha256", name="uq_mapping_files_tenant_sha256"),
        UniqueConstraint("id", "tenant_id", name="uq_mapping_files_id_tenant"),
    )


class MappingAsset(Base):
    """A mapping as a thing with a history: one per platform, repository, folder and name."""

    __tablename__ = "mapping_assets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    platform: Mapped[str] = mapped_column(String(20))  # powercenter
    repository: Mapped[str] = mapped_column(String(300), default="")
    folder: Mapped[str] = mapped_column(String(300), default="")
    name: Mapped[str] = mapped_column(String(300))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "platform", "repository", "folder", "name", name="uq_mapping_assets_identity"),
        UniqueConstraint("id", "tenant_id", name="uq_mapping_assets_id_tenant"),
    )


class MappingVersion(Base):
    """One state of a mapping, held in one file. Cannot be changed or deleted (database trigger)."""

    __tablename__ = "mapping_versions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version_no: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(String(20), default="original")  # original | proposed (by a repair)
    details: Mapped[dict] = mapped_column(JsonType, default=dict)  # what the export says about the mapping
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(["asset_id", "tenant_id"], ["mapping_assets.id", "mapping_assets.tenant_id"],
                             name="fk_mapping_versions_asset"),
        ForeignKeyConstraint(["file_id", "tenant_id"], ["mapping_files.id", "mapping_files.tenant_id"],
                             name="fk_mapping_versions_file"),
        UniqueConstraint("asset_id", "version_no", name="uq_mapping_versions_number"),
        UniqueConstraint("asset_id", "file_id", name="uq_mapping_versions_file"),
        UniqueConstraint("id", "tenant_id", name="uq_mapping_versions_id_tenant"),
    )


class MappingAnalysis(Base):
    """What reading a mapping version gave (app/services/mapping_index.py). This and the tables below are
    derived from the stored original and are rebuilt when `reader_version` is behind."""

    __tablename__ = "mapping_analyses"

    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    reader_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # ready | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings: Mapped[dict] = mapped_column(JsonType, default=dict)
    not_modelled: Mapped[dict] = mapped_column(JsonType, default=dict)
    findings: Mapped[list] = mapped_column(JsonType, default=list)
    analysed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class _OfVersion:
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    line: Mapped[int] = mapped_column(Integer, default=0)


class MappingTransformation(_OfVersion, Base):
    __tablename__ = "mapping_transformations"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(30))
    native_type: Mapped[str] = mapped_column(Text)
    definition: Mapped[str] = mapped_column(Text)
    defined: Mapped[bool] = mapped_column(Boolean)
    groups: Mapped[list] = mapped_column(JsonType)
    rules: Mapped[list] = mapped_column(JsonType)
    properties: Mapped[dict] = mapped_column(JsonType)


class MappingPort(_OfVersion, Base):
    __tablename__ = "mapping_ports"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    transformation_id: Mapped[int] = mapped_column(ForeignKey("mapping_transformations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Text)
    is_input: Mapped[bool] = mapped_column(Boolean)
    is_output: Mapped[bool] = mapped_column(Boolean)
    is_variable: Mapped[bool] = mapped_column(Boolean)
    datatype: Mapped[str] = mapped_column(Text)
    precision: Mapped[int] = mapped_column(BigInteger)
    scale: Mapped[int] = mapped_column(BigInteger)
    nullable: Mapped[bool] = mapped_column(Boolean)
    default: Mapped[str] = mapped_column(Text)
    expression: Mapped[str] = mapped_column(Text)
    group: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    fed_by: Mapped[list] = mapped_column(JsonType)


class MappingLink(_OfVersion, Base):
    __tablename__ = "mapping_links"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    from_transformation: Mapped[str] = mapped_column(Text)
    from_port: Mapped[str] = mapped_column(Text)
    to_transformation: Mapped[str] = mapped_column(Text)
    to_port: Mapped[str] = mapped_column(Text)


class MappingParameter(Base):
    """A parameter's name and use. Its value is never stored here."""

    __tablename__ = "mapping_parameters"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(20))
    declared: Mapped[bool] = mapped_column(Boolean)
    datatype: Mapped[str] = mapped_column(Text)
    has_default: Mapped[bool] = mapped_column(Boolean)
    used_in: Mapped[list] = mapped_column(JsonType)


class MappingDependency(Base):
    __tablename__ = "mapping_dependencies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(Text)
    via: Mapped[str] = mapped_column(Text)


class MappingRepairJob(Base):
    """One attempt to repair a stored mapping version (app/services/repairs.py). The original stays as it
    is; a repair that passed its checks points at a new version with origin "proposed"."""

    __tablename__ = "mapping_repair_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    proposed_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True)
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    input_key: Mapped[str] = mapped_column(String(64))  # the same question again gives the same answer, without a new call
    transformation: Mapped[str] = mapped_column(Text, default="")
    problem: Mapped[str] = mapped_column(Text, default="")
    facts: Mapped[dict] = mapped_column(JsonType, default=dict)  # values a person gave, by name
    status: Mapped[str] = mapped_column(String(20))  # queued | running | needs_information | proposed | refused | failed
    repair_type: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text, default="")
    decision: Mapped[dict] = mapped_column(JsonType, default=dict)
    result: Mapped[dict] = mapped_column(JsonType, default=dict)
    checks: Mapped[list] = mapped_column(JsonType, default=list)
    model: Mapped[str | None] = mapped_column(String(60), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MappingRepairChange(Base):
    """One value a repair changes, with the text before and after."""

    __tablename__ = "mapping_repair_changes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    repair_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    transformation: Mapped[str] = mapped_column(Text)
    field: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(Text)
    before: Mapped[str] = mapped_column(Text)
    after: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    basis: Mapped[str] = mapped_column(String(20))
    fault_ids: Mapped[list] = mapped_column(JsonType, default=list)
    evidence_ids: Mapped[list] = mapped_column(JsonType, default=list)
    line: Mapped[int] = mapped_column(Integer, default=0)


class MappingRegressionCase(Base):
    """What one port has to give for given inputs. Belongs to the mapping, so every later repair is held to it."""

    __tablename__ = "mapping_regression_cases"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    name: Mapped[str] = mapped_column(String(200))
    transformation: Mapped[str] = mapped_column(Text)
    port: Mapped[str] = mapped_column(Text)
    inputs: Mapped[dict] = mapped_column(JsonType, default=dict)  # port -> text, or null for NULL
    expected_kind: Mapped[str] = mapped_column(String(10))  # value | null | error
    expected: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MappingTestRun(Base):
    """Evidence from PowerCenter: an export made after the import, or the log of a test run. Never changed."""

    __tablename__ = "mapping_test_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    repair_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # import | run
    environment: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    facts: Mapped[dict] = mapped_column(JsonType, default=dict)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MappingValidationResult(Base):
    """The result of one validation level of a repair. Rows are only added; the newest per level counts.
    A level without a row has not run."""

    __tablename__ = "mapping_validation_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    repair_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    sha256: Mapped[str] = mapped_column(String(64))
    level: Mapped[str] = mapped_column(String(4))  # V1..V5, R
    status: Mapped[str] = mapped_column(String(12))  # passed | failed | incomplete
    summary: Mapped[str] = mapped_column(Text)
    items: Mapped[list] = mapped_column(JsonType, default=list)
    validator_version: Mapped[str] = mapped_column(String(40))
    test_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentJob(Base):
    """One request to bring a repaired mapping (or, as a rollback, the backup) into one PowerCenter folder.
    CrossSight does not import anything itself. Database triggers hold the order of states, the approvals
    and the file fixed; see migration 0022."""

    __tablename__ = "deployment_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(10))  # repair | rollback
    repair_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    rollback_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    environment_kind: Mapped[str] = mapped_column(String(20))  # production | non_production
    environment: Mapped[str] = mapped_column(String(200))
    repository: Mapped[str] = mapped_column(String(300))
    folder: Mapped[str] = mapped_column(String(300))
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    sha256: Mapped[str] = mapped_column(String(64))
    high_risk: Mapped[bool] = mapped_column(Boolean)
    risks: Mapped[list] = mapped_column(JsonType, default=list)
    approvals_needed: Mapped[int] = mapped_column(Integer)
    impact: Mapped[dict] = mapped_column(JsonType, default=dict)
    comment: Mapped[str] = mapped_column(Text, default="")
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)  # who had the repair made
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    requested_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    # awaiting_approval | approved | released | succeeded | failed | rejected | cancelled | invalidated
    status: Mapped[str] = mapped_column(String(20))
    status_reason: Mapped[str] = mapped_column(Text, default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    backup_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)  # what the target held before
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)  # the export made after the import
    result: Mapped[dict] = mapped_column(JsonType, default=dict)
    execution: Mapped[dict] = mapped_column(JsonType, default=dict)  # the newest run after the import
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentApproval(Base):
    """One person's decision on exactly one file and environment. Never changed."""

    __tablename__ = "deployment_approvals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    deployment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    decision: Mapped[str] = mapped_column(String(10))  # approved | rejected
    sha256: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(200))
    comment: Mapped[str] = mapped_column(Text)
    validation: Mapped[dict] = mapped_column(JsonType, default=dict)  # level -> status at the time of the decision
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentAudit(Base):
    """Everything that happened to a deployment. Never changed."""

    __tablename__ = "deployment_audit"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    deployment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    event: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))
    details: Mapped[dict] = mapped_column(JsonType, default=dict)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
