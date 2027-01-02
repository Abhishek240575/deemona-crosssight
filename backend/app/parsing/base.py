"""Shared data structures for deterministic log parsing.

A parser turns raw log text into an ordered list of LogEvent records. Every event keeps
the 1-based line range it came from, so anything derived from it (the primary error,
Claude's analysis, the UI) can point back at the exact lines of the original log.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Platform(str, Enum):
    POWERCENTER = "powercenter"
    IICS = "iics"


class Severity(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    FATAL = "FATAL"

    @property
    def rank(self) -> int:
        return ["DEBUG", "INFO", "WARNING", "ERROR", "FATAL"].index(self.value)


SEVERITY_ALIASES = {
    "TRACE": Severity.DEBUG,
    "DEBUG": Severity.DEBUG,
    "FINE": Severity.DEBUG,
    "FINER": Severity.DEBUG,
    "FINEST": Severity.DEBUG,
    "CONFIG": Severity.INFO,
    "INFO": Severity.INFO,
    "INFORMATION": Severity.INFO,
    "WARN": Severity.WARNING,
    "WARNING": Severity.WARNING,
    "ERROR": Severity.ERROR,
    "SEVERE": Severity.ERROR,
    "FATAL": Severity.FATAL,
}


def normalize_severity(raw: str) -> Severity:
    return SEVERITY_ALIASES.get(raw.strip().upper(), Severity.INFO)


@dataclass
class LogEvent:
    """One logical log record (a header line plus any continuation lines)."""

    line_start: int
    line_end: int
    severity: Severity
    message: str
    code: str | None = None  # Informatica message code, e.g. WRT_8229, CMN_1022
    timestamp: str | None = None
    thread: str | None = None
    external_codes: list[str] = field(default_factory=list)  # e.g. ORA-00001, SQLSTATE 23505
    evidence_id: str = ""  # assigned after parsing: E1, E2, ...
    # "log": written by Informatica. "transcribed": a log value someone typed in or read off a
    # screenshot. "note": the author's own comment or theory in such a file; never evidence.
    kind: str = "log"

    @property
    def is_problem(self) -> bool:
        return self.severity.rank >= Severity.WARNING.rank

    def ref(self) -> str:
        if self.line_start == self.line_end:
            return f"line {self.line_start}"
        return f"lines {self.line_start}-{self.line_end}"


@dataclass
class ParsedLog:
    platform: Platform
    format: str  # which concrete layout the parser recognised
    events: list[LogEvent]
    facts: dict[str, str]  # workflow, session, mapping, folder, task, run status ...
    total_lines: int
    unparsed_lines: int  # lines that matched no record header and had no record to attach to
    comment_lines: int = 0  # lines starting with #, // or "-- " (skipped)

    @property
    def problems(self) -> list[LogEvent]:
        return [e for e in self.events if e.is_problem]

    def by_evidence_id(self) -> dict[str, LogEvent]:
        return {e.evidence_id: e for e in self.events}
