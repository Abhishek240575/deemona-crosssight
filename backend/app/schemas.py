from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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


class IncidentDetail(IncidentSummary):
    mapping: str | None
    run_id: str | None
    external_ref: str | None
    facts: dict[str, Any]
    log_filename: str | None
    log_format: str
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
    secret_env: str = Field(
        pattern=r"^[A-Z_][A-Z0-9_]*$",
        description="Name of the environment variable that holds the password on the API server",
    )


class ConnectorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    platform: str
    config: dict[str, Any]
    secret_env: str
    enabled: bool
    created_at: datetime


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
