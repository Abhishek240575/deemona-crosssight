"""Applies a proposed repair to a copy of the export and checks the result. Nothing here trusts the
proposal: a change that fails any check is refused, whoever wrote it."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

from ...security.redact import MASK, redact
from ..adapters.powercenter import PowerCenterAdapter
from ..adapters.powercenter_rebuild import rebuild
from ..adapters.powercenter_edit import FIELDS, PORT_FIELDS, PROPERTIES, Change, ChangeRefused, apply
from ..expression import ExpressionError, date_fits, parse, type_of
from ..expression_checks import check_logic, computed
from ..graph import check
from ..lossless import Document, LosslessError
from ..model import Finding, Mapping
from ..references import called, parameters
from .decide import INPUT_VALUE, Decision, why_not_editable
from .rebuild import CODES, Plan, differences

MAX_CHANGES = 20
MAX_TEXT = 8000
NOT_RUN = ({"check": "PowerCenter accepts the file", "status": "not_run", "detail": "Import it into a non-production folder and validate it in Designer."},
           {"check": "The mapping runs and gives the right rows", "status": "not_run", "detail": "No test run was made."})
_CHOICES = {"join type": ("Normal Join", "Master Outer Join", "Detail Outer Join", "Full Outer Join"),
            "lookup policy on multiple match": ("Use First Value", "Use Last Value", "Use Any Value", "Report Error")}


@dataclass
class Result:
    problems: list[str] = field(default_factory=list)
    checks: list[dict[str, str]] = field(default_factory=list)  # {"check", "status", "detail"}; passed | failed | not_run
    data: bytes | None = None


def all_findings(m: Mapping) -> list[Finding]:
    order = {"error": 0, "warning": 1, "info": 2}
    return sorted([*check(m), *check_logic(m)], key=lambda f: (order[f.severity], f.line))


def _refusal(m: Mapping, scope: list[str], c: Change) -> str | None:
    """Why this change may not be made, before looking at the file."""
    if c.field not in FIELDS:
        return f"{c.field} can't be changed."
    if c.transformation not in scope:
        return f"{c.transformation} is outside the part of the mapping this repair may change ({', '.join(scope)})."
    if why := why_not_editable(m, c.transformation):
        return why
    if max(len(c.before), len(c.after)) > MAX_TEXT:
        return f"{c.where} is too long."
    if MASK in c.before + c.after or any(redact(x) != x for x in (c.before, c.after)):
        return f"{c.where} holds something that looks like a password or key. Change it in Designer."
    if c.field == "property" and c.name.lower() not in {p.lower() for p in PROPERTIES}:
        return f"CrossSight does not change {c.name}."
    t = m.transformation(c.transformation)
    if c.field in PORT_FIELDS:
        p = t.port(c.name)
        if p is None:
            return f"{c.transformation} has no port {c.name}. This repair can't add one."
        if c.field != "default" and not computed(p):
            return f"{c.transformation}.{c.name} has no expression of its own, so its {c.field} can't be changed here."
        if c.field == "datatype" and type_of(c.after) is None:
            return f"{c.after!r} is not a datatype CrossSight knows."
        if c.field in ("precision", "scale") and not re.fullmatch(r"\d{1,5}", c.after.strip()):
            return f"The {c.field} of {c.where} has to be a whole number."
    logic = c.field in ("expression", "group_condition", "default") or (c.field == "property" and c.name.lower() not in _CHOICES)
    if c.field == "property" and (choices := _CHOICES.get(c.name.lower())) and c.after.strip() not in choices:
        return f"{c.name} has to be one of: {', '.join(choices)}."
    if not logic:
        return None
    if not c.after.strip():
        return f"{c.where} would be left empty."
    try:
        parse(c.after)
    except ExpressionError as exc:
        return f"The new text of {c.where} can't be read as an expression: {exc}"
    known = {p.name.lower() for p in m.parameters}
    if new := [p for p in parameters(c.after) if p.lower() not in known]:
        return f"{c.where} would use {', '.join(new)}, which the mapping does not have. Parameters are never made up."
    have = {x.lower() for u in m.transformations for text in [p.expression for p in u.ports] + [r.text for r in u.rules] for x in called(text)}
    if new := [x for x in called(c.after) if x.lower() not in have]:
        return f"{c.where} would call {', '.join(new)}, which nothing in the mapping calls today."
    return None


def _key(f: Finding) -> tuple[str, str, str, str]:
    return f.code, f.transformation, f.port, f.message


def _date_checks(changes: list[Change], facts: dict[str, str]) -> list[dict[str, str]]:
    """Compare the values a person gave with the date formats in the new expressions."""
    out = []
    values = {k.lower(): v.strip() for k, v in facts.items()}
    for c in changes:
        if c.field not in ("expression", "group_condition", "property"):
            continue
        try:
            calls = [n for n in parse(c.after).walk() if n.kind == "call" and n.text.upper() == "TO_DATE"]
        except ExpressionError:
            continue
        for n in calls:
            if len(n.args) != 2 or n.args[1].kind != "string":
                continue
            fmt, arg = n.args[1].text[1:-1], n.args[0].text.strip("'").strip().lower()
            value = values.get(arg, values.get(INPUT_VALUE) if n.args[0].kind == "name" else None)
            if value is not None:
                ok = date_fits(value, fmt)
                out.append({"check": "The value you gave fits the date format", "status": "passed" if ok else "failed",
                            "detail": f"{value!r} {'fits' if ok else 'does not fit'} '{fmt}' in {c.where}."})
    return out


def verify_rebuild(adapter: PowerCenterAdapter, identity: tuple[str, str, str], before: list[Finding], plan: Plan,
                   others: dict[int, PowerCenterAdapter]) -> Result:
    """Write the planned pieces into a copy, read it back, and compare it with the plan. `others`: the exports pieces are copied from."""
    r = Result()
    n = len(plan.parts)
    name = "The missing pieces are put right and nothing else changed"
    try:
        data = rebuild(adapter, identity, plan, others)
        new = PowerCenterAdapter(Document(data)).mapping(*identity)
        if off := differences(plan.mapping, new):
            raise LosslessError(f"The new file does not match the plan in {', '.join(off[:5])}.")
    except (ChangeRefused, LosslessError) as exc:
        r.checks.append({"check": name, "status": "failed", "detail": str(exc)})
        r.problems.append(str(exc))
        return r
    r.checks.append({"check": name, "status": "passed", "detail": f"{n} piece{'s' * (n != 1)}. Both files were read again and differ only in "
                     f"{'them' if n != 1 else 'it'}, and the mapping read from the new file is the planned one."})
    had, has = Counter(map(_key, before)), Counter(map(_key, after := all_findings(new)))
    fresh = [f for f in after if f.severity != "info" and has[_key(f)] > had[_key(f)]]
    bad = [f"Putting the pieces right would cause a new fault: {f.message}" for f in fresh]
    r.checks.append({"check": "The rebuilt mapping has no new fault", "status": "failed" if bad else "passed",
                     "detail": " ".join(bad) or "The structure, expressions, conditions and datatypes were checked again."})
    r.problems += bad
    structural = {_key(f) for f in before if f.code in CODES}
    left = len(structural & has.keys())
    gone = len(structural) - left
    r.checks.append({"check": "The faults in the structure are gone", "status": "passed" if gone else "failed",
                     "detail": f"{gone} of {len(structural)} found before are gone." + (f" {left} elsewhere in the mapping are not part of this repair." if left else "")})
    if not gone:
        r.problems.append("None of the faults in the structure is gone.")
    if not r.problems:
        r.data = data
    return r


def _unneeded(adapter: PowerCenterAdapter, identity: tuple[str, str, str], before: list[Finding], decision: Decision, changes: list[Change]) -> list[str]:
    """Places whose change corrects nothing: without it, every fault is gone just the same and no new one appears."""
    faulty = {(f["transformation"], f["port"].lower()) for f in decision.faults if f["port"]}
    places = dict.fromkeys((c.transformation, c.field if c.field not in PORT_FIELDS else "", c.name) for c in changes)
    found = {(f["code"], f["transformation"], f["port"], f["message"]) for f in decision.faults}
    had = Counter(map(_key, before))
    out = []
    for place in places:
        if not place[1] and (place[0], place[2].lower()) in faulty:
            continue
        rest = [replace(c) for c in changes if (c.transformation, c.field if c.field not in PORT_FIELDS else "", c.name) != place]
        if not rest:
            continue
        try:
            has = Counter(map(_key, after := all_findings(PowerCenterAdapter(Document(apply(adapter, identity, rest))).mapping(*identity))))
        except (ChangeRefused, LosslessError):
            continue  # the others can't stand without it
        if not any(k in has for k in found) and not any(f.severity != "info" and has[_key(f)] > had[_key(f)] for f in after):
            out.append(f"{place[0]}.{place[2]}")
    return out


def verify(adapter: PowerCenterAdapter, identity: tuple[str, str, str], m: Mapping, before: list[Finding], decision: Decision, changes: list[Change],
           facts: dict[str, str] | None = None, described: bool = False) -> Result:
    """`described`: a person or a log said what is wrong, so a change can be right without a fault that the checks can see."""
    r = Result()

    def note(name: str, problems: list[str], good: str) -> bool:
        r.checks.append({"check": name, "status": "failed" if problems else "passed", "detail": " ".join(problems) or good})
        r.problems += problems
        return not problems

    if not changes or len(changes) > MAX_CHANGES:
        note("The changes are allowed", ["The proposal has no changes." if not changes else f"The proposal has more than {MAX_CHANGES} changes."], "")
        return r
    if not note("The changes are allowed", [p for c in changes if (p := _refusal(m, decision.scope, c))],
                f"{len(changes)} change{'s' * (len(changes) != 1)}, all inside {', '.join(decision.scope)}."):
        return r
    try:
        data = apply(adapter, identity, changes)
        new = PowerCenterAdapter(Document(data)).mapping(*identity)
    except (ChangeRefused, LosslessError) as exc:
        note("Nothing else in the file changed", [str(exc)], "")
        return r
    note("Nothing else in the file changed", [], "Both files were read again and compared. They differ only in the listed values.")
    after = all_findings(new)
    had, has = Counter(map(_key, before)), Counter(map(_key, after))
    fresh = [f for f in after if f.severity != "info" and has[_key(f)] > had[_key(f)]]
    note("No new fault", list(dict.fromkeys(f"The change would cause a new fault: {f.message}" for f in fresh)),
         "The structure, expressions, conditions and datatypes were checked again.")
    if decision.faults:
        left = [f for f in decision.faults if has[(f["code"], f["transformation"], f["port"], f["message"])]]
        gone = note("The faults found before are gone", [f"Still there: {f['message']}" for f in left], f"{len(decision.faults)} found before, none left.")
        extra = _unneeded(adapter, identity, before, decision, changes) if gone and len(changes) > 1 else []
        name = "Every change is needed"
        if extra and described:
            r.checks.append({"check": name, "status": "not_run", "detail": f"No fault that the checks can see needs the change of {', '.join(extra)}. Read it closely."})
        elif gone:
            note(name, [f"The change of {x} corrects no fault. Leave it out." for x in extra], "Without any one of them, a fault would stay.")
    else:
        r.checks.append({"check": "The faults found before are gone", "status": "not_run",
                         "detail": "The checks found no fault in the original, so they can't show that this change corrects the failure."})
    for d in _date_checks(changes, facts or {}):
        r.checks.append(d)
        if d["status"] == "failed":
            r.problems.append(d["detail"])
    r.checks += [dict(c) for c in NOT_RUN]
    if not r.problems:
        r.data = data
    return r
