"""Deterministic parser for Informatica PowerCenter and IICS/IDMC logs.

The parser recognises several record layouts that occur in real logs. A line that starts
a record is matched by one of the HEADER_PATTERNS; any following line that does not start
a record (stack traces, multi-line database errors) is a continuation of the previous one.

Layouts handled:
  pc_session     PowerCenter 9.x/10.x text session log
                 2024-03-15 02:15:01 : ERROR : (8812 | WRITER_1_*_1) : (IS | IS_DEV) : node01 : WRT_8229 : Database errors...
  pc_workflow    PowerCenter workflow log / older session log
                 ERROR : LM_36320 [Fri Mar 15 02:15:02 2024] : (8810|2911) Session task instance [s_x] : [...]
  pc_export      Log Viewer export, tab separated
                 ERROR<TAB>3/15/2024 2:15:01 AM<TAB>node01<TAB>WRITER_1_*_1<TAB>WRT_8229<TAB>Database errors...
  iics_session   IICS / IDMC Data Integration session log
                 2024-03-15 02:15:01.512 <TASK_7f3a-WRITER_1_*_1> SEVERE: [WRT_8229] Database errors...
  key_value      KEY=VALUE transcription of a run (for example typed from a monitor screenshot), see transcription.py
  generic_ts_level  timestamp, level, optional [component] (IDMC agent / connector logs, exports)
                 2026-12-09 01:14:33.043 ERROR [OracleConnector] ORA-12170: TNS:Connect timeout occurred

Comment lines (#, //, "-- ") are skipped and counted, never treated as events.

Nothing here calls a model. Same input, same output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .base import LogEvent, ParsedLog, Platform, Severity, normalize_severity
from .transcription import looks_like_transcription, parse_transcription

_SEV = r"(?P<sev>TRACE|DEBUG|INFO|WARNING|WARN|ERROR|FATAL|SEVERE|FINE|FINER|FINEST|CONFIG)"
_CODE = r"[A-Z][A-Z0-9]{1,15}_\d{1,6}"


@dataclass(frozen=True)
class HeaderPattern:
    name: str
    regex: re.Pattern[str]
    platform_hint: Platform


HEADER_PATTERNS: list[HeaderPattern] = [
    HeaderPattern(
        "iics_session",
        re.compile(
            r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s+<(?P<thread>[^>]*)>\s+"
            + _SEV
            + r":?\s+(?:\[(?P<code>" + _CODE + r")\]\s*:?\s*)?(?P<msg>.*)$"
        ),
        Platform.IICS,
    ),
    HeaderPattern(
        "pc_session",
        re.compile(
            r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*:\s*"
            + _SEV
            + r"\s*:\s*\((?P<pid>\d+)\s*\|\s*(?P<thread>[^)]*)\)\s*:\s*\([^)]*\)\s*:\s*(?P<node>[^:]*?)\s*:\s*"
            r"(?:(?P<code>" + _CODE + r")\s*:\s*)?(?P<msg>.*)$"
        ),
        Platform.POWERCENTER,
    ),
    HeaderPattern(
        "pc_workflow",
        re.compile(
            r"^" + _SEV + r"\s*:\s*(?P<code>" + _CODE + r")\s*\[(?P<ts>[^\]]+)\]\s*:\s*"
            r"(?:\((?P<thread>[^)]*)\)\s*)?(?P<msg>.*)$"
        ),
        Platform.POWERCENTER,
    ),
    HeaderPattern(
        "pc_export",
        re.compile(
            r"^" + _SEV + r"\t(?P<ts>[^\t]*)\t(?P<node>[^\t]*)\t(?P<thread>[^\t]*)\t(?P<code>" + _CODE + r")?\t(?P<msg>.*)$"
        ),
        Platform.POWERCENTER,
    ),
    HeaderPattern(
        "generic_ts_level",
        re.compile(
            r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
            r"\[?" + _SEV + r"\]?\s*:?\s+(?:\[(?P<thread>[^\]]*)\]\s*:?\s*)?"
            r"(?:(?P<code>" + _CODE + r")\s*:\s*)?(?P<msg>.*)$"
        ),
        Platform.IICS,
    ),
]

# Lines that are comments in a hand-made or annotated log. They are never events.
_COMMENT = re.compile(r"^\s*(?:#|//|--\s)")

# Error codes raised by systems underneath Informatica (databases, JVM). These are usually
# closer to the real cause than the Informatica wrapper code that reports them.
_EXTERNAL_CODE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b((?:ORA|TNS|PLS)-\d{5})\b"), "{0}"),
    (re.compile(r"\bMsg (\d+), Level \d+"), "MSSQL-{0}"),
    (re.compile(r"\b(SQL\d{4,5}[NCW])\b"), "DB2-{0}"),
    (re.compile(r"SQLSTATE\s*[=:]?\s*\[?([0-9A-Z]{5})\b"), "SQLSTATE-{0}"),
    (re.compile(r"\[Teradata Database\]\s*\[Error (\d+)\]"), "TD-{0}"),
    (re.compile(r"\bHTTP(?:/\d(?:\.\d)?)?\s+([45]\d\d)\b"), "HTTP-{0}"),
    (re.compile(r"\b((?:java|javax|org|com|net)\.[\w$]+(?:\.[\w$]+)*(?:Exception|Error))\b"), "{0}"),
]


def extract_external_codes(text: str) -> list[str]:
    found: list[str] = []
    for pattern, template in _EXTERNAL_CODE_PATTERNS:
        for m in pattern.finditer(text):
            code = template.format(m.group(1))
            if code not in found:
                found.append(code)
    return found


# Facts that Informatica writes in well-known INFO messages. Best effort: a missing fact is
# simply absent, never guessed.
_FACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("session", re.compile(r"Initializing session \[([^\]]+)\]")),
    ("session", re.compile(r"Session task instance \[([^\]]+)\]")),
    ("workflow", re.compile(r"Workflow:\s*\[([^\]]+)\]")),
    ("workflow", re.compile(r"execution of workflow \[([^\]]+)\]")),
    ("folder", re.compile(r"Folder:\s*\[([^\]]+)\]")),
    ("folder", re.compile(r"workflow \[[^\]]+\] in folder \[([^\]]+)\]")),
    ("repository", re.compile(r"Repository Name:\s*\[([^\]]+)\]")),
    ("run_id", re.compile(r"Run Id\s*[:=]?\s*\[?(\d+)\]?", re.IGNORECASE)),
    ("mapping", re.compile(r"Mapping name:\s*\[?([^\]\s,]+?)\]?(?:[.,\s]|$)")),
    ("mapping", re.compile(r"\bmapping \[([^\]]+)\]", re.IGNORECASE)),
    ("mapping", re.compile(r"^Mapping\s*[:=]\s*\[?([\w.$-]+)")),
    ("integration_service", re.compile(r"Integration Service:?\s*\[([^\]]+)\]")),
    ("connection", re.compile(r"Database connection \[([^\]]+)\]")),
    ("connection", re.compile(r"\bConnection(?: name)?\s*[:=]?\s*\[([^\]]+)\]")),
    ("task", re.compile(r"(?:Mapping task|Taskflow|Task) name:?\s*\[([^\]]+)\]")),
    ("task", re.compile(r"\b(?:Mapping task|Taskflow)\s+\[?([A-Za-z][\w.$-]*)\]?\s+(?:started|starting|initiali[sz])", re.IGNORECASE)),
    ("secure_agent", re.compile(r"Secure Agent(?: name)?\s*(?:[:=]\s*\[?|\[)([\w.-]+)\]?")),
    ("runtime_environment", re.compile(r"Runtime Environment\s*(?:[:=]\s*\[?|\[)([\w.-]+)\]?", re.IGNORECASE)),
]

# Row counts. Informatica words these differently per product and version, so match the
# common shapes ("Source rows read: 0", "Rejected rows [3]", "Applied rows = 10").
_ROW_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rows_read", re.compile(r"\b(?:source )?rows? read\s*[:=\[]\s*(\d+)|\bread rows?\s*[:=\[]\s*(\d+)", re.IGNORECASE)),
    ("rows_written", re.compile(r"\b(?:target )?rows? (?:written|loaded|inserted)\s*[:=\[]\s*(\d+)|\bapplied rows\s*[:=\[]\s*(\d+)|\bsuccess rows\s*[:=\[]\s*(\d+)", re.IGNORECASE)),
    ("rows_rejected", re.compile(r"\brejected rows\s*[:=\[]\s*(\d+)|\brows? rejected\s*[:=\[]\s*(\d+)|\berror rows\s*[:=\[]\s*(\d+)", re.IGNORECASE)),
]

# What exactly failed. Read only from warning and error records, the most severe first, so an INFO line that
# merely names a transformation or a parameter file is never reported as the failed one.
_FAILURE_FACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("failed_transformation", re.compile(r"\b(?:in|at|for|of)\s+(?:the\s+)?transformation\s*:?\s*\[([^\]]+)\]", re.IGNORECASE)),
    ("failed_transformation", re.compile(r"\btransformation\s*:?\s*\[(?!<<)([\w.$ -]+)\]", re.IGNORECASE)),
    ("failed_port", re.compile(r"\bport\s*:?\s*\[([^\]]+)\]", re.IGNORECASE)),
    ("parameter_file", re.compile(r"\bparameter file\s*:?\s*\[([^\]]+)\]", re.IGNORECASE)),
    ("parameter_file", re.compile(r"([^\s\[\]'\"()<>]+\.(?:prm|param|parm))\b", re.IGNORECASE)),
    ("reject_file", re.compile(r"([^\s\[\]'\"()<>]+\.bad)\b", re.IGNORECASE)),
]
_EXPRESSION_START = re.compile(r"\bexpression\s*:?\s*\[(?!<<)", re.IGNORECASE)


def _bracketed(text: str, start: int) -> str | None:
    """The text up to the bracket that closes the one before `start`, allowing brackets inside it."""
    depth = 1
    for i in range(start, len(text)):
        depth += (text[i] == "[") - (text[i] == "]")
        if depth == 0:
            return text[start:i].strip() or None
    return None  # cut off in the log: report nothing rather than part of an expression


def _failure_facts(events: list[LogEvent]) -> dict[str, str]:
    facts: dict[str, str] = {}
    problems = [e for e in events if e.is_problem]
    for event in [e for e in problems if e.severity is not Severity.WARNING] + [e for e in problems if e.severity is Severity.WARNING]:
        for key, pattern in _FAILURE_FACT_PATTERNS:
            if key not in facts and (m := pattern.search(event.message)):
                facts[key] = m.group(1).strip()
        if "failed_expression" not in facts and (m := _EXPRESSION_START.search(event.message)):
            if expression := _bracketed(event.message, m.end()):
                facts["failed_expression"] = expression
    return facts


_FAILURE_STATUS = re.compile(
    r"(completed with failure|run terminated|session failed|workflow .* failed|task .* failed|"
    r"\bfailed\b.*\bstatus\b|status \[?failed\]?|terminated unexpectedly)",
    re.IGNORECASE,
)
_SUCCESS_STATUS = re.compile(r"(completed successfully|succeeded)", re.IGNORECASE)


def _match_header(line: str) -> tuple[HeaderPattern, re.Match[str]] | None:
    for pattern in HEADER_PATTERNS:
        m = pattern.regex.match(line)
        if m:
            return pattern, m
    return None


_HINTS = {p.name: p.platform_hint for p in HEADER_PATTERNS}
_EMBEDDED_CODE = re.compile(r"\[(" + _CODE + r")\]")


def detect_platform(text: str, layout_counts: dict[str, int]) -> Platform:
    iics_markers = ("IICS", "Informatica Intelligent Cloud", "Secure Agent", "IDMC", "Data Integration Server", "Taskflow", "Runtime Environment")
    if any(m in text[:200_000] for m in iics_markers):
        return Platform.IICS
    iics = sum(n for name, n in layout_counts.items() if _HINTS.get(name) is Platform.IICS)
    pc = sum(n for name, n in layout_counts.items() if _HINTS.get(name) is Platform.POWERCENTER)
    return Platform.IICS if iics > pc else Platform.POWERCENTER


def parse_log(text: str, platform: Platform | None = None) -> ParsedLog:
    """Parse raw log text. `platform` overrides auto-detection when the caller knows it."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    events: list[LogEvent] = []
    layout_counts: dict[str, int] = {}
    unparsed = 0
    current: LogEvent | None = None

    comments = 0
    for idx, line in enumerate(lines, start=1):
        if _COMMENT.match(line):
            comments += 1
            continue
        hit = _match_header(line)
        if hit:
            pattern, m = hit
            layout_counts[pattern.name] = layout_counts.get(pattern.name, 0) + 1
            gd = m.groupdict()
            current = LogEvent(
                line_start=idx,
                line_end=idx,
                severity=normalize_severity(gd["sev"]),
                message=(gd.get("msg") or "").strip(),
                code=gd.get("code") or None,
                timestamp=(gd.get("ts") or "").strip() or None,
                thread=(gd.get("thread") or "").strip() or None,
            )
            events.append(current)
            continue
        if not line.strip():
            continue
        if current is not None:
            current.message = f"{current.message}\n{line.rstrip()}"
            current.line_end = idx
        else:
            unparsed += 1

    transcribed_facts: dict[str, str] = {}
    layout = None
    if not events and looks_like_transcription(lines):
        events, transcribed_facts = parse_transcription(lines)
        layout, unparsed = "key_value", 0
    if not events:
        # No known layout. Fall back to one event per non-empty line so plain-text error
        # snippets (an IICS activity-log errorMsg, a pasted email excerpt) still get evidence.
        events = _plain_events(lines)
        unparsed = 0

    for n, event in enumerate(events, start=1):
        event.evidence_id = f"E{n}"
        if event.code is None:
            # e.g. "Data task X failed. Error: [WRT_8229] Database errors occurred"
            m = _EMBEDDED_CODE.search(event.message.split("\n", 1)[0])
            if m:
                event.code = m.group(1)
        event.external_codes = extract_external_codes(event.message)

    detected = platform or detect_platform(text, layout_counts)
    layout = layout or (max(layout_counts, key=layout_counts.get) if layout_counts else "plain_text")
    # Notes are someone's comments, not output of the run, so no fact is read from them.
    run_events = [e for e in events if e.kind != "note"]
    facts = {**extract_facts(run_events), **_failure_facts(run_events), **transcribed_facts}
    return ParsedLog(
        platform=detected,
        format=layout,
        events=events,
        facts=facts,
        total_lines=len(lines),
        unparsed_lines=unparsed,
        comment_lines=comments,
    )


_PLAIN_ERROR = re.compile(r"\b(error|fail(?:ed|ure)?|exception|fatal|severe|ORA-\d{5}|denied|refused)\b", re.IGNORECASE)
_PLAIN_WARN = re.compile(r"\bwarn(?:ing)?\b", re.IGNORECASE)


def _plain_events(lines: list[str]) -> list[LogEvent]:
    events: list[LogEvent] = []
    for idx, line in enumerate(lines, start=1):
        if not line.strip() or _COMMENT.match(line):
            continue
        if _PLAIN_ERROR.search(line):
            sev = Severity.ERROR
        elif _PLAIN_WARN.search(line):
            sev = Severity.WARNING
        else:
            sev = Severity.INFO
        events.append(LogEvent(line_start=idx, line_end=idx, severity=sev, message=line.strip()))
    return events


def extract_facts(events: list[LogEvent]) -> dict[str, str]:
    facts: dict[str, str] = {}
    for event in events:
        for key, pattern in _FACT_PATTERNS:
            if key in facts:
                continue
            m = pattern.search(event.message)
            if m and m.group(1).strip():
                facts[key] = m.group(1).strip()
        for key, pattern in _ROW_PATTERNS:
            m = pattern.search(event.message)
            if m:
                facts[key] = next(g for g in m.groups() if g is not None)  # last report wins
        if event.timestamp and "first_timestamp" not in facts:
            facts["first_timestamp"] = event.timestamp
        if event.timestamp:
            facts["last_timestamp"] = event.timestamp

    # Run status: the last explicit status message wins.
    for event in reversed(events):
        first_line = event.message.split("\n", 1)[0]
        if _FAILURE_STATUS.search(first_line):
            facts["run_status"] = "failed"
            break
        if _SUCCESS_STATUS.search(first_line):
            facts["run_status"] = "succeeded"
            break
    if "run_status" not in facts and any(e.severity in (Severity.ERROR, Severity.FATAL) for e in events):
        facts["run_status"] = "errors_logged"
    return facts
