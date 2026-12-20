"""The structured root-cause analysis Claude must return. The API enforces this schema
(structured outputs), and the analyzer then checks every evidence reference against the
parsed log so the UI never shows a citation that does not exist.

The contract is evidence-first: what the log proves comes before interpretation, every
reasoning step says whether it rests on this log or on general product knowledge, and
the root cause carries an evidence status rather than a made-up probability."""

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
EvidenceStatus = Literal["confirmed", "probable", "possible", "insufficient_evidence"]


class PrimaryError(BaseModel):
    code: str = Field(description="Informatica message code (e.g. WRT_8229) or external code (e.g. ORA-00001); empty string if none")
    message: str = Field(description="The error text exactly as it appears in the log, first line only")
    evidence_ids: list[str] = Field(description="Evidence ids (E-numbers) of the log record(s) containing this error, the root error first")


class Consequence(BaseModel):
    evidence_ids: list[str] = Field(description="Evidence ids of later errors/warnings that follow from the primary error")
    explanation: str = Field(description="One sentence: why this is a consequence, not a separate cause")


class ReasoningStep(BaseModel):
    statement: str
    basis: Literal["log", "general_knowledge", "engineer_feedback"] = Field(
        description="'log' when the statement is shown by the cited log records; 'general_knowledge' when it relies on what an Oracle/database/Informatica/OS error usually means rather than on this log; 'engineer_feedback' when it rests on what an engineer reported in <previous_attempts> (what they checked, tried or observed)"
    )
    evidence_ids: list[str] = Field(description="Required when basis is 'log'; may be empty otherwise")


class RootCause(BaseModel):
    statement: str = Field(description="The root cause in one or two plain sentences. If the log cannot settle it, say what the log does establish and what is still unknown")
    evidence_status: EvidenceStatus = Field(
        description="confirmed: the log states the cause directly; probable: the log strongly points to it but one step relies on general knowledge; possible: consistent with the log but other causes fit equally; insufficient_evidence: the log does not show the cause"
    )
    evidence_ids: list[str]
    reasoning: list[ReasoningStep] = Field(description="The chain from the log to the conclusion, log-based steps first")


class Alternative(BaseModel):
    title: str
    explanation: str = Field(description="What would have to be true, and what in or outside the log would tell it apart from the root cause")
    evidence_strength: Literal["strong", "moderate", "weak"] = Field(description="How strongly the log supports this alternative")
    supporting_evidence_ids: list[str]
    contradicting_evidence_ids: list[str]


class VerificationCheck(BaseModel):
    applies_to: int = Field(description="-1 for the root cause, otherwise the 0-based index into alternatives")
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
    summary: str = Field(description="Two or three sentences: what failed (object names from the log), the established or most likely cause, and the impact")
    severity: Severity
    severity_rationale: str
    category: Category
    primary_error: PrimaryError
    consequences: list[Consequence] = Field(description="Later errors that are effects of the primary error; empty if none")
    root_cause: RootCause
    alternatives: list[Alternative] = Field(description="Only causes the log cannot rule out. Empty when the root cause is confirmed by the log")
    verification_checks: list[VerificationCheck]
    remediation: list[RemediationStep]
    prevention: list[str]
    missing_information: list[str] = Field(description="Information not present in the log that would change or confirm the conclusion")
    similar_incident_notes: str = Field(description="How the supplied similar past incidents relate to this one; empty string if none were supplied or none are relevant")
    human_review: HumanReview
    feedback_review: str = Field(
        default="",
        description="Empty string when no <previous_attempts> were supplied. Otherwise, plainly: which earlier root cause or fix the engineer rejected, what their feedback rules out, and how this attempt differs. If the log still points to the same cause, say so and explain why the feedback does not rule it out"
    )
