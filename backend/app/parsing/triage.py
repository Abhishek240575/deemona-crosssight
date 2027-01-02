"""Deterministic triage on top of the parsed log: primary error, preliminary category,
evidence selection and the error fingerprint used to find recurring incidents."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .base import LogEvent, ParsedLog, Severity

# Messages that report that something already failed rather than why. They are real
# evidence, but rarely the root cause, so they lose to a more specific error.
_SUMMARY_PATTERNS = re.compile(
    r"(run terminated|terminated unexpectedly|completed with failure|session (?:task instance )?.*failed|"
    r"workflow .* failed|task .* failed|execution (?:failed|terminated)|rolling back|rolled back|"
    r"aborted|has failed|failed to complete|stopped|exited with error|is terminating)",
    re.IGNORECASE,
)


def is_summary(event: LogEvent) -> bool:
    return bool(_SUMMARY_PATTERNS.search(event.message.split("\n", 1)[0]))


def select_primary_error(parsed: ParsedLog) -> LogEvent | None:
    events = [e for e in parsed.events if e.kind != "note"]  # a note is a comment, never the error
    errors = [e for e in events if e.severity.rank >= Severity.ERROR.rank]
    if not errors:
        errors = [e for e in events if e.severity is Severity.WARNING]
    if not errors:
        return None
    # An error carrying a database/HTTP/JVM code is the most specific evidence there is, even
    # when Informatica wraps it in a "task failed" sentence.
    with_external = [e for e in errors if e.external_codes]
    if with_external:
        return with_external[0]
    specific = [e for e in errors if not is_summary(e)]
    if specific:
        return specific[0]
    return errors[0]


# Preliminary category. Claude makes the final call; this gives the UI and the
# similarity search something stable before (or without) the model.
CATEGORIES = [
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

_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("database_constraint", re.compile(
        r"(ORA-00001|ORA-01400|ORA-02291|ORA-02292|unique constraint|duplicate key|primary key violation|"
        r"foreign key|integrity constraint|cannot insert (?:the value )?null|SQLSTATE-23\d{3}|Msg 2627|Msg 2601|Msg 547)",
        re.IGNORECASE)),
    ("authentication", re.compile(
        r"(ORA-01017|ORA-28000|ORA-28001|login failed|invalid username|invalid password|authentication failed|"
        r"invalid credentials|password has expired|SQLSTATE-28000|Msg 18456|401 Unauthorized)",
        re.IGNORECASE)),
    ("schema_mismatch", re.compile(
        r"(ORA-00904|ORA-00942|ORA-00932|ORA-12899|invalid column|table or view does not exist|"
        r"column .* not found|inconsistent datatypes|value too large for column|no such column|"
        r"SQLSTATE-42S0[12]|SQLSTATE-42703|metadata mismatch|field mismatch)",
        re.IGNORECASE)),
    ("permission", re.compile(
        r"(ORA-01031|ORA-00942.*privilege|insufficient privileges|permission denied|access denied|"
        r"not authorized|403 Forbidden|SQLSTATE-42501)",
        re.IGNORECASE)),
    ("database_connectivity", re.compile(
        r"(TNS-\d+|ORA-12\d{3}|ORA-03113|ORA-03114|could not connect|connection refused|connection reset|"
        r"unable to connect|failed to connect|login timeout|establishing a connection|communication link failure|SQLSTATE-08\d{3}|Msg 53\b|"
        r"network adapter could not establish)",
        re.IGNORECASE)),
    ("transformation_logic", re.compile(r"(Expression Fatal Error|\bTE_7002\b)", re.IGNORECASE)),
    ("configuration_or_parameter", re.compile(
        r"(parameter file|reject ?file|\.bad\b|\$\$\w+|mapping parameter|undefined (?:parameter|variable)|invalid (?:connection|configuration)|"
        r"connection .* (?:not found|does not exist)|missing (?:property|parameter))",
        re.IGNORECASE)),
    ("file_not_found", re.compile(
        r"(no such file|file not found|cannot open (?:the )?(?:source |input )?file|does not exist.*file|"
        r"FileNotFoundException|unable to open file)",
        re.IGNORECASE)),
    ("resource_exhaustion", re.compile(
        r"(no space left on device|disk full|out of memory|OutOfMemoryError|ORA-01653|ORA-01652|ORA-04031|"
        r"insufficient memory|cache (?:size|memory) .*exceed|unable to allocate|tablespace)",
        re.IGNORECASE)),
    ("timeout", re.compile(r"(timed? ?out|timeout|deadline exceeded|ORA-01013|lock wait|deadlock|ORA-00060)", re.IGNORECASE)),
    ("lookup_or_cache", re.compile(r"(lookup|\bcache\b|TE_7017|cache file)", re.IGNORECASE)),
    ("source_data_quality", re.compile(
        r"(invalid number|ORA-01722|ORA-01861|ORA-01858|conversion error|data conversion|invalid date|"
        r"transformation error.*row|row rejected|rejected row|unparseable|malformed|parse error|"
        r"invalid (?:character|byte sequence|decimal))",
        re.IGNORECASE)),
    ("agent_or_service_unavailable", re.compile(
        r"(secure agent .*(?:down|unavailable|not running|disconnected)|integration service .*(?:unavailable|not running)|"
        r"no (?:available|active) (?:agent|node)|service unavailable|503 Service Unavailable|DTM process .*(?:crash|terminated))",
        re.IGNORECASE)),
    ("network", re.compile(r"(unknown host|UnknownHostException|SSLHandshakeException|connection timed out|socket)", re.IGNORECASE)),
    ("transformation_logic", re.compile(r"(expression|transformation|aggregator|joiner|router|TE_\d+|TT_\d+|CMN_\d+)", re.IGNORECASE)),
]


def preliminary_category(parsed: ParsedLog, primary: LogEvent | None) -> str:
    texts: list[str] = []
    if primary is not None:
        texts.append(primary.message + " " + " ".join(primary.external_codes))
    texts.extend(e.message + " " + " ".join(e.external_codes) for e in parsed.problems)
    for category, pattern in _CATEGORY_RULES:
        for text in texts[:1]:  # primary error first
            if pattern.search(text):
                return category
    for category, pattern in _CATEGORY_RULES:
        if any(pattern.search(t) for t in texts[1:]):
            return category
    return "unknown"


# --- fingerprinting -------------------------------------------------------------------

_VOLATILE = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b"), "<ts>"),
    (re.compile(r"\b(?:mon|tue|wed|thu|fri|sat|sun) \w{3} +\d{1,2} \d{2}:\d{2}:\d{2} \d{4}\b", re.I), "<ts>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"(?:[a-z]:)?(?:[\\/][\w.$-]+){2,}", re.I), "<path>"),
    (re.compile(r"'[^']*'"), "'<v>'"),
    (re.compile(r'"[^"]*"'), '"<v>"'),
    (re.compile(r"\[\s*\d[\d.,:\s-]*\]"), "[<n>]"),
    (re.compile(r"\[[^\]]*\s[^\]]*\]"), "[<v>]"),  # bracketed values containing spaces
]
_DIGITS = re.compile(r"(?<![A-Z_-])\d+")
_SPACES = re.compile(r"\s+")


def normalize_message(message: str, max_lines: int = 3) -> str:
    """Strip values that change between runs (ids, timestamps, row numbers, literal values)
    while keeping identifiers such as table, constraint and column names, so that the same
    failure on the same object normalises to the same text."""
    text = "\n".join(message.split("\n")[:max_lines])
    for pattern, repl in _VOLATILE:
        text = pattern.sub(repl, text)
    text = _DIGITS.sub("#", text)
    return _SPACES.sub(" ", text).strip().lower()


_REJECT_FILE = re.compile(r"[^\s\[\]'\"<>|=,;()]+\.bad\b", re.IGNORECASE)


def reject_file(text: str) -> str | None:
    """The reject (.bad) file named in a message, exactly as written there."""
    m = _REJECT_FILE.search(text)
    return m.group(0) if m else None


@dataclass
class Fingerprint:
    key: str
    normalized_error: str


def fingerprint(platform: str, primary: LogEvent | None) -> Fingerprint | None:
    if primary is None:
        return None
    normalized = normalize_message(primary.message)
    # The failing reject file is stripped with the other paths and bracketed values above, but two
    # different reject files are two different failures of the same kind.
    reject = reject_file(primary.message)
    if reject:
        normalized = f"{normalized} reject-file:{reject.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1].lower()}"
    basis = "|".join([platform, primary.code or "-", ",".join(sorted(primary.external_codes)), normalized])
    return Fingerprint(key=hashlib.sha256(basis.encode()).hexdigest()[:20], normalized_error=normalized)


# --- evidence selection ----------------------------------------------------------------


def select_evidence(parsed: ParsedLog, primary: LogEvent | None, context: int, limit: int) -> list[LogEvent]:
    """Pick the events Claude needs to see: every warning/error, the primary error, and a few
    events of surrounding context. Order is preserved. If there are more than `limit`, keep the
    primary error's neighbourhood and the earliest/latest problems; the caller records the cut."""
    events = parsed.events
    if parsed.format == "key_value" and len(events) <= limit:
        return list(events)  # a transcription is short, and every line says what was or wasn't readable
    keep: set[int] = set()
    for i, e in enumerate(events):
        if e.is_problem or e is primary:
            for j in range(max(0, i - context), min(len(events), i + context + 1)):
                keep.add(j)
    if primary is not None:
        pidx = events.index(primary)
        for j in range(max(0, pidx - context * 3), min(len(events), pidx + context * 3 + 1)):
            keep.add(j)
    selected = [events[i] for i in sorted(keep)]
    if len(selected) <= limit:
        return selected
    must = {id(primary)} if primary is not None else set()
    problems = [e for e in selected if e.is_problem or id(e) in must]
    if len(problems) >= limit:
        head = problems[: limit // 2]
        tail = problems[-(limit - len(head)) :]
        chosen = {id(e) for e in head + tail} | must
    else:
        chosen = {id(e) for e in problems}
        for e in selected:
            if len(chosen) >= limit:
                break
            chosen.add(id(e))
    return [e for e in selected if id(e) in chosen]
