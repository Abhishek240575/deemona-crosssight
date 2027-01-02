"""KEY=VALUE transcriptions: a run written down by a person or read off a monitor screenshot.

    EXTRACTION_STATUS=SCREENSHOT_TRANSCRIPTION
    EXECUTION_STATUS=Failed
    ERROR_MESSAGE=WRT_8004 Writer initialization failed ...

Such files mix values copied from the run with the author's own comments ("the Secure Agent lacks
permission"). The two must not be confused: copied values become `transcribed` events, comments
become `note` events that are kept and shown but never count as evidence. Values the author marked
as unreadable are listed as unverified instead of being used."""

from __future__ import annotations

import re

from .base import LogEvent, Severity

_KV = re.compile(r"^\s*(?P<key>[A-Z][A-Z0-9_]{2,})\s*=\s*(?P<value>.*?)\s*$")
_SECTION = re.compile(r"^\s*(?:\[(?P<a>[^\]]+)\]|={2,}\s*(?P<b>[^=]+?)\s*={2,}|-{2,}\s*(?P<c>[^-]+?)\s*-{2,}|(?P<d>[A-Z][A-Z0-9 _/-]{3,}):)\s*$")
_COMMENT = re.compile(r"^\s*(?:#|//|--\s)")
_MESSAGE_CODE = re.compile(r"\b([A-Z][A-Z0-9]{1,15}_\d{3,6})\b")

# Keys and section titles that announce interpretation rather than something the run reported.
_NOTE_KEY = re.compile(
    r"(?:^|[_ /-])(CAUSE|ANALYSIS|HYPOTHES|RECOMMEND|SUGGEST|NOTE|COMMENT|REMARK|POSSIBLE|PROBABLE|LIKELY|EXPECTED|VALIDAT|"
    r"VERIF|RESOLUTION|FIX|ACTION|PREVENT|INTERPRET|ASSUM|CONCLUSION|IMPACT|SEVERITY|CONFIDENCE|DISCLAIMER|"
    r"LIMITATION|QUESTION|MISSING|TODO|EXPLANATION|DESCRIPTION|PURPOSE|SUMMARY)")
_ERROR_KEY = re.compile(r"(^|_)(ERROR|ERR|FAILURE|EXCEPTION)(_|$)")
_COUNT_KEY = re.compile(r"(ROWS|COUNT|RECORDS)(_|$)")

_FACT_KEYS: dict[str, tuple[str, ...]] = {
    "task": ("TASK_NAME", "TASK", "MAPPING_TASK", "MAPPING_TASK_NAME", "MCT_NAME", "JOB_NAME", "ASSET_NAME"),
    "mapping": ("MAPPING_NAME", "MAPPING"),
    "workflow": ("WORKFLOW_NAME", "WORKFLOW", "TASKFLOW", "TASKFLOW_NAME"),
    "session": ("SESSION_NAME", "SESSION"),
    "folder": ("FOLDER", "FOLDER_NAME", "PROJECT_FOLDER", "LOCATION"),
    "run_id": ("RUN_ID", "INSTANCE_ID", "EXECUTION_ID", "JOB_ID"),
    "runtime_environment": ("RUNTIME_ENVIRONMENT", "RUNTIME_ENV"),
    "secure_agent": ("SECURE_AGENT", "SECURE_AGENT_NAME", "AGENT_NAME"),
    "connection": ("CONNECTION", "CONNECTION_NAME", "TARGET_CONNECTION"),
    "occurred_at": ("START_TIME", "STARTED_AT"),
    "ended_at": ("END_TIME", "ENDED_AT"),
    "duration": ("DURATION",),
    "rows_read": ("SOURCE_ROWS", "ROWS_READ", "ROWS_PROCESSED"),
    "rows_written": ("SUCCESS_ROWS", "TARGET_SUCCESS_ROWS", "ROWS_WRITTEN"),
    "rows_rejected": ("ERROR_ROWS", "ERRORS_ROWS", "REJECTED_ROWS", "TARGET_ERROR_ROWS"),
}
_KEY_TO_FACT = {k: fact for fact, keys in _FACT_KEYS.items() for k in keys}

_UNREADABLE = re.compile(
    r"^\W*(?:UNREADABLE|ILLEGIBLE|UNCLEAR|NOT[ _](?:VISIBLE|READABLE|SHOWN|CAPTURED|AVAILABLE|PROVIDED|LEGIBLE)|"
    r"UNKNOWN|UNVERIFIED|CROPPED|TRUNCATED|TBC|TBD|N/?A|\?+)\b.*$|^\W*\?+\W*$|\[\?+\]",
    re.IGNORECASE)


def looks_like_transcription(lines: list[str]) -> bool:
    content = [ln for ln in lines if ln.strip() and not _COMMENT.match(ln)]
    hits = sum(1 for ln in content if _KV.match(ln))
    return hits >= 4 and hits * 3 >= len(content)


def parse_transcription(lines: list[str]) -> tuple[list[LogEvent], dict[str, str]]:
    events: list[LogEvent] = []
    facts: dict[str, str] = {}
    unverified: list[str] = []
    in_notes = False  # inside a section, or after a key, that holds comments
    extend: LogEvent | None = None  # a multi-line error message that may continue on the next line

    def add(idx: int, text: str, severity: Severity, kind: str) -> LogEvent:
        e = LogEvent(line_start=idx, line_end=idx, severity=severity, message=text, kind=kind)
        if kind != "note":
            m = _MESSAGE_CODE.search(text.split("=", 1)[-1])
            e.code = m.group(1) if m else None
        events.append(e)
        return e

    for idx, line in enumerate(lines, start=1):
        if not line.strip():
            extend = None
            continue
        if _COMMENT.match(line):
            continue
        kv = _KV.match(line)
        if kv is None:
            section = _SECTION.match(line)
            if section:
                in_notes = bool(_NOTE_KEY.search(next(g for g in section.groups() if g).upper()))
                extend = None
                continue
            if extend is not None:
                extend.message += f"\n{line.rstrip()}"
                extend.line_end = idx
            elif not in_notes and _MESSAGE_CODE.search(line):
                extend = add(idx, line.strip(), Severity.ERROR, "transcribed")
            else:
                add(idx, line.strip(), Severity.INFO, "note")
            continue

        key, value = kv.group("key"), kv.group("value")
        extend = None
        # ERROR_DESCRIPTION is the error itself; ERROR_CAUSE or FAILURE_ANALYSIS is someone's reading of it.
        if _NOTE_KEY.search(re.sub(r"(^|_)(ERROR|FAILURE)_(DESCRIPTION|SUMMARY|DETAILS?)$", "", key)):
            # ROOT_CAUSE=... and the free text under it are the author's view.
            in_notes = True
            add(idx, line.strip(), Severity.INFO, "note")
            continue
        in_notes = False
        if "SCREENSHOT" in value.upper() and re.search(r"(EXTRACT|SOURCE|TRANSCRI|CAPTURE)", key):
            facts["source_type"] = "screenshot_transcription"
        if not value or _UNREADABLE.search(value):
            unverified.append(key)
            add(idx, line.strip(), Severity.INFO, "transcribed")
            continue
        is_error = bool(_ERROR_KEY.search(key)) and not _COUNT_KEY.search(key) and not re.search(r"_(TYPE|CATEGORY|CLASS|SOURCE)$", key)
        event = add(idx, line.strip(), Severity.ERROR if is_error else Severity.INFO, "transcribed")
        if is_error:
            extend = event
        if key in _KEY_TO_FACT:
            facts.setdefault(_KEY_TO_FACT[key], value)
        if key in ("EXECUTION_STATUS", "RUN_STATUS", "STATUS", "JOB_STATUS"):
            facts["run_status"] = "failed" if re.search(r"fail|error", value, re.I) else value.lower()

    _merge_code_and_message(events)
    facts.setdefault("source_type", "transcription")
    if unverified:
        facts["unverified_fields"] = ", ".join(unverified)
    return events, facts


def _merge_code_and_message(events: list[LogEvent]) -> None:
    """ERROR_CODE=WRT_8004 followed by ERROR_MESSAGE=... describe one error. The message is the
    better evidence, so the code is attached to it and the bare code line stops being an error."""
    errors = [e for e in events if e.severity is Severity.ERROR]
    bare = [e for e in errors if "=" in e.message and e.code and e.message.split("=", 1)[1].strip() == e.code]
    full = [e for e in errors if e not in bare]
    if not full:
        return
    for b in bare:
        b.severity = Severity.INFO
        target = next((e for e in full if e.code in (None, b.code)), None)
        if target is not None:
            target.code = b.code
