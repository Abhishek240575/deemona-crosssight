"""The structured root-cause analysis Claude must return. The API enforces this schema
(structured outputs), and the analyzer then checks every evidence reference against the
parsed log so the UI never shows a citation that does not exist."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["critical", "high", "medium", "low"]
Category = Literal[
    "database_constraint",
    "database_connectivity",
    "authentication",
    "permission",
    "source_data_quality",
    "schema_mismatch",
    "file_not_found",
    "resource_exhaustion",
    "timeout",
    "lookup_or_cache",
    "transformation_logic",
    "configuration_or_parameter",
    "agent_or_service_unavailable",
    "network",
    "unknown",
]


class PrimaryError(BaseModel):
    code: str = Field(description="Informatica message code (e.g. WRT_8229) or external code (e.g. ORA-00001); empty string if none")
    message: str = Field(description="The error text in one or two lines, quoted from the log")
    evidence_ids: list[str] = Field(description="Evidence ids (E-numbers) where this error appears")


class Hypothesis(BaseModel):
    title: str
    explanation: str = Field(description="Why this would explain the evidence, in plain language for an ETL support engineer")
    likelihood: Literal["probable", "possible", "unlikely"]
    confidence: float = Field(description="0.0 to 1.0")
    supporting_evidence_ids: list[str]
    contradicting_evidence_ids: list[str]


class VerificationCheck(BaseModel):
    hypothesis_index: int = Field(description="0-based index into hypotheses that this check confirms or rules out")
    check: str = Field(description="What to verify")
    how: str = Field(description="Concrete steps, query or command; read-only")
    expected_if_confirmed: str


class RemediationStep(BaseModel):
    step: str
    risk: Literal["low", "medium", "high"]
    requires_approval: bool = Field(description="True if the step changes data, schema, configuration or reruns production jobs")


class HumanReview(BaseModel):
    required: bool
    reasons: list[str]


class RootCauseAnalysis(BaseModel):
    summary: str = Field(description="Two or three sentences: what failed, the most likely cause, and the impact")
    severity: Severity
    severity_rationale: str
    category: Category
    primary_error: PrimaryError
    hypotheses: list[Hypothesis] = Field(description="Most probable first. At least one; include alternatives that the evidence does not rule out")
    verification_checks: list[VerificationCheck]
    remediation: list[RemediationStep]
    prevention: list[str]
    missing_information: list[str] = Field(description="Information not present in the log that would change or confirm the conclusion")
    similar_incident_notes: str = Field(description="How the supplied similar past incidents relate to this one; empty string if none were supplied or none are relevant")
    human_review: HumanReview
