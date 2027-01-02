from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evidence_id: str
    line_start: int
    line_end: int
    severity: str
    code: str | None
    timestamp: str | None
    thread: str | None
    message: str
    external_codes: list[str]
    kind: str = "log"  # log | transcribed | note


FeedbackVerdict = Literal["worked", "partly_right", "wrong", "not_helpful"]


class FeedbackIn(BaseModel):
    verdict: FeedbackVerdict
    reason: str = Field("", max_length=4000)
    tried: str = Field("", max_length=4000)
    reinvestigate: bool = True

    @model_validator(mode="after")
    def _reason_for_rejection(self):
        if self.verdict != "worked" and not self.reason.strip():
            raise ValueError("Say why the root cause or fix is wrong or not helpful, so the next attempt can address it.")
        return self


class FeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    analysis_id: uuid.UUID
    verdict: str
    reason: str
    tried: str
    user_email: str | None
    reinvestigation_requested: bool
    created_at: datetime


class AnalysisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    model: str
    result: dict[str, Any] | None
    validation_warnings: list[str]
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    created_at: datetime
    attempt: int = 1
    feedback_id: uuid.UUID | None = None
    feedback: list[FeedbackOut] = []


class IncidentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    platform: str
    source: str
    status: str
    workflow: str | None
    session: str | None
    folder: str | None
    primary_error_code: str | None
    preliminary_category: str
    category: str | None
    severity: str | None
    fingerprint: str | None
    occurred_at: str | None
    created_at: datetime


class DesignFindingOut(BaseModel):
    id: str
    severity: str
    kind: str
    basis: str
    object: str
    field: str
    current: str
    recommended: str
    reason: str
    evidence_ids: list[str]
    quote: str
    reference: str


class MappingDefinitionSummary(BaseModel):
    name: str
    folder: str
    platform: str
    filename: str | None
    instances: int
    fields: int
    links: int
    other_mappings: list[str]
    high_precision: str | None
    # The stored original this definition was read from; null when the file was not kept.
    mapping_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    version_no: int | None = None


class MigrationFindingOut(BaseModel):
    id: str
    severity: str
    area: str
    object: str
    item: str
    powercenter: str
    idmc: str
    replacement: str
    basis: str
    reference: str
    evidence_ids: list[str]
    quote: str


class MappingDesignOut(BaseModel):
    definition: MappingDefinitionSummary | None
    findings: list[DesignFindingOut]
    migration: list[MigrationFindingOut] = []
    not_stored: str | None = None  # why an export just uploaded was read but not kept


class SimilarOut(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    platform: str
    category: str | None
    primary_error_code: str | None
    resolution_notes: str | None
    created_at: str
    similarity: float
    exact_match: bool
    confirmed_root_cause: str | None = None
    cause_verified: bool = False
    applied_solution: str | None = None
    outcome: str | None = None
    minutes_to_resolve: int | None = None


class CreatedRef(BaseModel):
    id: uuid.UUID
    title: str


class IncidentDetail(IncidentSummary):
    mapping: str | None
    run_id: str | None
    external_ref: str | None
    facts: dict[str, Any]
    log_filename: str | None
    log_format: str
    source_format: str = "text"  # other than text: the log was converted from that format
    total_lines: int
    primary_evidence_id: str | None
    primary_error_message: str | None
    external_codes: list[str]
    analysis_error: str | None
    resolution_notes: str | None
    resolved_at: datetime | None
    events: list[EventOut]
    latest_analysis: AnalysisOut | None = None
    similar: list[SimilarOut] = []
    recurrence_count: int = 0
    reinvestigations_used: int = 0
    reinvestigations_limit: int = 0
    # Only in the answer to an upload: the other incidents made from a ZIP file, and files not used.
    also_created: list[CreatedRef] = []
    skipped_files: list[str] = []


class IncidentList(BaseModel):
    items: list[IncidentSummary]
    total: int


class PasteIn(BaseModel):
    text: str = Field(min_length=1)
    platform: Literal["powercenter", "iics"] | None = None
    workflow: str | None = None
    session: str | None = None
    folder: str | None = None
    analyze: bool = True


class ResolveIn(BaseModel):
    notes: str = Field(min_length=1, max_length=20000)


class ValidationIn(BaseModel):
    check_key: str = Field(min_length=1, max_length=40)
    outcome: Literal["confirmed", "refuted", "inconclusive"]
    finding: str = Field("", max_length=4000)

    @model_validator(mode="after")
    def _finding_for_a_refutation(self):
        if self.outcome == "refuted" and not self.finding.strip():
            raise ValueError("Say what you found, so the next investigation doesn't repeat the same cause.")
        return self


class ResolutionIn(BaseModel):
    confirmed_root_cause: str = Field(min_length=1, max_length=8000)
    # True only when the cause was checked. Otherwise it is recorded as what the engineer believes.
    cause_verified: bool = False
    cause_match: Literal["correct", "partly_correct", "incorrect"] | None = None
    applied_solution: str = Field(min_length=1, max_length=8000)
    solution_match: Literal["as_recommended", "modified", "different"] | None = None
    outcome: Literal["worked", "partly_worked", "did_not_work", "not_verified"]
    outcome_evidence: str = Field("", max_length=4000)
    minutes_to_resolve: int | None = Field(None, ge=0, le=525_600)

    @model_validator(mode="after")
    def _say_how_it_is_known(self):
        if not self.confirmed_root_cause.strip() or not self.applied_solution.strip():
            raise ValueError("Give the actual root cause and the solution that was applied.")
        if self.outcome in ("worked", "did_not_work") and not self.outcome_evidence.strip():
            raise ValueError("Say how you know, for example the rerun's id and row counts. Choose 'not verified' if nobody has checked yet.")
        return self


class LogLines(BaseModel):
    start: int
    end: int
    total_lines: int
    lines: list[str]


class ConnectorIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    platform: Literal["iics"] = "iics"
    login_url: str = Field(description="POD login host, e.g. https://dm-us.informaticacloud.com")
    username: str
    # Exactly one of the two: the password itself (stored encrypted, never returned), or the
    # name of an environment variable on the API server that holds it.
    password: str | None = Field(default=None, min_length=1, max_length=500, repr=False)
    secret_env: str | None = Field(
        default=None,
        pattern=r"^[A-Z_][A-Z0-9_]*$",
        description="Name of the environment variable that holds the password on the API server",
    )

    @model_validator(mode="after")
    def _one_secret(self) -> "ConnectorIn":
        if bool(self.password) == bool(self.secret_env):
            raise ValueError("Give either the password or the name of the environment variable that holds it.")
        return self


class ConnectorCredentialIn(BaseModel):
    password: str = Field(min_length=1, max_length=500, repr=False)


class ConnectorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    platform: str
    config: dict[str, Any]
    secret_env: str | None
    credential_source: Literal["encrypted", "environment"]
    enabled: bool
    created_at: datetime
    auto_import: bool = False
    poll_interval_minutes: int = 10
    auto_import_since: datetime | None = None
    next_poll_at: datetime | None = None
    last_polled_at: datetime | None = None
    last_poll_error: str | None = None
    last_poll_imported: int = 0

    @classmethod
    def from_row(cls, c: Any) -> "ConnectorOut":
        return cls(
            id=c.id, name=c.name, platform=c.platform, config=c.config, secret_env=c.secret_env,
            credential_source="encrypted" if c.secret_ciphertext else "environment",
            enabled=c.enabled, created_at=c.created_at, auto_import=bool(c.auto_import),
            poll_interval_minutes=c.poll_interval_minutes or 10, auto_import_since=c.auto_import_since,
            next_poll_at=c.next_poll_at, last_polled_at=c.last_polled_at, last_poll_error=c.last_poll_error,
            last_poll_imported=c.last_poll_imported or 0,
        )


class AutoImportIn(BaseModel):
    enabled: bool
    interval_minutes: int = Field(10, ge=5, le=1440)


class ActivityOut(BaseModel):
    id: str
    object_name: str
    task_type: str | None
    run_id: str | None
    state: int | None
    start_time_utc: str | None
    end_time_utc: str | None
    error_msg: str | None
    imported_incident_id: uuid.UUID | None = None


class ImportIn(BaseModel):
    log_ids: list[str] = Field(min_length=1, max_length=50)
    analyze: bool = True


class ImportResult(BaseModel):
    log_id: str
    incident_id: uuid.UUID | None
    status: Literal["imported", "already_imported", "failed"]
    error: str | None = None


# --- Identity, tenants, audit -----------------------------------------------------------------

RoleName = Literal["super_admin", "tenant_admin", "data_engineering_analyst", "etl_operations_operator", "change_approver", "read_only_auditor"]


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=500, repr=False)


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    created_at: datetime


class TenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class TenantPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    is_active: bool | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    full_name: str
    role: str
    is_active: bool
    has_password: bool
    sso_linked: bool
    last_login_at: datetime | None
    created_at: datetime

    @classmethod
    def from_row(cls, u: Any) -> "UserOut":
        return cls(
            id=u.id, tenant_id=u.tenant_id, email=u.email, full_name=u.full_name, role=u.role,
            is_active=u.is_active, has_password=bool(u.password_hash), sso_linked=bool(u.oidc_subject),
            last_login_at=u.last_login_at, created_at=u.created_at,
        )


class UserIn(BaseModel):
    email: EmailStr
    full_name: str = Field(default="", max_length=200)
    role: RoleName
    # Optional: without one the user can only sign in through SSO.
    password: str | None = Field(default=None, max_length=500, repr=False)


class UserPatch(BaseModel):
    full_name: str | None = Field(default=None, max_length=200)
    role: RoleName | None = None
    is_active: bool | None = None


class PasswordSetIn(BaseModel):
    password: str = Field(min_length=1, max_length=500, repr=False)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=500, repr=False)
    new_password: str = Field(min_length=1, max_length=500, repr=False)


class MeOut(BaseModel):
    user: UserOut
    tenant: TenantOut  # the tenant this request acts in
    home_tenant_id: uuid.UUID
    role_label: str
    permissions: list[str]


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    me: MeOut


class AuthConfigOut(BaseModel):
    local_login: bool
    sso_enabled: bool
    sso_label: str
    sso_by_email: bool = False  # tenant providers exist: ask for the work e-mail to pick one
    self_registration: bool = False  # people may request an account from the sign-in page
    password_min_length: int = 12
    password_reset: bool = False  # "Forgot password" can e-mail reset links


class RegisterIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    organisation: str = Field(default="", max_length=200)
    password: str = Field(min_length=1, max_length=500, repr=False)
    confirm_password: str = Field(min_length=1, max_length=500, repr=False)


class RegisterOut(BaseModel):
    status: Literal["received"] = "received"
    message: str


class RegistrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    organisation: str
    status: str
    ip: str | None
    created_at: datetime
    decided_at: datetime | None
    decided_by_email: str | None
    decision_note: str
    tenant_id: uuid.UUID | None
    user_id: uuid.UUID | None


class RegistrationApproveIn(BaseModel):
    # Exactly one: an existing tenant, or a new one created for this person.
    tenant_id: uuid.UUID | None = None
    new_tenant: TenantIn | None = None
    # Super Administrator is never granted through a registration.
    role: Literal["tenant_admin", "data_engineering_analyst", "etl_operations_operator", "change_approver", "read_only_auditor"]

    @model_validator(mode="after")
    def _one_tenant(self):
        if (self.tenant_id is None) == (self.new_tenant is None):
            raise ValueError("Choose an existing tenant or a new tenant, not both.")
        return self


class RegistrationRejectIn(BaseModel):
    note: str = Field(default="", max_length=500)


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: uuid.UUID | None
    actor_user_id: uuid.UUID | None
    actor_email: str | None
    action: str
    outcome: str
    target_type: str | None
    target_id: str | None
    details: dict[str, Any]
    ip: str | None
    user_agent: str | None
    created_at: datetime


class AuditList(BaseModel):
    items: list[AuditOut]
    total: int


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ForgotPasswordOut(BaseModel):
    status: Literal["received"] = "received"
    message: str


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=20, max_length=200, repr=False)
    password: str = Field(min_length=1, max_length=500, repr=False)
    confirm_password: str = Field(min_length=1, max_length=500, repr=False)


class EmailStatusOut(BaseModel):
    configured: bool
    provider: str
    sender: str
    problem: str | None = None
    warning: str | None = None
    reset_link_minutes: int
