"""Calls Claude for the root-cause analysis and validates what comes back."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import anthropic

from ..config import get_settings
from ..parsing.base import LogEvent
from .client import KEY_REJECTED, MissingCredentials, claude_client
from .prompt import SYSTEM_PROMPT
from .schema import RootCauseAnalysis

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnalysisError(Exception):
    """A Claude call that produced no usable analysis. `transient` marks failures worth retrying
    later without any change (rate limit, overload, network, server errors)."""

    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


@dataclass
class AnalysisOutcome:
    result: RootCauseAnalysis
    model: str
    input_tokens: int | None
    output_tokens: int | None
    warnings: list[str] = field(default_factory=list)


# The model call is injectable so tests (and a future offline mode) can replace it.
ModelCall = Callable[[str, str], tuple[RootCauseAnalysis, str, int | None, int | None]]


def _claude_call(system: str, user: str) -> tuple[RootCauseAnalysis, str, int | None, int | None]:
    settings = get_settings()
    try:
        client = claude_client()
        response = client.beta.messages.parse(
            model=settings.claude_model,
            max_tokens=settings.claude_max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=RootCauseAnalysis,
            output_config={"effort": settings.claude_effort},
            # If a safety classifier declines, the API re-runs the request on a fallback model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except MissingCredentials as exc:
        raise AnalysisError(str(exc)) from exc
    except anthropic.AuthenticationError as exc:
        raise AnalysisError(KEY_REJECTED) from exc
    except anthropic.RateLimitError as exc:
        raise AnalysisError("Claude rate limit reached; retry the analysis shortly.", transient=True) from exc
    except anthropic.APIStatusError as exc:
        raise AnalysisError(f"Claude API error {exc.status_code}: {exc.message}",
                            transient=exc.status_code >= 500 or exc.status_code in (408, 409, 429)) from exc
    except anthropic.APIConnectionError as exc:
        raise AnalysisError("Could not reach the Claude API.", transient=True) from exc

    if response.stop_reason == "refusal":
        raise AnalysisError("Claude declined to analyse this log (refusal).")
    if response.stop_reason == "max_tokens":
        raise AnalysisError("Analysis was cut off at the output limit; raise CROSSSIGHT_CLAUDE_MAX_TOKENS.")
    parsed = response.parsed_output
    if parsed is None:
        raise AnalysisError("Claude returned no structured analysis.")
    usage = response.usage
    return parsed, response.model, getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)


def validate_evidence(result: RootCauseAnalysis, known_ids: set[str], has_feedback: bool = False,
                      finding_ids: set[str] | None = None, migration_ids: set[str] | None = None) -> list[str]:
    """Remove citations of evidence ids that were not in the input, and keep the evidence
    labels honest: a claim marked as shown by the log must cite the log. Reports each fix."""
    warnings: list[str] = []

    def clean(ids: list[str], where: str) -> list[str]:
        kept = []
        for i in ids:
            if i in known_ids:
                if i not in kept:
                    kept.append(i)
            else:
                warnings.append(f"Removed unknown evidence id {i!r} cited in {where}.")
        return kept

    result.primary_error.evidence_ids = clean(result.primary_error.evidence_ids, "the primary error")
    if not result.primary_error.evidence_ids:
        warnings.append("The primary error cites no valid log record.")

    for n, c in enumerate(result.consequences):
        c.evidence_ids = clean(c.evidence_ids, f"consequence {n + 1}")
    result.consequences = [c for c in result.consequences if c.evidence_ids]

    rc = result.root_cause
    rc.evidence_ids = clean(rc.evidence_ids, "the root cause")
    for n, step in enumerate(rc.reasoning):
        step.evidence_ids = clean(step.evidence_ids, f"reasoning step {n + 1}")
        if step.basis == "engineer_feedback" and not has_feedback:
            step.basis = "general_knowledge"
            warnings.append(f"Reasoning step {n + 1} cited engineer feedback, but none was supplied; relabelled as general knowledge.")
        if step.basis == "log" and not step.evidence_ids:
            step.basis = "general_knowledge"
            warnings.append(f"Reasoning step {n + 1} claimed to come from the log but cites no log record; relabelled as general knowledge.")
    if rc.evidence_status == "confirmed" and not rc.evidence_ids:
        rc.evidence_status = "probable"
        warnings.append("Root cause was marked confirmed but cites no log record; downgraded to probable.")

    for n, a in enumerate(result.alternatives):
        a.supporting_evidence_ids = clean(a.supporting_evidence_ids, f"alternative {n + 1}")
        a.contradicting_evidence_ids = clean(a.contradicting_evidence_ids, f"alternative {n + 1}")

    valid_checks = []
    for c in result.verification_checks:
        if c.applies_to == -1 or 0 <= c.applies_to < len(result.alternatives):
            valid_checks.append(c)
        else:
            warnings.append(f"Dropped verification check pointing at missing alternative {c.applies_to}.")
    result.verification_checks = valid_checks

    known_findings = finding_ids or set()
    for n, fc in enumerate(result.mapping_design.field_changes):
        fc.evidence_ids = clean(fc.evidence_ids, f"mapping design change {n + 1}")
        kept = [i for i in fc.finding_ids if i in known_findings]
        for i in fc.finding_ids:
            if i not in known_findings:
                warnings.append(f"Removed unknown design finding id {i!r} cited in mapping design change {n + 1}.")
        fc.finding_ids = list(dict.fromkeys(kept))
        if fc.basis == "log" and not fc.evidence_ids:
            fc.basis = "general_knowledge"
            warnings.append(f"Mapping design change {n + 1} claimed to come from the log but cites no log record; relabelled as general knowledge.")
        if fc.basis == "mapping_definition" and not fc.finding_ids and not known_findings:
            fc.basis = "general_knowledge"
            warnings.append(f"Mapping design change {n + 1} claimed to come from a mapping definition, but none was supplied; relabelled as general knowledge.")

    known_migration = migration_ids or set()
    for n, mc in enumerate(result.migration.changes):
        mc.evidence_ids = clean(mc.evidence_ids, f"migration change {n + 1}")
        for i in mc.finding_ids:
            if i not in known_migration:
                warnings.append(f"Removed unknown migration finding id {i!r} cited in migration change {n + 1}.")
        mc.finding_ids = list(dict.fromkeys(i for i in mc.finding_ids if i in known_migration))
        if mc.basis == "log" and not mc.evidence_ids:
            mc.basis = "general_knowledge"
            warnings.append(f"Migration change {n + 1} claimed to come from the log but cites no log record; relabelled as general knowledge.")
        if mc.basis in ("mapping_definition", "informatica_docs") and not mc.finding_ids:
            mc.basis = "general_knowledge"
            warnings.append(f"Migration change {n + 1} cites no migration finding; relabelled as general knowledge.")

    if not has_feedback and result.feedback_review:
        result.feedback_review = ""
    if has_feedback and not result.feedback_review.strip():
        warnings.append("The engineer's feedback was supplied but the analysis did not say how it addressed it.")

    if warnings and not result.human_review.required:
        result.human_review.required = True
        result.human_review.reasons.append("Automatic checks had to correct the analysis' evidence citations.")
    return warnings


def analyze(user_message: str, evidence: Sequence[LogEvent], call: ModelCall | None = None,
            has_feedback: bool = False, finding_ids: set[str] | None = None,
            migration_ids: set[str] | None = None) -> AnalysisOutcome:
    call = call or _claude_call
    result, model, tin, tout = call(SYSTEM_PROMPT, user_message)
    warnings = validate_evidence(result, {e.evidence_id for e in evidence}, has_feedback=has_feedback,
                                 finding_ids=finding_ids, migration_ids=migration_ids)
    return AnalysisOutcome(result=result, model=model, input_tokens=tin, output_tokens=tout, warnings=warnings)
