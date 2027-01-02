"""The levels of validation that need no PowerCenter: structure (V1), expressions (V2), metadata (V3) and
regression (R). Platform (V4) and execution (V5) are judged from evidence, in evidence.py.

A level is `passed` only when everything it covers was looked at. When something could not be checked it is
`incomplete`, with a list of what was not."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from ..expression import NUMBER, STRING, type_of
from ..model import OPAQUE_KINDS, Finding, Mapping, Transformation
from ..repair.verify import all_findings
from .evaluate import evaluate

VERSION = "validation-1"
LEVELS = {"V1": "Structure", "V2": "Expressions", "V3": "Metadata", "V4": "PowerCenter import", "V5": "Test run", "R": "Regression"}
STATIC = ("V1", "V2", "V3", "R")

_V2 = {"expression_syntax", "function_arguments", "datatype_mismatch", "date_format", "aggregate_misplaced", "lookup_condition", "join_condition",
       "router_same_condition", "unknown_name", "parameter_not_declared"}
_V3 = {"link_datatype", "null_into_required_field", "required_target_field_not_fed"}
_NOT_CHECKED = {"function_not_checked", "expression_not_checked"}


@dataclass
class Level:
    level: str
    status: str  # passed | failed | incomplete
    summary: str
    items: list[dict[str, str]] = field(default_factory=list)  # {"kind": problem | known | not_checked | checked, "text"}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _level(name: str, problems: list[str], known: list[str], unchecked: list[str], good: str, checked: list[str] | None = None) -> Level:
    status = "failed" if problems else "incomplete" if unchecked else "passed"
    summary = (f"{len(problems)} problem{'s' * (len(problems) != 1)} found." if problems else good) + \
        (f" {len(unchecked)} thing{'s' * (len(unchecked) != 1)} could not be checked." if unchecked else "") + \
        (f" {len(known)} warning{'s were' if len(known) != 1 else ' was'} already in the original." if known else "")
    items = [{"kind": k, "text": t} for k, texts in (("problem", problems), ("not_checked", unchecked), ("known", known), ("checked", checked or [])) for t in texts]
    return Level(name, status, summary, items[:500])


def _narrowing(m: Mapping) -> list[Finding]:
    """Links into a field that holds less than what comes in."""
    by_name = {t.name: (t, t.by_name()) for t in m.transformations}
    out = []
    for x in m.links:
        a = by_name.get(x.from_transformation, (None, {}))[1].get(x.from_port.lower())
        t, ports = by_name.get(x.to_transformation, (None, {}))
        b = ports.get(x.to_port.lower())
        if a is None or b is None or not a.precision or not b.precision:
            continue
        fa, fb = type_of(a.datatype), type_of(b.datatype)
        text = ""
        if fa == fb == STRING and a.precision > b.precision:
            text = f"text of up to {a.precision} characters goes into a field of {b.precision}"
        elif fa == fb == NUMBER and all(any(w in p.datatype.lower() for w in ("decimal", "number", "numeric")) for p in (a, b)):
            if a.precision - a.scale > b.precision - b.scale:
                text = f"numbers of up to {a.precision - a.scale} digits before the point go into a field with room for {b.precision - b.scale}"
            elif a.scale > b.scale:
                text = f"numbers with {a.scale} decimals go into a field with {b.scale}"
        if text:
            out.append(Finding("narrowing", "warning", f"{x.from_transformation}.{a.name} to {x.to_transformation}.{b.name}: {text}.", t.name, b.name, x.line))
    return out


def _split(found: list[Finding], before: list[Finding]) -> tuple[list[str], list[str]]:
    """Problems, and warnings the original already had."""
    old = Counter((f.code, f.message) for f in before)
    problems, known = [], []
    for f in found:
        k = (f.code, f.message)
        had = old[k] > 0
        old[k] -= had
        if f.severity == "error" or not had:
            problems.append(f.message)
        else:
            known.append(f.message)
    return problems, known


def _structure(new: list[Finding], old: list[Finding], m: Mapping) -> Level:
    def mine(fs: list[Finding]) -> list[Finding]:
        return [f for f in fs if f.code not in _V2 | _V3 | _NOT_CHECKED | {"definition_missing"} and f.severity != "info"]
    unchecked = [f.message for f in new if f.code == "definition_missing"]
    unchecked += [f"What happens inside {t.name} ({t.native_type}) is not in the export." for t in m.transformations if t.defined and t.kind in OPAQUE_KINDS]
    return _level("V1", *_split(mine(new), mine(old)), unchecked, f"{len(m.transformations)} transformations and {len(m.links)} links hold together.")


def _expressions(new: list[Finding], old: list[Finding], m: Mapping) -> Level:
    unchecked = [f.message for f in new if f.code in _NOT_CHECKED]
    unchecked += [f"The SQL in {t.name} ({r.group}) is not checked." for t in m.transformations for r in t.rules if r.kind in ("sql", "source_filter") and r.text.strip()]
    n = sum(bool(p.expression.strip()) and p.expression.strip().lower() != p.name.lower() for t in m.transformations for p in t.ports)
    rules = sum(r.kind not in ("sql", "source_filter") for t in m.transformations for r in t.rules)
    return _level("V2", *_split([f for f in new if f.code in _V2], [f for f in old if f.code in _V2]), unchecked,
                  f"{n} expressions and {rules} conditions were read: syntax, functions, arguments, datatypes, date formats and names.")


def _metadata(new: list[Finding], old: list[Finding], m: Mapping, original: Mapping) -> Level:
    def mine(fs: list[Finding], x: Mapping) -> list[Finding]:
        return [f for f in fs if f.code in _V3] + _narrowing(x)
    unchecked = [f"The export does not contain the definition of {t.name}." for t in m.transformations if t.kind in ("source", "target") and not t.defined]
    fields = sum(len(t.ports) for t in m.transformations if t.kind in ("source", "target"))
    return _level("V3", *_split(mine(new, m), mine(old, original)), unchecked,
                  f"{fields} source and target fields were compared with what is linked to them: datatype, length, decimals and NULL. They were not compared with the real tables.")


# --- regression ------------------------------------------------------------------------------------------

Key = tuple[str, str, str]  # transformation, field, name: as in the change list
_PORT = {"expression": "expression", "default": "default", "datatype": "datatype", "precision": "precision", "scale": "scale"}


def _port_shape(p) -> tuple:
    return p.is_input, p.is_output, p.is_variable, p.nullable, p.group, p.role, tuple(p.fed_by)


def _rules(t: Transformation) -> dict[tuple[str, str], str]:
    return {("group_condition" if r.kind == "router_group" else "property", r.group): r.text for r in t.rules}


def compare(original: Mapping, proposed: Mapping) -> dict[Key, str]:
    """Every difference between two versions, named the way a change list names it."""
    out: dict[Key, str] = {}
    a, b = {t.name: t for t in original.transformations}, {t.name: t for t in proposed.transformations}
    for name in a.keys() | b.keys():
        x, y = a.get(name), b.get(name)
        if x is None or y is None or x.defined != y.defined or (x.kind, x.definition) != (y.kind, y.definition):
            out[name, "transformation", name] = f"{name} {'was added' if x is None else 'is gone' if y is None else 'has another definition'}"
            continue
        px, py = x.by_name(), y.by_name()
        for low in px.keys() | py.keys():
            p, q = px.get(low), py.get(low)
            if p is None or q is None:
                out[name, "port", low] = f"{name}.{(p or q).name} {'was added' if p is None else 'is gone'}"
                continue
            for f, attr in _PORT.items():
                if getattr(p, attr) != getattr(q, attr):
                    out[name, f, low] = f"The {f} of {name}.{q.name} is different"
            if _port_shape(p) != _port_shape(q):
                out[name, "shape", low] = f"{name}.{q.name} is used in another way"
        if [p.name for p in x.ports if p.name.lower() in py] != [q.name for q in y.ports if q.name.lower() in px]:
            out[name, "order", ""] = f"The ports of {name} are in another order"
        rx, ry = _rules(x) | {("property", k): v for k, v in x.properties.items()}, _rules(y) | {("property", k): v for k, v in y.properties.items()}
        for f, n in rx.keys() | ry.keys():
            if rx.get((f, n)) != ry.get((f, n)):
                out[name, f, n.lower()] = f"{n} of {name} is different"
        if x.groups != y.groups:
            out[name, "groups", ""] = f"{name} has other groups"

    def links(m: Mapping) -> Counter:
        return Counter((z.from_transformation, z.from_port.lower(), z.to_transformation, z.to_port.lower()) for z in m.links)
    la, lb = links(original), links(proposed)
    for f, fp, t, tp in (la - lb) + (lb - la):
        out[t, "link", tp] = f"The link into {t}.{tp} is different"
    pa, pb = ({(p.name, p.datatype, p.declared, p.has_default) for p in m.parameters if p.declared} for m in (original, proposed))
    if pa != pb:
        out["", "parameters", ""] = "The declared parameters are different"
    return out


def _regression(original: Mapping, proposed: Mapping, listed: set[Key], cases: list[dict[str, Any]]) -> Level:
    found = compare(original, proposed)
    known = {(t, f, n.lower()) for t, f, n in listed}
    restored = {t for t, f, _ in listed if f == "transformation"}
    problems = [f"{text}, and the change list does not say so." for (t, f, n), text in sorted(found.items())
                if (t, f, n.lower()) not in known and not (f == "transformation" and t in restored)]
    changed = {(t, f) for t, f, _ in found}
    kinds = {"filter": "filter", "join": "join", "lookup": "lookup"}
    checked = []
    for kind, word in kinds.items():
        names = [t.name for t in original.transformations if any(r.kind == kind for r in t.rules)]
        same = [n for n in names if (n, "property") not in changed]
        if names:
            checked.append(f"{word.capitalize()} conditions: {len(same)} of {len(names)} unchanged.")
    routers = [t.name for t in original.transformations if t.kind == "router"]
    if routers:
        checked.append(f"Router groups: {sum((n, 'group_condition') not in changed and (n, 'groups') not in changed for n in routers)} of {len(routers)} Routers unchanged.")
    outputs = [(t.name, p.name.lower()) for t in original.transformations for p in t.ports if p.is_output]
    touched = {(t, n) for t, f, n in found if f in (*_PORT, "port", "shape")}
    checked.append(f"Output ports: {sum(x not in touched for x in outputs)} of {len(outputs)} unchanged.")
    links = len(original.links)
    checked.append(f"Links: {links - sum(f == 'link' for _, f, _ in found)} of {links} unchanged, {sum(t.kind == 'target' for t in original.transformations)} targets checked."
                   if links >= sum(f == "link" for _, f, _ in found) else "Links: every link into a changed port is in the change list.")
    unchecked = []
    for c in cases:
        r = run_case(original, proposed, c)
        {"passed": checked, "failed": problems, "not_checked": unchecked}[r["status"]].append(r["text"])
    n = len(listed)
    good = f"The two versions differ only in the {n} listed change{'s' * (n != 1)}." + (f" {len(cases)} regression case{'s' * (len(cases) != 1)} checked." if cases else " No regression cases are set up for this mapping.")
    return _level("R", problems, [], unchecked, good, checked)


def _shown(r: dict[str, str | None]) -> str:
    return {"value": f"'{r['value']}'", "null": "NULL", "error": "a row error"}.get(r["kind"], "not known")


def run_case(original: Mapping, proposed: Mapping, c: dict[str, Any]) -> dict[str, str]:
    """One regression case on both versions. `expected` is a value, NULL (null) or a row error (error)."""
    name = f"Case \"{c['name']}\" for {c['transformation']}.{c['port']}"
    t = proposed.transformation(c["transformation"])
    if t is None:
        return {"status": "failed", "text": f"{name}: the proposed mapping has no {c['transformation']}."}
    now = evaluate(t, c["port"], c["inputs"])
    if now["kind"] == "not_checked":
        return {"status": "not_checked", "text": f"{name}: {now['why']}"}
    before = original.transformation(c["transformation"])
    was = evaluate(before, c["port"], c["inputs"]) if before else {"kind": "not_checked"}
    ok = now["kind"] == c["expected_kind"] and (now["kind"] != "value" or _equal(now["value"], c["expected"]))
    want = {"value": f"'{c['expected']}'", "null": "NULL", "error": "a row error"}[c["expected_kind"]]
    return {"status": "passed" if ok else "failed",
            "text": f"{name}: gives {_shown(now)}{'' if ok else f', expected {want}'}. The original gives {_shown(was)}. Worked out by CrossSight, not by PowerCenter."}


def _equal(a: str | None, b: str | None) -> bool:
    if a == b:
        return True
    try:
        from decimal import Decimal
        return Decimal(a or "") == Decimal((b or "").strip())
    except ArithmeticError:
        return (a or "") == f"{(b or '').strip()} 00:00:00"  # a date without a time


def validate(original: Mapping, proposed: Mapping, listed: set[Key], cases: list[dict[str, Any]]) -> list[Level]:
    new, old = all_findings(proposed), all_findings(original)
    return [_structure(new, old, proposed), _expressions(new, old, proposed), _metadata(new, old, proposed, original),
            _regression(original, proposed, listed, cases)]


def overall(levels: dict[str, str]) -> tuple[str, str]:
    """(state, what may be said about the repair), from stored results only."""
    got = {k: levels.get(k, "not_run") for k in LEVELS}
    if failed := [LEVELS[k] for k, s in got.items() if s == "failed"]:
        return "failed", f"Failed: {', '.join(failed)}."
    if missing := [LEVELS[k] for k in STATIC if got[k] == "not_run"]:
        return "not_run", f"Not validated yet: {', '.join(missing)}."
    gaps = [LEVELS[k] for k, s in got.items() if s == "incomplete"]
    note = f" Not everything could be checked in: {', '.join(gaps)}." if gaps else ""
    if got["V4"] == "not_run":
        return "static", "Checked by CrossSight only. PowerCenter has not seen this file, and it has not been run." + note
    if got["V5"] == "not_run":
        return "imported", "PowerCenter accepted the file. It has not been run." + note
    return ("incomplete", "Every level has a result." + note) if gaps else ("validated", "Every level passed, including a test run outside production.")
