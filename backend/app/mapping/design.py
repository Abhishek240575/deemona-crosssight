"""Deterministic mapping-design checks: datatype, precision and length problems shown by the
failure log, and those visible in the mapping definition (field links that narrow a length or
precision, implicit conversions, decimals that lose digits).

Every finding says what it rests on:
- "log": the failing run's log states it (an evidence id and the quoted text are attached);
- "mapping_definition": the uploaded PowerCenter export shows it (instance and field named);
- "general_knowledge": documented product behaviour, not something this run shows (a reference
  is attached where Informatica documents it).
Claude receives these findings as data and builds its mapping-design recommendation on them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from .definition import FieldDef, InstanceDef, MappingDefinition

DOC_TRANSFORMATION_DATATYPES = (
    "https://onlinehelp.informatica.com/IICS/prod/CDI/en/qq-cloud-function-reference/Transformation_datatypes.html"
)


class EvidenceLike(Protocol):
    evidence_id: str
    message: str


@dataclass
class DesignFinding:
    id: str
    severity: str  # error | warning | info
    kind: str  # length_too_small | precision_too_small | invalid_number | invalid_date | length_narrowing | ...
    basis: str  # log | mapping_definition | general_knowledge
    object: str  # table / instance
    field: str  # column / port, "" when the log does not name it
    current: str  # what is defined today, or "not shown" when neither the log nor the definition says
    recommended: str  # concrete datatype / precision / mapping change
    reason: str
    evidence_ids: list[str] = field(default_factory=list)
    quote: str = ""  # exact log text the finding rests on
    reference: str = ""  # documentation URL for general_knowledge findings

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- Signals in the log ------------------------------------------------------------------------

_ORA_12899 = re.compile(
    r'ORA-12899: value too large for column\s+(?P<col>"?[\w$#]+"?(?:\."?[\w$#]+"?){0,2})\s*\(actual:\s*(?P<actual>\d+),\s*maximum:\s*(?P<max>\d+)\)',
    re.IGNORECASE,
)
_ORA_01438 = re.compile(r"ORA-01438: value larger than specified precision allowed for this column", re.IGNORECASE)
_ORA_01722 = re.compile(r"ORA-01722: invalid number", re.IGNORECASE)
_ORA_DATE = re.compile(r"(ORA-01861|ORA-01843|ORA-01830|ORA-01847|ORA-01858|ORA-01839)[^\n]*", re.IGNORECASE)
_MSSQL_TRUNC = re.compile(
    r"String or binary data would be truncated(?: in table '(?P<table>[^']+)', column '(?P<col>[^']+)')?(?:\. Truncated value: '(?P<val>[^']*)')?",
    re.IGNORECASE,
)
_PG_TOO_LONG = re.compile(r"value too long for type character varying\((?P<max>\d+)\)", re.IGNORECASE)
_PG_NUM_OVERFLOW = re.compile(r"numeric field overflow[^\n]*", re.IGNORECASE)
_SQLSTATE_22001 = re.compile(r"SQLSTATE[\s=:\[-]*22001|String data, right truncation", re.IGNORECASE)
_SQLSTATE_22003 = re.compile(r"SQLSTATE[\s=:\[-]*22003|Numeric value out of range|Arithmetic overflow error", re.IGNORECASE)
_TO_DECIMAL = re.compile(
    r"\[(?P<fn>TO_DECIMAL|TO_INTEGER|TO_BIGINT|TO_FLOAT)\]: invalid string for converting to \w+.*?(?P=fn)\((?P<arg>[\w$]+)",
    re.IGNORECASE | re.DOTALL,
)
_TO_DATE = re.compile(r"\[TO_DATE\]: invalid string for converting to Date.*?TO_DATE\((?P<arg>[\w$]+)", re.IGNORECASE | re.DOTALL)
_IN_TRANSFORMATION = re.compile(r"in transformation \[(?P<t>[^\]]+)\]", re.IGNORECASE)
_INSERT = re.compile(r"(?:INSERT INTO|UPDATE)\s+(?P<table>[\w$#.\"]+)\s*\((?P<cols>[^)]*)\)", re.IGNORECASE)
_OPERAND = re.compile(r"operand cannot be converted to a number", re.IGNORECASE)


def _first_line_with(message: str, m: re.Match) -> str:
    start = message.rfind("\n", 0, m.start()) + 1
    end = message.find("\n", m.end())
    return message[start : end if end != -1 else len(message)].strip()


def _target_table(events: Sequence[EvidenceLike]) -> str:
    for e in events:
        m = _INSERT.search(e.message)
        if m:
            return m.group("table").strip('"')
    return ""


def _split_col(qualified: str) -> tuple[str, str]:
    parts = [p.strip('"') for p in qualified.split(".")]
    if len(parts) == 1:
        return "", parts[0]
    return ".".join(parts[:-1]), parts[-1]


def _round_up_length(n: int) -> int:
    """A target length with headroom over the longest value seen: next multiple of 10 above n * 1.25."""
    return max(n, ((int(n * 1.25) + 9) // 10) * 10)


def _table(name: str) -> str:
    return name.split(".")[-1].strip('"').lower()


class _Ids:
    def __init__(self) -> None:
        self.n = 0

    def next(self) -> str:
        self.n += 1
        return f"D{self.n}"


def log_findings(events: Sequence[EvidenceLike], md: MappingDefinition | None, ids: _Ids) -> list[DesignFinding]:
    out: list[DesignFinding] = []
    table = _target_table(events)
    seen: set[tuple[str, str, str]] = set()

    def add(f: DesignFinding) -> None:
        key = (f.kind, f.object.lower(), f.field.lower())
        if key in seen:
            # Same problem on another record: keep one finding and cite every record.
            prev = next(x for x in out if (x.kind, x.object.lower(), x.field.lower()) == key)
            prev.evidence_ids += [i for i in f.evidence_ids if i not in prev.evidence_ids]
            return
        seen.add(key)
        out.append(f)

    def target_field(obj: str, col: str) -> FieldDef | None:
        if md is None or not col:
            return None
        inst = md.find_target(obj or table) if (obj or table) else None
        return inst.field(col) if inst else None

    for e in events:
        msg = e.message
        for m in _ORA_12899.finditer(msg):
            obj, col = _split_col(m.group("col"))
            actual, maximum = int(m.group("actual")), int(m.group("max"))
            tf = target_field(obj, col)
            add(DesignFinding(
                ids.next(), "error", "length_too_small", "log", obj or table, col,
                tf.describe() if tf else f"length {maximum} (from the error)",
                f"Make {col} at least {actual} long in the target table and the target definition "
                f"(for example VARCHAR2({_round_up_length(actual)}) / string({_round_up_length(actual)})), "
                f"or, if {maximum} is the agreed business length, validate upstream with LENGTH({col}) <= {maximum} "
                f"and route longer values to an error table instead of letting the writer reject them.",
                f"Oracle rejected a value of {actual} characters for a column that holds {maximum}.",
                [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _MSSQL_TRUNC.finditer(msg):
            col = m.group("col") or ""
            obj = m.group("table") or table
            val = m.group("val")
            add(DesignFinding(
                ids.next(), "error", "length_too_small", "log", obj, col,
                (target_field(obj, col).describe() if target_field(obj, col) else "not shown"),
                (f"Widen {col or 'the column'} to hold the incoming values" + (f" (the truncated value starts '{val}')" if val else "")
                 + ", or trim / validate the length in an Expression before the target."),
                "SQL Server refused to truncate a string or binary value.",
                [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _PG_TOO_LONG.finditer(msg):
            add(DesignFinding(
                ids.next(), "error", "length_too_small", "log", table, "", f"character varying({m.group('max')})",
                f"Find the column defined as varchar({m.group('max')}) in {table or 'the target'} that received a longer value; "
                "widen it or validate the length upstream.",
                "PostgreSQL rejected a value longer than the column allows; the message does not name the column.",
                [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _ORA_01438.finditer(msg):
            cands = _decimal_overflow_candidates(md, table)
            add(DesignFinding(
                ids.next(), "error", "precision_too_small", "log", table, ", ".join(c for c in cands[:5]),
                "not shown in the log" if not cands else "see fields named",
                "Compare each numeric column's NUMBER(p,s) with the largest value the mapping sends; raise the precision "
                "(integer digits = p - s) of the column that overflows, or round / validate the value before the target.",
                "Oracle rejected a number with more integer digits than the column's precision allows. The message does not "
                "name the column" + (f"; the mapping definition narrows precision on {', '.join(cands[:5])}." if cands else "."),
                [e.evidence_id], _first_line_with(msg, m),
            ))
        for pat, kind in ((_PG_NUM_OVERFLOW, "precision_too_small"), (_SQLSTATE_22003, "precision_too_small")):
            for m in pat.finditer(msg):
                add(DesignFinding(
                    ids.next(), "error", kind, "log", table, "", "not shown in the log",
                    "Raise the precision of the numeric column that overflows, or validate / round the value before the target.",
                    "The database reported a numeric value out of range for its column.",
                    [e.evidence_id], _first_line_with(msg, m),
                ))
        for m in _SQLSTATE_22001.finditer(msg):
            if _ORA_12899.search(msg) or _MSSQL_TRUNC.search(msg):
                continue
            add(DesignFinding(
                ids.next(), "error", "length_too_small", "log", table, "", "not shown in the log",
                "Widen the string column that receives longer values, or trim / validate the length before the target.",
                "The driver reported string right truncation.", [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _TO_DECIMAL.finditer(msg):
            arg = m.group("arg")
            t = _IN_TRANSFORMATION.search(msg)
            src = _upstream_field(md, t.group("t") if t else "", arg)
            add(DesignFinding(
                ids.next(), "error", "invalid_number", "log", t.group("t") if t else "", arg,
                src.describe() if src else "a string port (the function converts from a string)",
                f"Guard the conversion: IIF(IS_NUMBER(LTRIM(RTRIM({arg}))), {m.group('fn').upper()}(LTRIM(RTRIM({arg}))), NULL) "
                f"and route rows where IS_NUMBER is false to an error table; if {arg} carries thousands separators or a "
                "currency sign, strip them with REPLACESTR first.",
                f"{m.group('fn').upper()} received text that is not a number.", [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _TO_DATE.finditer(msg):
            arg = m.group("arg")
            t = _IN_TRANSFORMATION.search(msg)
            add(DesignFinding(
                ids.next(), "error", "invalid_date", "log", t.group("t") if t else "", arg, "a string port",
                f"Give TO_DATE an explicit format matching the source and guard it: "
                f"IIF(IS_DATE({arg}, 'YYYY-MM-DD'), TO_DATE({arg}, 'YYYY-MM-DD'), NULL) (use the source's real format).",
                "TO_DATE received text that does not match the date format.", [e.evidence_id], _first_line_with(msg, m),
            ))
        if _ORA_01722.search(msg) and not _TO_DECIMAL.search(msg):
            m = _ORA_01722.search(msg)
            cands = _string_to_number_candidates(md, table)
            add(DesignFinding(
                ids.next(), "error", "invalid_number", "log", table, ", ".join(cands[:5]),
                "string linked to a numeric column" if cands else "not shown in the log",
                "Convert explicitly in an Expression (TO_DECIMAL / TO_INTEGER guarded by IS_NUMBER) instead of letting the "
                "database convert text, and send rows that fail IS_NUMBER to an error table.",
                "The database could not convert a text value to a number"
                + (f"; the mapping definition links string ports to numeric columns: {', '.join(cands[:5])}." if cands else "."),
                [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _ORA_DATE.finditer(msg):
            add(DesignFinding(
                ids.next(), "error", "invalid_date", "log", table, "", "not shown in the log",
                "Send a Date/Time port to the date column (convert with TO_DATE and an explicit format in an Expression) "
                "rather than a string the database has to parse with its session NLS_DATE_FORMAT.",
                "Oracle could not read a date value in the format it expected.", [e.evidence_id], _first_line_with(msg, m),
            ))
        for m in _OPERAND.finditer(msg):
            add(DesignFinding(
                ids.next(), "error", "high_precision", "log", "", "", "high precision off or not shown",
                "Set Enable High Precision on the session / mapping task (advanced session properties) and check the "
                "precision of the decimal ports in the calculation.",
                "Informatica documents this error for numeric calculations in Expressions after PowerCenter conversion; "
                "turning on high precision is its documented workaround.",
                [e.evidence_id], _first_line_with(msg, m),
                reference="https://onlinehelp.informatica.com/IICS/dev/P2C/en/informatica-intelligent-cloud-services-pc-to-cloud-conversion/Known_limitations.html",
            ))
    return out


def _incoming(md: MappingDefinition, instance: str, field_name: str):
    for c in md.connectors:
        if c.to_instance.lower() == instance.lower() and c.to_field.lower() == field_name.lower():
            src = md.instance(c.from_instance)
            f = src.field(c.from_field) if src else None
            if f:
                yield src, f


def _upstream_field(md: MappingDefinition | None, instance: str, field_name: str) -> FieldDef | None:
    if md is None or not instance:
        return None
    inst = md.instance(instance)
    if inst and inst.field(field_name):
        return inst.field(field_name)
    return next((f for _, f in _incoming(md, instance, field_name)), None)


def _decimal_overflow_candidates(md: MappingDefinition | None, table: str) -> list[str]:
    if md is None:
        return []
    tgt = md.find_target(table) if table else None
    out = []
    for t in [tgt] if tgt else md.targets():
        for f in t.fields:
            if f.family not in ("decimal", "integer"):
                continue
            for _, up in _incoming(md, t.name, f.name):
                if up.family in ("decimal", "integer", "float") and (up.precision - up.scale) > (f.precision - f.scale) > 0:
                    out.append(f.name)
    return out


def _string_to_number_candidates(md: MappingDefinition | None, table: str) -> list[str]:
    if md is None:
        return []
    tgt = md.find_target(table) if table else None
    out = []
    for t in [tgt] if tgt else md.targets():
        for f in t.fields:
            if f.family in ("decimal", "integer", "float") and any(up.family == "string" for _, up in _incoming(md, t.name, f.name)):
                out.append(f.name)
    return out


# --- Checks on the mapping definition -----------------------------------------------------------

def _high_precision(md: MappingDefinition) -> bool | None:
    for k, v in md.session_attributes.items():
        if k.lower() == "enable high precision":
            return v.strip().upper() in ("YES", "1", "TRUE")
    return None


def definition_findings(md: MappingDefinition, ids: _Ids) -> list[DesignFinding]:
    out: list[DesignFinding] = []
    hp = _high_precision(md)
    for c in md.connectors:
        a, b = md.instance(c.from_instance), md.instance(c.to_instance)
        fa = a.field(c.from_field) if a else None
        fb = b.field(c.to_field) if b else None
        if not (fa and fb):
            continue
        where = f"{c.from_instance}.{c.from_field} -> {c.to_instance}.{c.to_field}"
        if fa.family == "string" and fb.family == "string" and fa.precision and fb.precision and fb.precision < fa.precision:
            out.append(DesignFinding(
                ids.next(), "warning", "length_narrowing", "mapping_definition",
                c.to_instance, c.to_field, f"{fa.describe()} into {fb.describe()}",
                f"Make {c.to_field} {fb.base_type}({fa.precision}) to match {c.from_field}, or cut deliberately with "
                f"SUBSTR({c.from_field}, 1, {fb.precision}) in an Expression and log rows where LENGTH > {fb.precision}.",
                f"{where}: values longer than {fb.precision} characters are truncated by the Integration Service or rejected by the database.",
            ))
        if fa.family in ("decimal", "integer") and fb.family in ("decimal", "integer") and fb.precision and fa.precision:
            ia, ib = fa.precision - fa.scale, fb.precision - fb.scale
            if ib < ia:
                out.append(DesignFinding(
                    ids.next(), "warning", "precision_narrowing", "mapping_definition",
                    c.to_instance, c.to_field, f"{fa.describe()} into {fb.describe()}",
                    f"Give {c.to_field} at least {ia} integer digits, for example {fb.base_type}({ia + max(fb.scale, fa.scale)},{max(fb.scale, fa.scale)}).",
                    f"{where}: the source allows {ia} digits before the decimal point, the receiving field only {ib}; large values overflow.",
                ))
            elif fb.family == "decimal" and fa.family == "decimal" and fb.scale < fa.scale:
                out.append(DesignFinding(
                    ids.next(), "info", "scale_narrowing", "mapping_definition", c.to_instance, c.to_field,
                    f"{fa.describe()} into {fb.describe()}",
                    f"Round explicitly with ROUND({c.from_field}, {fb.scale}) if rounding is intended; otherwise use scale {fa.scale}.",
                    f"{where}: decimal places beyond {fb.scale} are rounded away.",
                ))
        if fa.family == "string" and fb.family in ("decimal", "integer", "float", "datetime"):
            fn = "TO_DATE" if fb.family == "datetime" else "TO_DECIMAL" if fb.family == "decimal" else "TO_INTEGER" if fb.family == "integer" else "TO_FLOAT"
            guard = f"IS_DATE({c.from_field}, '<format>')" if fn == "TO_DATE" else f"IS_NUMBER({c.from_field})"
            out.append(DesignFinding(
                ids.next(), "warning", "implicit_conversion", "mapping_definition", c.to_instance, c.to_field,
                f"{fa.describe()} into {fb.describe()}",
                f"Convert in an Expression: IIF({guard}, {fn}({c.from_field}{', <format>' if fn == 'TO_DATE' else ''}), NULL), "
                "and route failures to an error table.",
                f"{where}: a string is linked straight to a {fb.family} field, so one bad value fails the row (or the database insert).",
            ))
        if fa.family == "datetime" and fb.family == "string" and fb.precision and fb.precision < 19:
            out.append(DesignFinding(
                ids.next(), "warning", "length_narrowing", "mapping_definition", c.to_instance, c.to_field,
                f"{fa.describe()} into {fb.describe()}",
                f"Format explicitly with TO_CHAR({c.from_field}, 'YYYY-MM-DD') (fits 10) or widen {c.to_field} to 29.",
                f"{where}: an implicit Date/Time to string conversion produces more characters than {fb.precision}.",
            ))

    for inst in md.instances:
        for f in inst.fields:
            if f.family != "decimal":
                continue
            if f.precision > 28:
                out.append(DesignFinding(
                    ids.next(), "warning", "decimal_over_28", "general_knowledge", inst.name, f.name, f.describe(),
                    f"Use decimal(28,{min(f.scale, 28)}) or less for {f.name} where the values allow it; keep precision above 28 only "
                    "if the run uses an engine that supports it (advanced mode supports up to 38).",
                    "Informatica documents that decimals with precision over 28 are processed as double even with high precision "
                    "on, so digits beyond about 15 are lost.",
                    reference=DOC_TRANSFORMATION_DATATYPES,
                ))
            elif f.precision > 15 and hp is False and inst.kind == "transformation":
                out.append(DesignFinding(
                    ids.next(), "warning", "high_precision", "mapping_definition", inst.name, f.name, f.describe(),
                    "Turn on Enable High Precision for the session, or reduce the port to 15 digits or fewer.",
                    "The export shows high precision is off; Informatica then processes decimals as double, which keeps about "
                    "15 significant digits.",
                    reference=DOC_TRANSFORMATION_DATATYPES,
                ))
    return out


def design_findings(events: Sequence[EvidenceLike], md: MappingDefinition | None) -> list[DesignFinding]:
    """All findings, log-based first, numbered D1, D2, ... in that order. A definition finding on
    the same target field as a log finding is raised to an error and says which one it explains."""
    ids = _Ids()
    found = log_findings(events, md, ids)
    explains: dict[int, DesignFinding] = {}
    if md is not None:
        from_log = list(found)
        for d in definition_findings(md, ids):
            inst = md.instance(d.object)
            table = _table(inst.definition or inst.name) if inst else _table(d.object)
            match = next((f for f in from_log if f.field.lower() == d.field.lower() and _table(f.object) == table), None)
            if match is not None:
                d.severity = "error"
                d.evidence_ids = list(match.evidence_ids)
                explains[id(d)] = match
            found.append(d)
    for n, f in enumerate(found, 1):
        f.id = f"D{n}"
    for f in found:
        if id(f) in explains:
            f.reason += f" This link explains the log error in {explains[id(f)].id}."
    return found


def relevant_fields(md: MappingDefinition, findings: Iterable[DesignFinding], table: str, limit: int = 150) -> list[dict[str, str]]:
    """A compact list of the definition's fields for the prompt: the failing target's fields first,
    then fields named by findings, then the rest until `limit`."""
    rows: list[dict[str, str]] = []
    named = {(f.object.lower(), f.field.lower()) for f in findings}
    tgt = md.find_target(table) if table else None

    def add(inst: InstanceDef, f: FieldDef) -> None:
        if len(rows) < limit:
            rows.append({"instance": inst.name, "kind": inst.kind, "type": inst.type, "field": f.name, "datatype": f.describe(),
                         **({"expression": f.expression[:300]} if f.expression else {})})

    done: set[tuple[str, str]] = set()
    order = ([tgt] if tgt else []) + [i for i in md.instances if i is not tgt]
    for inst in order:
        for f in inst.fields:
            key = (inst.name.lower(), f.name.lower())
            if inst is tgt or key in named:
                add(inst, f)
                done.add(key)
    for inst in order:
        for f in inst.fields:
            if (inst.name.lower(), f.name.lower()) not in done:
                add(inst, f)
    return rows


def target_table(events: Sequence[EvidenceLike]) -> str:
    return _target_table(events)
