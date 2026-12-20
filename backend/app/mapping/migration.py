"""PowerCenter to IDMC (Cloud Data Integration) migration checks.

Given a PowerCenter mapping definition (and, when the failing run is on IDMC, its log), find what
does not carry over or behaves differently in IDMC: datatypes, precision and scale, transformations,
expression functions and built-in variables, workflow tasks, connections, and the export itself.
Each finding proposes a concrete replacement.

Basis of each finding:
- "informatica_docs": Informatica documents it (a reference URL is attached). Checked against the
  PowerCenter to cloud conversion documentation and the CDI function and datatype references;
  Informatica changes these between releases, so the reference is the place to confirm.
- "general_knowledge": the usual IDMC equivalent, not stated as a rule by Informatica; verify in
  your org.
- "log": the failing IDMC run's log shows it (evidence ids and quote attached).
- Every finding also names the object and field in the definition it was found on."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from .definition import MappingDefinition
from .design import EvidenceLike

P2C = "https://onlinehelp.informatica.com/IICS/dev/P2C/en/informatica-intelligent-cloud-services-pc-to-cloud-conversion/"
DOC_CONVERSION = P2C + "PowerCenter_object_conversion.html"
DOC_LIMITATIONS = P2C + "Known_limitations.html"
DOC_DATATYPES = "https://onlinehelp.informatica.com/IICS/prod/CDI/en/qq-cloud-function-reference/Transformation_datatypes.html"
DOC_FUNCTIONS = (
    "https://docs.informatica.com/integration-cloud/data-integration/current-version/function-reference/functions/"
    "function-quick-reference.html"
)


@dataclass
class MigrationFinding:
    id: str
    severity: str  # blocker (will not convert or run) | change (needs a mapping change) | check (verify) | info
    area: str  # datatype | precision | transformation | function | parameter | workflow | connection | export
    object: str  # instance, task or workflow
    item: str  # the field, function, variable or transformation type
    powercenter: str  # what it is in PowerCenter
    idmc: str  # what happens to it in IDMC
    replacement: str  # the concrete change to make
    basis: str  # informatica_docs | general_knowledge | log
    reference: str = ""
    evidence_ids: list[str] = field(default_factory=list)
    quote: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Transformations Informatica lists as converted to a CDI equivalent (PowerCenter_object_conversion).
CONVERTED = {
    "aggregator": "Aggregator", "expression": "Expression", "filter": "Filter", "input transformation": "Input",
    "output transformation": "Output", "java": "Java", "joiner": "Joiner", "labeler": "Labeler",
    "lookup procedure": "Lookup", "rank": "Rank", "router": "Router", "sequence": "Sequence Generator",
    "sequence generator": "Sequence Generator", "sorter": "Sorter", "transaction control": "Transaction Control",
    "union transformation": "Union", "union": "Union", "address validator": "Verifier", "case converter": "Cleanse",
    "standardizer": "Cleanse", "consolidation": "Deduplicate", "decision": "Rule Specification",
    "match": "Deduplicate (identity analysis only)", "parser": "Parse (token parsing only)",
    "normalizer": "Normalizer (up to two output group levels)", "salesforce lookup": "Lookup",
    "stored procedure": "SQL transformation", "sql": "SQL transformation (cloud data warehouse) / SQL",
    "source qualifier": "the source object", "update strategy": "the target's operation (insert/update/upsert/delete)",
    "rule specification": "Rule Specification", "mapplet": "Mapplet",
}
# Usual IDMC replacement for transformations that are not on that list (general knowledge).
REPLACEMENT = {
    "xml parser": "Hierarchy Parser (or Structure Parser with an intelligent structure model)",
    "xml generator": "Hierarchy Builder",
    "xml source qualifier": "a source object with a hierarchical schema, then Hierarchy Parser",
    "http": "Web Services transformation or a REST V2 connection",
    "web services consumer": "Web Services transformation",
    "custom transformation": "Java transformation, or rewrite the logic in Expressions",
    "external procedure": "Java transformation, or a SQL transformation calling a database routine",
    "unstructured data": "Structure Parser with an intelligent structure model",
    "data masking": "Data Masking transformation",
    "application source qualifier": "the connector's own source object",
    "mq source qualifier": "the JMS / MQ connector's source object",
    "salesforce merge": "a Salesforce target with the upsert operation, or a separate data task",
    "salesforce picklist": "a Lookup on the Salesforce picklist metadata, or a static Expression mapping",
}

# PowerCenter transformation-language functions that are not in the CDI function quick reference.
NOT_IN_CDI_FUNCTIONS = {
    "LOOKUP": "an unconnected Lookup called with :LKP.<lookup>(...) or a connected Lookup transformation",
}
_FUNCTION_CALL = re.compile(r"\b([A-Z_][A-Z0-9_]*)\s*\(", re.IGNORECASE)
_SP_CALL = re.compile(r":SP\.([\w$]+)", re.IGNORECASE)

# Built-in variables and parameters that Informatica documents as unsupported or changed.
BUILTINS = [
    (re.compile(r"\$Start\.(StartTime|EndTime)", re.IGNORECASE), "blocker",
     "not supported in taskflows",
     "Set an in-out parameter (for example $$RUN_START) from SYSDATE in the first step and use it instead.",
     DOC_LIMITATIONS),
    (re.compile(r"\$PMSessionRunMode", re.IGNORECASE), "change", "no equivalent; the conversion can hard-code it to Normal",
     "Replace with the literal 'Normal' or an input parameter if the logic depends on recovery mode.", DOC_CONVERSION),
    (re.compile(r"\$PM(FolderName|WorkflowName)|\bWORKFLOWSTARTTIME\b", re.IGNORECASE), "change",
     "needs an in-out parameter in IDMC",
     "Define an in-out parameter that the taskflow sets, and reference it instead of the built-in.", DOC_CONVERSION),
    (re.compile(r"\$PM(Success|Failure)EmailUser", re.IGNORECASE), "change", "values are not carried over",
     "Set the notification recipients on the taskflow's Notification step or the task's e-mail options.", DOC_LIMITATIONS),
]

SUPPORTED_TASKS = {"start", "session", "command", "email", "decision", "assignment", "timer", "worklet"}
TASK_REPLACEMENT = {
    "session": ("info", "becomes a Data task", "None; check the Data task's connections and parameters after conversion."),
    "timer": ("info", "becomes a Wait step", "Check the wait time or schedule on the Wait step."),
    "event-wait": ("change", "no documented equivalent; unsupported tasks become placeholder Command tasks",
                   "Use a File Listener (file arrival) or a Wait step, then replace the placeholder Command task."),
    "event-raise": ("change", "no documented equivalent; unsupported tasks become placeholder Command tasks",
                    "Restructure as taskflow paths (or a subtaskflow) and replace the placeholder Command task."),
    "control": ("change", "no documented equivalent; unsupported tasks become placeholder Command tasks",
                "Use an End step or a Decision path that ends the taskflow, and replace the placeholder Command task."),
}

UNSUPPORTED_CONNECTIONS = {
    "informix": "Informix", "greenplum": "Greenplum", "sap": "SAP (direct conversion)",
}

# Native datatypes Informatica says the conversion cannot convert on SQL Server sources, targets and lookups.
MSSQL_UNCONVERTIBLE = {
    "real": "float (Double) in the table, or re-import the object in IDMC so the field is read as Double",
    "text": "varchar(max) / nvarchar(max) in the table (text is deprecated in SQL Server), then re-import the object",
    "bit": "re-import the object with the IDMC SQL Server connector, or cast in a custom query to tinyint",
    "datetime2": "re-import the object with the IDMC SQL Server connector, or cast to datetime in a custom query if 3 ms precision is enough",
}

_LOG_PATTERNS = [
    (re.compile(r"Transformation \[(?P<obj>[^\]]+)\] is not supported[^\n]*", re.IGNORECASE), "transformation",
     "The run reports a transformation that IDMC does not support.",
     "Replace the transformation with its IDMC equivalent (see the transformation findings) and republish."),
    (re.compile(r"(?:data ?type|datatype)s?\s+(?:mismatch|is not supported|are not supported|not supported)[^\n]*", re.IGNORECASE),
     "datatype", "The run reports a datatype the engine does not accept for this field.",
     "Set the field's transformation datatype explicitly (re-import the source / target object in IDMC) and convert in an Expression."),
    (re.compile(r"operand cannot be converted to a number[^\n]*", re.IGNORECASE), "precision",
     "Informatica documents this runtime error for numeric calculations in converted Expressions.",
     "Turn on Enable High Precision in the task's advanced session properties."),
]


def _first_line(message: str, m: re.Match) -> str:
    start = message.rfind("\n", 0, m.start()) + 1
    end = message.find("\n", m.end())
    return message[start : end if end != -1 else len(message)].strip()


def log_findings(events: Sequence[EvidenceLike]) -> list[MigrationFinding]:
    out: list[MigrationFinding] = []
    for e in events:
        for pat, area, idmc, repl in _LOG_PATTERNS:
            m = pat.search(e.message)
            if not m:
                continue
            prev = next((f for f in out if f.area == area and f.basis == "log"), None)
            if prev:
                if e.evidence_id not in prev.evidence_ids:
                    prev.evidence_ids.append(e.evidence_id)
                continue
            out.append(MigrationFinding(
                "", "blocker" if area != "precision" else "change", area, m.groupdict().get("obj") or "", "", "", idmc, repl,
                "log", DOC_LIMITATIONS if area == "precision" else "", [e.evidence_id], _first_line(e.message, m),
            ))
    return out


def definition_findings(md: MappingDefinition) -> list[MigrationFinding]:
    out: list[MigrationFinding] = []

    def add(*args, **kw) -> None:
        out.append(MigrationFinding("", *args, **kw))

    # --- Transformations ---------------------------------------------------------------------
    for inst in md.instances:
        if inst.kind not in ("transformation", "mapplet"):
            continue
        t = inst.type.strip().lower()
        if inst.kind == "mapplet":
            typed = [f"{f.name} {f.describe()}" for f in inst.fields if f.family != "string"]
            add("change", "datatype", inst.name, "Mapplet Input/Output fields", "typed ports",
                "converted mapplet Input and Output fields are set to string",
                "After publishing, set each Input/Output field back to its datatype"
                + (f": {', '.join(typed[:10])}" if typed else "") + ".",
                "informatica_docs", DOC_CONVERSION)
            continue
        if t in ("source qualifier", "update strategy", "stored procedure"):
            idmc = CONVERTED[t]
            if t == "source qualifier" and any(k.lower() in ("sql query", "user defined join", "source filter") and v.strip()
                                               for k, v in inst.attributes.items()):
                add("check", "transformation", inst.name, "Source Qualifier with SQL override", inst.type,
                    "the override becomes the source object's custom query",
                    "Check the custom query on the source after conversion; field order and datatypes must match the query's columns.",
                    "informatica_docs", DOC_CONVERSION)
            elif t == "stored procedure":
                add("change", "transformation", inst.name, inst.type, inst.type, f"converted to a {idmc}",
                    "Check the SQL transformation's call and its input/output fields; databases other than SQL Server and "
                    "Oracle get a placeholder ODBC connection that you must replace.",
                    "informatica_docs", DOC_CONVERSION)
            continue
        if t == "lookup procedure" and inst.attributes.get("Source Type", "").lower() == "flat file":
            add("blocker", "transformation", inst.name, "Flat file Lookup", inst.type,
                "connected flat file lookups are converted without a lookup object or connection",
                "Create a flat file connection and select the lookup file on the Lookup transformation after conversion.",
                "informatica_docs", DOC_LIMITATIONS)
            continue
        if t in CONVERTED:
            continue
        repl = REPLACEMENT.get(t)
        add("blocker", "transformation", inst.name, inst.type or "unknown transformation", inst.type,
            "not on Informatica's converted list; the conversion leaves a placeholder Expression that you must replace",
            (f"Rebuild it as {repl} (the usual IDMC equivalent, not an Informatica conversion rule; verify in your org)."
             if repl else "Rebuild its logic with IDMC transformations; there is no one-to-one equivalent."),
            "informatica_docs", DOC_CONVERSION)

    # --- Expressions: functions, stored procedure calls, built-in variables ---------------------
    def scan(obj: str, item: str, expr: str) -> None:
        for fn in {m.group(1).upper() for m in _FUNCTION_CALL.finditer(expr)}:
            if fn in NOT_IN_CDI_FUNCTIONS:
                add("change", "function", obj, f"{item}: {fn}()", fn, "not in the IDMC function reference",
                    f"Replace with {NOT_IN_CDI_FUNCTIONS[fn]}.", "informatica_docs", DOC_FUNCTIONS)
        for m in _SP_CALL.finditer(expr):
            add("change", "function", obj, f"{item}: :SP.{m.group(1)}", ":SP. stored procedure call",
                "unconnected Stored Procedures convert to SQL transformations only with at least one input and one output port",
                "Call the routine from a SQL transformation and use its output field in place of :SP.",
                "informatica_docs", DOC_CONVERSION)
        for pat, sev, idmc, repl, ref in BUILTINS:
            for m in {x.group(0) for x in pat.finditer(expr)}:
                add(sev, "parameter", obj, f"{item}: {m}", m, idmc, repl, "informatica_docs", ref)

    for inst in md.instances:
        for f in inst.fields:
            if f.expression:
                scan(inst.name, f.name, f.expression)
        for k, v in inst.attributes.items():
            if v and k.lower() in ("sql query", "source filter", "lookup sql override", "pre sql", "post sql"):
                scan(inst.name, k, v)

    # --- Datatypes and precision ------------------------------------------------------------
    for inst in md.instances:
        db = inst.database_type.lower()
        if inst.kind not in ("source", "target") and not inst.type.lower().startswith("lookup"):
            continue
        for f in inst.fields:
            base = f.base_type.lower()
            if "sql server" in db and base in MSSQL_UNCONVERTIBLE:
                add("blocker", "datatype", inst.name, f.name, f"SQL Server {f.describe()}",
                    f"the conversion cannot convert SQL Server sources, targets or lookups that use {base}",
                    f"Change it: {MSSQL_UNCONVERTIBLE[base]}.", "informatica_docs", DOC_LIMITATIONS)
            if inst.kind == "target" and "oracle" in db and base in ("number", "number(p,s)") and (f.precision == 0 or f.precision > 28):
                add("change", "precision", inst.name, f.name, f"Oracle {f.describe()}",
                    "Oracle Number targets are converted to Decimal with precision 28",
                    "Check that no value needs more than 28 digits; if one does, keep it as a string end to end or run in advanced "
                    "mode, where high precision handles up to 38 digits.",
                    "informatica_docs", DOC_CONVERSION)
    ns = [f"{i.name}.{f.name}" for i in md.instances for f in i.fields if f.family == "datetime" and f.scale > 6]
    if ns:
        add("info", "precision", ns[0].split(".")[0], ", ".join(ns[:8]) + (" ..." if len(ns) > 8 else ""),
            "Date/Time to the nanosecond", "advanced mode (advanced cluster) truncates Date/Time to the microsecond",
            "Only matters if the job runs in advanced mode and nanoseconds are compared or keyed on; otherwise no change.",
            "informatica_docs", DOC_DATATYPES)

    # --- Workflow and taskflow --------------------------------------------------------------
    seen_tasks: set[tuple[str, str]] = set()
    for w in md.workflow_objects:
        if w.get("kind") != "task":
            continue
        t = w.get("type", "").lower()
        name = w.get("name", "")
        expr = w.get("expression", "")
        if expr:
            for pat, sev, idmc, repl, ref in BUILTINS:
                for m in {x.group(0) for x in pat.finditer(expr)}:
                    add(sev, "parameter", name, m, m, idmc, repl, "informatica_docs", ref)
            if t == "assignment" and _nested(expr):
                add("blocker", "function", name, "nested functions in an Assignment task", expr[:120],
                    "nested functions in assignment tasks are not supported",
                    "Split the expression over several Assignment steps (one function each), or compute it in a mapping and pass "
                    "it back as an in-out parameter.", "informatica_docs", DOC_LIMITATIONS)
            continue
        if (t, name) in seen_tasks:
            continue
        seen_tasks.add((t, name))
        if t in TASK_REPLACEMENT:
            sev, idmc, repl = TASK_REPLACEMENT[t]
            basis = "informatica_docs" if t in ("session", "timer") else "general_knowledge"
            add(sev, "workflow", name, w.get("type", ""), w.get("type", ""), idmc, repl, basis, DOC_CONVERSION)
        elif t and t not in SUPPORTED_TASKS:
            add("check", "workflow", name, w.get("type", ""), w.get("type", ""),
                "unsupported tasks become placeholder Command tasks", "Check the conversion report for this task and rebuild it.",
                "informatica_docs", DOC_CONVERSION)

    # --- Connections ------------------------------------------------------------------------
    for inst in md.instances:
        db = inst.database_type.lower()
        for k, label in UNSUPPORTED_CONNECTIONS.items():
            if inst.kind in ("source", "target") and (db == k or db.startswith(k + " ") or (k == "sap" and db.startswith("sap"))):
                add("blocker", "connection", inst.name, inst.database_type, inst.database_type,
                    f"{label} connections are not converted", "Create the IDMC connection manually and assign it after conversion.",
                    "informatica_docs", DOC_CONVERSION)

    # --- The export itself ------------------------------------------------------------------
    facts = md.export_facts
    if int(facts.get("bytes", "0") or 0) > 70 * 1024 * 1024:
        add("blocker", "export", md.name, "export size", f"{int(facts['bytes']) // (1024 * 1024)} MB",
            "exports over 70 MB cannot be scanned", "Split the export into smaller files.", "informatica_docs", DOC_LIMITATIONS)
    if facts.get("unit_separator") == "yes":
        add("blocker", "export", md.name, "ASCII 31 (unit separator)", "present in the export",
            "files containing the ASCII 31 character fail conversion",
            "Remove or replace the character in the XML (often in a delimiter or expression) before converting.",
            "informatica_docs", DOC_LIMITATIONS)
    if int(facts.get("target_load_order_groups", "0") or 0) > 1:
        add("change", "workflow", md.name, "Target load order", f"{facts['target_load_order_groups']} groups",
            "target load order groups are not converted",
            "Recreate the order with separate mappings in a taskflow, or with the target load order on the mapping in IDMC.",
            "informatica_docs", DOC_LIMITATIONS)
    if facts.get("duplicate_session_names"):
        add("blocker", "workflow", md.folder, "duplicate session names", facts["duplicate_session_names"],
            "when several workflows in a folder have sessions with the same name, only one session converts",
            "Rename the sessions so each name is unique in the folder before exporting.", "informatica_docs", DOC_LIMITATIONS)
    hp = next((v for k, v in md.session_attributes.items() if k.lower() == "enable high precision"), None)
    if hp is not None and hp.strip().upper() not in ("YES", "1", "TRUE") and any(
            f.family == "decimal" for i in md.instances if i.kind == "transformation" for f in i.fields):
        add("check", "precision", md.session_attributes.get("session_name", md.name), "Enable high precision", f"session: {hp}",
            "numeric calculations in converted Expressions can fail with 'operand cannot be converted to a number'",
            "Turn on Enable High Precision in the mapping task's advanced session properties if Expressions calculate with decimals.",
            "informatica_docs", DOC_LIMITATIONS)
    return out


def _nested(expr: str) -> bool:
    depth = 0
    calls_at_depth = []
    for m in re.finditer(r"[A-Z_][A-Z0-9_]*\s*\(|\(|\)", expr, re.IGNORECASE):
        tok = m.group(0)
        if tok.endswith("(") and len(tok) > 1:
            calls_at_depth.append(depth)
            depth += 1
        elif tok == "(":
            depth += 1
        else:
            depth -= 1
    return any(d > 0 for d in calls_at_depth)


_ORDER = {"blocker": 0, "change": 1, "check": 2, "info": 3}


def migration_findings(md: MappingDefinition | None, events: Sequence[EvidenceLike] = (), platform: str = "") -> list[MigrationFinding]:
    """Log findings (only for runs on IDMC) first, then definition findings by severity. Ids M1, M2, ..."""
    found = log_findings(events) if platform == "iics" else []
    if md is not None and md.platform == "powercenter":
        found += sorted(definition_findings(md), key=lambda f: _ORDER.get(f.severity, 9))
    for n, f in enumerate(found, 1):
        f.id = f"M{n}"
    return found
