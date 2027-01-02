"""Checks that an analysis does not say more than its evidence. Each one corrects the analysis and
records what it did; any correction also sends the analysis to a person (see validate_evidence)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ..parsing.base import LogEvent
from .schema import ReasoningStep, RootCauseAnalysis
from .signatures import PATH, PERMISSION_EVIDENCE, STATUS_ORDER, Signature, value_in_log

_HEDGE = re.compile(r"\b(likely|probabl[ey]|possibl[ey]|perhaps|maybe|presumabl[ey]|suggests?|may have|might|could be|appears? to|seems?|suspect)", re.IGNORECASE)
_PERMISSION_CLAIM = re.compile(r"\b(permissions?|privileges?|not authori[sz]ed|access (?:was |is )?denied)\b", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"(\$\$?[A-Za-z_]\w*)\s*(?:=|(?:to|as) (?=['\"\d]))\s*(['\"]?)([^\s'\",;)]+)\2")
_PLACEHOLDER = re.compile(r"^[<\[{]|^\.\.\.|^(?:the|your|a|correct|approved|not)$", re.IGNORECASE)
_EXPRESSION_FIX = re.compile(r"\b(?:TO_DATE|TO_CHAR|TO_DECIMAL|TO_INTEGER|TO_FLOAT|TO_BIGINT|IIF|DECODE|IS_DATE|IS_NUMBER|SUBSTR|REPLACESTR|REPLACECHR)\s*\(", re.IGNORECASE)
_MAPPING_REPAIRS = ("expression_repair", "transformation_repair", "mapping_reconstruction")


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def cap_status(result: RootCauseAnalysis, limit: str, reason: str, warnings: list[str]) -> None:
    rc = result.root_cause
    if STATUS_ORDER.index(rc.evidence_status) > STATUS_ORDER.index(limit):
        warnings.append(f"Root cause was marked {rc.evidence_status.replace('_', ' ')}; lowered to {limit.replace('_', ' ')}. {reason}")
        rc.evidence_status = limit  # type: ignore[assignment]


def enforce_evidence_rules(result: RootCauseAnalysis, events: Sequence[LogEvent], signatures: Sequence[Signature],
                           preliminary_category: str, warnings: list[str]) -> None:
    usable = [e for e in events if e.kind != "note"]
    by_id = {e.evidence_id: e for e in usable}
    log_text = "\n".join(e.message for e in usable)
    squashed = _squash(log_text)

    # The quoted primary error must be a quote.
    pe = result.primary_error
    cited = [by_id[i] for i in pe.evidence_ids if i in by_id]
    if cited:
        quote = _squash(pe.message).strip(" .")
        if not quote or not any(quote in _squash(e.message) for e in cited):
            pe.message = cited[0].message.split("\n", 1)[0]
            warnings.append("The quoted primary error did not match the log record it cites; replaced with the record's own text.")
        known = {c.lower() for e in cited for c in [e.code or "", *e.external_codes]}
        if pe.code and pe.code.lower() not in known and not any(pe.code.lower() in e.message.lower() for e in cited):
            warnings.append(f"The primary error code {pe.code} is not in the record it cites; replaced with the record's own code.")
            pe.code = cited[0].code or (cited[0].external_codes[0] if cited[0].external_codes else "")

    # An observation that hedges is an inference.
    kept = []
    for o in result.observations:
        if _HEDGE.search(o.statement):
            result.root_cause.reasoning.append(ReasoningStep(statement=o.statement, basis="general_knowledge", evidence_ids=o.evidence_ids))
            warnings.append(f"Moved \"{o.statement[:120]}\" from observations to reasoning: it is an assumption, not something the log shows.")
        else:
            kept.append(o)
    result.observations = kept

    # A permission problem needs a record that says so.
    permission_shown = bool(PERMISSION_EVIDENCE.search(log_text))
    if not permission_shown:
        why = "No log record says access was denied, so a permission problem is only a possibility to check."
        if result.category == "permission":
            result.category = preliminary_category if preliminary_category != "permission" else "unknown"  # type: ignore[assignment]
            warnings.append(f"Category changed from permission to {result.category.replace('_', ' ')}. {why}")
            cap_status(result, "possible", why, warnings)
        elif _PERMISSION_CLAIM.search(result.root_cause.statement):
            cap_status(result, "possible", why, warnings)

    # Values and paths must come from the log.
    texts = [("the root cause", result.root_cause.statement)]
    texts += [(f"observation {n + 1}", o.statement) for n, o in enumerate(result.observations)]
    for where, text in texts:
        for path in PATH.findall(text):
            if path.lower().rstrip(".") not in squashed:
                warnings.append(f"{where[0].upper() + where[1:]} names {path}, which is not in the log. Treat it as unverified.")
    for where, text in texts + [(f"fix step {n + 1}", r.step) for n, r in enumerate(result.remediation)]:
        for param, _, value in _ASSIGNMENT.findall(text):
            shown = value_in_log(param, usable)
            if not _PLACEHOLDER.search(value) and (shown is None or value.lower() not in shown.lower()):
                warnings.append(f"{where[0].upper() + where[1:]} gives {param} the value {value}, which the log does not show. Do not use it without checking.")

    # Rules for failures whose log line is easy to over-read. They apply to the failure the analysis
    # is about, not to another one that happens to be in the same log.
    about = set(pe.evidence_ids) | set(result.root_cause.evidence_ids)
    for s in signatures:
        if not about & set(s.evidence_ids):
            continue
        cap_status(result, s.max_status, s.max_status_reason, warnings)
        if s.hold_fix_until_validated:
            for r in result.remediation:
                if _EXPRESSION_FIX.search(r.step) and not r.after_validation:
                    r.after_validation = True
                    warnings.append("A fix step proposes an expression before the actual input value is known; marked as only valid after that is checked.")
        if s.repair not in _MAPPING_REPAIRS and result.mapping_repair and result.mapping_repair.type in _MAPPING_REPAIRS:
            warnings.append(f"Mapping change not needed: {s.repair_rationale}")
            result.mapping_repair.type = s.repair  # type: ignore[assignment]
            result.mapping_repair.rationale = s.repair_rationale
