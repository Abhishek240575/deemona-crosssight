"""The structured root-cause analysis Claude must return. The analyzer validates the answer
against this schema (it is too large for the API to enforce), then checks every evidence reference
against the parsed log so the UI never shows a citation that does not exist.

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


class Observation(BaseModel):
    statement: str = Field(description="One thing the cited records show, in plain words. No cause, no 'likely', nothing that needs product knowledge to conclude")
    evidence_ids: list[str] = Field(description="The records that show it; at least one")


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
        description="How far the log alone supports the statement; it is never a verdict that someone checked it. confirmed: the log states the cause directly; probable: the log strongly points to it but one step relies on general knowledge; possible: consistent with the log but other causes fit equally; insufficient_evidence: the log does not show the cause"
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
    after_validation: bool = Field(default=False, description="True when the step is only right if the root cause is confirmed by a verification check first, or depends on a value the log does not show")


class FieldChange(BaseModel):
    object: str = Field(description="Target table, source or transformation instance the change applies to")
    field: str = Field(description="Column or port name; empty string if neither the log nor the definition names it")
    current: str = Field(description="Datatype/precision/scale/length as the log or the mapping definition shows it, or 'not shown'")
    recommended: str = Field(description="Concrete design: datatype with precision/scale or length (e.g. 'varchar2(80) / string(80)', 'decimal(19,4)'), or the expression to use")
    change: str = Field(description="What to change in the mapping, target definition or table, in one or two sentences")
    basis: Literal["log", "mapping_definition", "general_knowledge"] = Field(
        description="'log' when the failing run's log shows the problem (cite evidence_ids); 'mapping_definition' when the uploaded definition shows it (cite finding_ids); 'general_knowledge' for documented product behaviour or good practice not shown by this run"
    )
    evidence_ids: list[str] = Field(description="Log evidence ids; required when basis is 'log'")
    finding_ids: list[str] = Field(description="Ids (D1, D2, ...) from <mapping_design_findings> this change rests on; may be empty")


class MappingDesign(BaseModel):
    applies: bool = Field(description="True when the failure, the findings or the definition involve datatypes, precision, scale, lengths or conversions")
    field_changes: list[FieldChange] = Field(description="The corrected design, field by field, most important first; empty when applies is false")
    notes: str = Field(description="Anything about the design that is not one field (e.g. turn on high precision, add an error table); empty string if none")


class MigrationChange(BaseModel):
    object: str = Field(description="Instance, task or workflow the change applies to")
    item: str = Field(description="The datatype, field, transformation, function or variable")
    powercenter: str = Field(description="What it is in PowerCenter")
    idmc: str = Field(description="What IDMC does with it (unsupported, converted to X, behaves differently)")
    change: str = Field(description="The concrete replacement or mapping change to make")
    basis: Literal["log", "mapping_definition", "informatica_docs", "general_knowledge"] = Field(
        description="'log' when the failing run's log shows it (cite evidence_ids); 'mapping_definition' or 'informatica_docs' when it rests on <migration_findings> (cite finding_ids); 'general_knowledge' otherwise"
    )
    evidence_ids: list[str]
    finding_ids: list[str] = Field(description="Ids (M1, M2, ...) from <migration_findings>; may be empty")


class MigrationAdvice(BaseModel):
    applies: bool = Field(description="True when the mapping is being migrated from PowerCenter to IDMC or the failure is a migration incompatibility")
    changes: list[MigrationChange] = Field(description="Migration changes, blockers first; empty when applies is false")
    notes: str = Field(description="Anything else about the migration; empty string if none")


RepairType = Literal[
    "expression_repair", "transformation_repair", "mapping_reconstruction", "parameter_correction",
    "connection_correction", "runtime_configuration_correction", "infrastructure_correction", "no_mapping_change",
]


class MappingRepair(BaseModel):
    type: RepairType = Field(description="What has to change. Use a mapping repair only when the log or the mapping definition points at the mapping; an infrastructure, connection, parameter or runtime problem never needs one")
    rationale: str = Field(description="One or two sentences")
    evidence_ids: list[str]


class HumanReview(BaseModel):
    required: bool
    reasons: list[str]


class RootCauseAnalysis(BaseModel):
    summary: str = Field(description="Two or three sentences: what failed (object names from the log), the established or most likely cause, and the impact")
    business_summary: str = Field(default="", description="The failure in one or two sentences for someone who doesn't know Informatica: what did not run or load. Do not state business impact, lateness, cost or who is affected: the log does not show them")
    severity: Severity = Field(description="Technical severity of the failure only. Business impact is measured separately from the pipeline's SLA")
    severity_rationale: str
    category: Category
    primary_error: PrimaryError
    observations: list[Observation] = Field(default_factory=list, description="Confirmed observations: what the log proves, each with its records")
    consequences: list[Consequence] = Field(description="Later errors that are effects of the primary error; empty if none")
    root_cause: RootCause
    alternatives: list[Alternative] = Field(description="Only causes the log cannot rule out. Empty when the root cause is confirmed by the log")
    verification_checks: list[VerificationCheck]
    remediation: list[RemediationStep]
    prevention: list[str]
    missing_information: list[str] = Field(description="Information not present in the log that would change or confirm the conclusion")
    similar_incident_notes: str = Field(description="How the supplied similar past incidents relate to this one; empty string if none were supplied or none are relevant")
    human_review: HumanReview
    mapping_repair: MappingRepair | None = Field(default=None, description="Which kind of correction the incident calls for")
    mapping_design: MappingDesign = Field(
        default_factory=lambda: MappingDesign(applies=False, field_changes=[], notes=""),
        description="Correct mapping design (datatypes, precision, scale, lengths, conversions) for the failing mapping or target, built on <mapping_design_findings> and <mapping_definition> when supplied",
    )
    migration: MigrationAdvice = Field(
        default_factory=lambda: MigrationAdvice(applies=False, changes=[], notes=""),
        description="PowerCenter to IDMC migration incompatibilities and replacements, built on <migration_findings> when supplied",
    )
    feedback_review: str = Field(
        default="",
        description="Empty string when no <previous_attempts> were supplied. Otherwise, plainly: which earlier root cause or fix the engineer rejected, what their feedback rules out, and how this attempt differs. If the log still points to the same cause, say so and explain why the feedback does not rule it out"
    )
