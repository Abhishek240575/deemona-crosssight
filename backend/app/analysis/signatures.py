"""Deterministic knowledge about failures whose log line is easy to over-read.

For each recognised failure a rule states what the log proves, what it does not prove, the checks
that would settle it, and the highest evidence status an analysis may claim from the log alone.
The rules run without Claude, are handed to Claude as findings, and are enforced on its answer
(app/analysis/analyzer.py). They hold no customer values: everything specific is quoted from the
log, and anything the log does not show is listed as missing."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from ..parsing.base import LogEvent
from ..parsing.triage import reject_file

# Section 7L of the product specification.
REPAIR_TYPES = (
    "expression_repair", "transformation_repair", "mapping_reconstruction", "parameter_correction",
    "connection_correction", "runtime_configuration_correction", "infrastructure_correction", "no_mapping_change",
)
STATUS_ORDER = ("insufficient_evidence", "possible", "probable", "confirmed")

PERMISSION_EVIDENCE = re.compile(
    r"(ORA-01031|insufficient privilege|permission denied|access (?:is )?denied|not authorized|403 Forbidden|SQLSTATE-?\s*42501|"
    r"\bEACCES\b|\b(?:OS |system )?err(?:or|no)\s*[:=#\[(]?\s*13\b|(?:no|lacks?|without|not have)\s+(?:\w+\s+){0,3}(?:permission|privilege))",
    re.IGNORECASE)
_NOT_FOUND = re.compile(r"(no such file|not found|does not exist|cannot find|\bENOENT\b|missing)", re.IGNORECASE)
_OS_ERROR = re.compile(r"(?:\b(?:OS |system )?err(?:or|no)\s*(?:code|number)?\s*[:=#\[(]?\s*)(\d{1,3})\b", re.IGNORECASE)
_PARAM = re.compile(r"\$\$?[A-Za-z_]\w*")
_PARAM_FILE = re.compile(r"(?:[A-Za-z]:)?[^\s\[\]'\"<>|=,;()]*\.(?:prm|param|parm|par)\b", re.IGNORECASE)
PATH = re.compile(r"(?<![\w.$/\\])(?:[A-Za-z]:\\|\\\\|/|\$\w+[\\/])[\w.$-]+(?:[\\/][\w.$-]+)+")


@dataclass
class Check:
    key: str
    kind: str  # test: confirms or refutes the cause. collect: information to obtain first
    check: str
    how: str
    expected_if_confirmed: str


@dataclass
class Signature:
    key: str
    title: str
    observations: list[dict[str, Any]]  # {"statement", "evidence_ids"}: shown by the log
    hypothesis: str  # the likely explanation, worded as one
    max_status: str  # the strongest evidence_status the log alone allows
    max_status_reason: str
    alternatives: list[str]
    not_established: list[str]
    checks: list[Check]
    repair: str
    repair_rationale: str
    recommendations: list[str]
    missing: list[str] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)
    hold_fix_until_validated: bool = False  # the correct fix depends on a value the log does not show
    evidence_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_complete_path(path: str) -> bool:
    """A directory and a file name with no unresolved variable and no sign of truncation."""
    return bool(re.search(r"[\\/]", path)) and "$" not in path and "..." not in path


def _text(events: Sequence[LogEvent]) -> str:
    return "\n".join(e.message for e in events)


def parameters_in(events: Sequence[LogEvent]) -> list[str]:
    return list(dict.fromkeys(p for e in events for p in _PARAM.findall(e.message)))


def value_in_log(param: str, events: Sequence[LogEvent]) -> str | None:
    """The value a log line assigns to a parameter, when one does."""
    pat = re.compile(re.escape(param) + r"\]?\s*(?:=|(?:has|with) (?:the )?value|resolved to|set to)\s*[\['\"]?([^\]'\"\n,;]+)", re.IGNORECASE)
    for e in events:
        m = pat.search(e.message)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


# --- rules ----------------------------------------------------------------------------------------


def _reject_file(events: list[LogEvent]) -> Signature | None:
    init = [e for e in events if e.code == "WRT_8004" or re.search(r"writer initiali[sz]ation failed", e.message, re.I)]
    opening = [e for e in events if re.search(r"(open|creat)", e.message, re.I)
               and re.search(r"(error|fail|cannot|could not|unable)", e.message, re.I)
               and (reject_file(e.message) or re.search(r"reject ?file|bad ?file", e.message, re.I))]
    if not opening:
        return None
    hits = list({id(e): e for e in init + opening}.values())
    ids = [e.evidence_id for e in hits]
    open_ids = [e.evidence_id for e in opening]
    path = next((p for p in (reject_file(e.message) for e in opening) if p), None)
    os_error = next((m.group(1) for e in opening + init if (m := _OS_ERROR.search(e.message))), None)
    text = _text(hits)
    denied = bool(PERMISSION_EVIDENCE.search(text))
    not_found = os_error == "2" or bool(re.search(r"no such file|\bENOENT\b|cannot find the (?:path|file)", text, re.I))

    obs = []
    if init:
        obs.append({"statement": "The target writer failed to initialise.",
                    "evidence_ids": [e.evidence_id for e in init]})
    obs.append({"statement": f"The log reports that a reject file could not be opened: {path}." if path
                else "The log reports that a reject file could not be opened, without naming it.", "evidence_ids": open_ids})
    if os_error:
        obs.append({"statement": f"The operating system error number in the message is {os_error}.",
                    "evidence_ids": [e.evidence_id for e in hits if _OS_ERROR.search(e.message)]})

    missing = ["The original, complete session log of this run.",
               "The reject file directory and file name configured on the target (and the value of any variable they use, such as $PMBadFileDir)."]
    gaps = ["Whether the reject file directory exists on the machine that ran the task."]
    complete = bool(path) and is_complete_path(path)
    if not complete:
        gaps.insert(0, f"The full path. The log shows only \"{path}\", with no resolved directory, so the location CrossSight would need to check is unknown."
                    if path else "The path of the reject file.")
        missing.insert(0, "The complete, resolved path of the reject file.")
    if not denied:
        gaps.append("Whether file permissions are involved. Nothing in this log says access was denied.")

    if denied:
        hypothesis = "The account running the task was refused access to the reject file location."
    elif not_found:
        hypothesis = "Most likely the reject file directory or path is missing or was not resolved on the machine that ran the task."
    else:
        hypothesis = "The reject file location could not be used. The log does not say why."
    return Signature(
        key="writer_reject_file",
        title="Writer could not open its reject file",
        observations=obs, hypothesis=hypothesis, evidence_ids=ids,
        max_status="probable" if (not_found or denied) and complete else "possible",
        max_status_reason="The log shows that the reject file could not be opened, not why the location was unusable"
                          + ("" if complete else ", and the path it shows is incomplete") + ".",
        alternatives=[a for a in (
            None if denied else "The directory exists, but the account running the Secure Agent or Integration Service cannot write to it.",
            "The disk or mount holding the directory was full or unavailable at the time of the run.",
            "The reject file name or directory in the target's settings is wrong, or uses a variable that was not set.") if a],
        not_established=gaps,
        checks=[
            Check("reject_file.full_log", "collect", "Get the original session log and read the complete error",
                  "Download the session log from the run's details in Monitor (IDMC) or Workflow Monitor (PowerCenter).",
                  "The full error line, including the complete reject file path."),
            Check("reject_file.path", "test", "Check the reject file directory the run resolved",
                  "Compare the target's reject file directory and file name with the path in the full session log.",
                  "The directory is empty, misspelled, or contains a variable that was not resolved."),
            Check("reject_file.filesystem", "test", "Check that directory on the machine that ran the task",
                  "On that Secure Agent or Integration Service host: ls -ld <directory> and df -h <directory> (Windows: dir and free space).",
                  "The directory does not exist, is not writable by the service account, or its disk is full."),
            Check("reject_file.runtime", "collect", "Confirm which Secure Agent ran the task and which account it runs as",
                  "Read the runtime environment and agent in the run's details, then the agent's service account on that host.",
                  "The agent host and the account whose access matters."),
        ],
        repair="runtime_configuration_correction",
        repair_rationale="The failure is in where the writer puts its reject file. Nothing in the log points at the mapping's logic, so the mapping should not be changed.",
        recommendations=[
            "Once the checks identify the location, create the directory or correct the target's reject file directory, then rerun.",
        ],
        missing=missing,
    )


def _parameter_file(events: list[LogEvent]) -> Signature | None:
    hits = [e for e in events if (re.search(r"parameter file", e.message, re.I) or _PARAM_FILE.search(e.message))
            and re.search(r"(not found|no such file|does not exist|cannot|could not|unable|fail|missing|error)", e.message, re.I)
            and e.is_problem]
    if not hits:
        return None
    path = next((m.group(0) for e in hits if (m := _PARAM_FILE.search(e.message))), None)
    said_missing = bool(_NOT_FOUND.search(_text(hits)))
    ids = [e.evidence_id for e in hits]
    params = [p for p in parameters_in(events) if not p.startswith("$PM")]
    unknown = [p for p in params if value_in_log(p, events) is None]
    name = path or "the parameter file"
    obs = [{"statement": f"The log reports that {name} " + ("was not found." if said_missing else "could not be used."), "evidence_ids": ids}]
    if params:
        obs.append({"statement": f"The log names these parameters: {', '.join(params)}.",
                    "evidence_ids": [e.evidence_id for e in events if _PARAM.search(e.message)]})
    missing = ["Where the file was expected to come from (who or what delivers it) and whether it was delivered for this run."]
    if path and not is_complete_path(path):
        missing.insert(0, f"The directory in which {path} was looked for; the log shows only the file name.")
    missing += [f"The value of {p}. CrossSight does not supply or guess parameter values." for p in unknown]
    return Signature(
        key="parameter_file_missing",
        title="Parameter file missing" if said_missing else "Parameter file could not be used",
        observations=obs, evidence_ids=ids,
        hypothesis=f"The run depends on {name}, which was not available where the run looked for it." if said_missing
                   else f"The run depends on {name} and could not read it. The log does not say why.",
        max_status="confirmed" if said_missing else "possible",
        max_status_reason="The log itself says the file was not found. It does not say why the file was absent." if said_missing
                          else "The log shows that the parameter file could not be used, not that it is missing.",
        alternatives=["The file exists under another name or directory than the task is configured with.",
                      "The file was delivered late, or was moved or archived before the run.",
                      "The task ran on a different Secure Agent or node from the one that holds the file."],
        not_established=["Why the file was not there: never delivered, moved, renamed, or looked for in the wrong place."],
        checks=[
            Check("parameter_file.exists", "test", "Check whether the file exists where the run looked for it",
                  f"On the machine that ran the task, list the directory and look for {path.rsplit('/', 1)[-1] if path else 'the file named in the task'}.",
                  "The file is absent, or present only under another name or directory."),
            Check("parameter_file.configured", "test", "Compare the configured parameter file name and directory with the one in the log",
                  "Open the mapping task (IDMC) or the session and workflow properties (PowerCenter) and read the parameter file settings.",
                  "The configured name or directory differs from where the file is delivered."),
            Check("parameter_file.owner", "collect", "Ask the owner of the file for the version meant for this run",
                  "Find the job or team that generates it, and get the approved copy.", "The approved file, with its values."),
        ],
        repair="parameter_correction",
        repair_rationale="A missing parameter file is a dependency of the run, not a fault in the mapping, so the mapping should not be changed.",
        recommendations=[
            f"Restore {name} from its owner or source control, or correct the parameter file setting on the task, then rerun.",
            "Do not rerun with made-up values: a wrong date or filter loads wrong data without an error.",
        ],
        checklist=[
            f"Get the approved {name} from its owner." + (f" It must define {', '.join(params)}." if params else ""),
            "Check that every parameter the mapping uses has a value, and that section headings match the folder, workflow and session or task names.",
            "Place the file in the directory the task is configured to read, on every Secure Agent in the group or every node that can run it.",
            "Check that the account running the agent or service can read it.",
            "Run the task in a non-production environment first, and read the values it resolved in the session log.",
            "Rerun in production after approval, then compare row counts with the last good run.",
        ],
        missing=missing,
    )


_EXPRESSION = re.compile(r"expression\s*\[(?P<e>(?:[^\[\]]|\[[^\]]*\])+)\]", re.IGNORECASE)
_KV_EXPRESSION = re.compile(r"^\s*(?:\w*EXPRESSION)\s*[=:]\s*(?P<e>.+)$", re.IGNORECASE | re.MULTILINE)
_DATE = re.compile(r"(TO_DATE|converting to (?:a )?date|invalid (?:string for )?.{0,30}date|date conversion)", re.IGNORECASE)
_NUMBER = re.compile(r"(TO_(?:DECIMAL|INTEGER|BIGINT|FLOAT)|converted to a number|invalid number|converting to (?:a )?(?:number|decimal|integer))", re.IGNORECASE)
_TRANSFORMATION = re.compile(r"(?:in |at )?transformation\s*\[([^\]]+)\]", re.IGNORECASE)


def failed_expression(events: Sequence[LogEvent]) -> str | None:
    for pattern in (_EXPRESSION, _KV_EXPRESSION):
        for e in events:
            m = pattern.search(e.message)
            if m and not m.group("e").strip().startswith("<<"):
                return m.group("e").strip()
    return None


def _expression(events: list[LogEvent]) -> Signature | None:
    hits = [e for e in events if e.is_problem and (e.code == "TE_7002" or "TE_7002" in e.message or "Expression Fatal Error" in e.message)]
    if not hits:
        return None
    related = hits + [e for e in events if e not in hits and _KV_EXPRESSION.search(e.message)]
    text = _text(related)
    what = "date" if _DATE.search(text) else "number" if _NUMBER.search(text) else None
    expr = failed_expression(related)
    trans = next((m.group(1) for e in related if (m := _TRANSFORMATION.search(e.message))), None)
    params = [p for p in dict.fromkeys(_PARAM.findall(expr or text)) if not p.startswith("$PM")]
    unknown = [p for p in params if value_in_log(p, events) is None]
    ids = [e.evidence_id for e in hits]
    obs = [{"statement": "An expression failed while the mapping was running"
            + (f", in transformation {trans}" if trans else "")
            + (f": a value could not be converted to a {what}." if what else "."), "evidence_ids": ids}]
    if expr:
        obs.append({"statement": f"The expression in the log is: {expr}",
                    "evidence_ids": [e.evidence_id for e in related if expr.split("\n", 1)[0] in e.message]})
    missing = [f"The value {p} had in this run." for p in unknown]
    if not expr:
        missing.append("The original expression from the mapping; the log does not show it.")
    if not params:
        missing.append("The input value that failed.")
    subject = f"the value of {', '.join(params)}" if params else "the input value"
    return Signature(
        key="expression_conversion" if what else "expression_error",
        title=f"{what.capitalize()} conversion failed in an expression" if what else "An expression failed",
        observations=obs, evidence_ids=ids,
        hypothesis=f"Most likely {subject} does not have the form the expression expects for a {what}." if what
                   else "The expression received a value or type it cannot handle.",
        max_status="probable" if expr else "possible",
        max_status_reason="The log shows which conversion failed, but not the value that made it fail." if what
                          else "The log shows that the expression failed, but not the value it was given.",
        alternatives=[a for a in (
            f"{params[0]} is empty or was never resolved, so the expression was given its name or a blank." if params else "The input is empty or null for some rows.",
            "The format written in the expression is wrong for the values that normally arrive." if what == "date" else None,
            "The source changed the type or layout of the field.") if a],
        not_established=[f"What {subject} was in this run. Without it, CrossSight can't tell a wrong value from a wrong expression."],
        checks=[
            Check("expression.effective_value", "collect", f"Get {subject} in the failing run",
                  "Read the resolved parameter values at the start of the session log and in the parameter file used by the run." if params
                  else "Find the failing row in the session log with verbose data tracing, or query the source for values that do not convert.",
                  "The exact text that was passed to the conversion."),
            Check("expression.format", "test", "Compare that value with the format in the expression",
                  "Put the value and the format string side by side, including separators, time part, fractional seconds and time zone." if what == "date"
                  else "Check the value for blanks, separators, signs, text and length against the target type.",
                  "The value does not match what the expression expects."),
        ],
        repair="expression_repair",
        repair_rationale="The failure is inside one expression. Whether to correct the expression or the value it is given depends on the value, which has to be looked up first.",
        recommendations=["Look up the actual value first. Correct the value if it is wrong, or the expression if the value is valid but in another format."],
        missing=missing, hold_fix_until_validated=True,
    )


_RULES = (_reject_file, _parameter_file, _expression)


def match_signatures(events: Sequence[LogEvent]) -> list[Signature]:
    """Every rule that applies, in log order of its first evidence. Notes written by a person in a
    transcription are ignored."""
    usable = [e for e in events if e.kind != "note"]
    found = [s for rule in _RULES if (s := rule(usable)) is not None]
    order = {e.evidence_id: n for n, e in enumerate(usable)}
    return sorted(found, key=lambda s: min((order.get(i, 10**9) for i in s.evidence_ids), default=10**9))


def extracted_entities(events: Sequence[LogEvent]) -> dict[str, list[str]]:
    """Concrete values quoted from the log, for display next to the evidence."""
    usable = [e for e in events if e.kind != "note"]
    problems = [e for e in usable if e.is_problem]
    text = _text(problems)
    files = [f for e in problems if (f := reject_file(e.message))]
    files += [m.group(0) for m in _PARAM_FILE.finditer(text)] + PATH.findall(text)
    codes = [c for e in problems for c in ([e.code] if e.code else []) + e.external_codes]
    expr = failed_expression([e for e in usable if e.is_problem or _KV_EXPRESSION.search(e.message)])
    uniq = lambda xs: [x for x in dict.fromkeys(xs)]  # noqa: E731
    files = uniq(files)
    files = [f for f in files if not any(f != g and f in g for g in files)]
    return {"error_codes": uniq(codes), "files": files, "parameters": parameters_in(usable),
            "expressions": [expr] if expr else [], "os_errors": uniq(n for n in _OS_ERROR.findall(text) if int(n) < 134)}
