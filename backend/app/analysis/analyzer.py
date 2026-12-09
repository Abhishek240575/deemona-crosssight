"""Calls Claude for the root-cause analysis and validates what comes back."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import anthropic

from ..config import get_settings
from ..parsing.base import LogEvent
from .prompt import SYSTEM_PROMPT
from .schema import RootCauseAnalysis

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnalysisError(Exception):
    pass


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
    client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
    try:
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
    except anthropic.AuthenticationError as exc:
        raise AnalysisError("Claude credentials are missing or invalid (set ANTHROPIC_API_KEY).") from exc
    except anthropic.RateLimitError as exc:
        raise AnalysisError("Claude rate limit reached; retry the analysis shortly.") from exc
    except anthropic.APIStatusError as exc:
        raise AnalysisError(f"Claude API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise AnalysisError("Could not reach the Claude API.") from exc

    if response.stop_reason == "refusal":
        raise AnalysisError("Claude declined to analyse this log (refusal).")
    if response.stop_reason == "max_tokens":
        raise AnalysisError("Analysis was cut off at the output limit; raise CROSSSIGHT_CLAUDE_MAX_TOKENS.")
    parsed = response.parsed_output
    if parsed is None:
        raise AnalysisError("Claude returned no structured analysis.")
    usage = response.usage
    return parsed, response.model, getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)


def validate_evidence(result: RootCauseAnalysis, known_ids: set[str]) -> list[str]:
    """Remove citations of evidence ids that were not in the input and report each one."""
    warnings: list[str] = []

    def clean(ids: list[str], where: str) -> list[str]:
        kept = []
        for i in ids:
            if i in known_ids:
                kept.append(i)
            else:
                warnings.append(f"Removed unknown evidence id {i!r} cited in {where}.")
        return kept

    result.primary_error.evidence_ids = clean(result.primary_error.evidence_ids, "primary_error")
    for n, h in enumerate(result.hypotheses):
        h.supporting_evidence_ids = clean(h.supporting_evidence_ids, f"hypothesis {n + 1}")
        h.contradicting_evidence_ids = clean(h.contradicting_evidence_ids, f"hypothesis {n + 1}")
        h.confidence = min(1.0, max(0.0, h.confidence))
        if not h.supporting_evidence_ids and h.likelihood == "probable":
            warnings.append(f"Hypothesis {n + 1} is marked probable but cites no valid evidence.")
    valid_checks = []
    for c in result.verification_checks:
        if 0 <= c.hypothesis_index < len(result.hypotheses):
            valid_checks.append(c)
        else:
            warnings.append(f"Dropped verification check with out-of-range hypothesis index {c.hypothesis_index}.")
    result.verification_checks = valid_checks
    if not result.hypotheses:
        warnings.append("Analysis contains no hypotheses.")
    if warnings and not result.human_review.required:
        result.human_review.required = True
        result.human_review.reasons.append("Automatic validation found problems with the analysis' evidence citations.")
    return warnings


def analyze(user_message: str, evidence: Sequence[LogEvent], call: ModelCall | None = None) -> AnalysisOutcome:
    call = call or _claude_call
    result, model, tin, tout = call(SYSTEM_PROMPT, user_message)
    warnings = validate_evidence(result, {e.evidence_id for e in evidence})
    return AnalysisOutcome(result=result, model=model, input_tokens=tin, output_tokens=tout, warnings=warnings)
