"""Decides, without Claude, whether a mapping change is the right answer, where, and what must be known
first. An incident caused by infrastructure, a connection or a parameter never leads to a mapping change."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from ..expression_checks import computed
from ..graph import Graph
from ..model import OPAQUE_KINDS, Finding, Mapping
from . import rebuild

MAPPING_REPAIRS = ("expression_repair", "transformation_repair", "mapping_reconstruction")
# Faults a changed expression, condition or property can correct. The others need a port, a link or a
# transformation to be added, moved or removed.
REPAIRABLE = frozenset({"expression_syntax", "function_arguments", "datatype_mismatch", "date_format", "lookup_condition", "join_condition",
                        "router_same_condition", "unknown_name", "parameter_not_declared", "link_datatype", "null_into_required_field"})
STRUCTURAL = frozenset({"broken_link", "link_direction", "duplicate_transformation", "duplicate_port", "several_links_into_port", "loop",
                        "definition_missing", "aggregate_misplaced", "property_missing", "required_target_field_not_fed", "used_input_not_fed"})
MAX_SCOPE = 10
MAX_FAULTS = 20
INPUT_VALUE = "input value"


@dataclass
class IncidentContext:
    """What the investigation of an incident says about the mapping."""

    repair_type: str = ""
    rationale: str = ""
    source: str = ""  # rule | analysis
    transformation: str = ""
    expression: str = ""
    needs_value: bool = False  # the right correction depends on a value the log does not show
    parameters: list[str] = field(default_factory=list)  # parameters whose value is not in the log
    checklist: list[str] = field(default_factory=list)
    evidence: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Decision:
    repair_type: str
    status: str  # ready | needs_information | refused
    reason: str
    scope: list[str] = field(default_factory=list)
    faults: list[dict[str, Any]] = field(default_factory=list)  # with an id, F1...
    left_out: list[dict[str, Any]] = field(default_factory=list)  # found, but not something this can repair
    needs: list[dict[str, str]] = field(default_factory=list)  # {"name", "question"}
    checklist: list[str] = field(default_factory=list)
    parts: list[dict[str, Any]] = field(default_factory=list)  # ports, links and transformations to put back first
    use_claude: bool = True  # False: the parts alone correct what was found

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def why_not_editable(m: Mapping, name: str) -> str | None:
    t = m.transformation(name)
    if t is None:
        return f"The mapping has no transformation {name}."
    if t.kind in ("source", "target"):
        return f"{name} describes a table or file. It has to match the real one, so CrossSight does not change it."
    if any(d.kind == "reusable" and d.via == name for d in m.dependencies):
        return f"{name} is a reusable transformation. Changing it would change every mapping that uses it, so correct it in Designer."
    if not t.defined or t.kind in OPAQUE_KINDS:
        return f"What {name} does inside is not in the export, so CrossSight can't change it."
    return None


def _repairable(m: Mapping, f: Finding) -> bool:
    if f.code not in REPAIRABLE:
        return False
    t = m.transformation(f.transformation)
    p = t.port(f.port) if t and f.port else None
    if f.code in ("link_datatype", "null_into_required_field"):
        return p is not None and computed(p) and why_not_editable(m, t.name) is None
    if f.code == "unknown_name":
        # A misspelt port can be corrected. A port that is not there has to be added, which is not a small change.
        found = re.search(r" uses (\S+), which is not a port", f.message)
        return bool(t and found and close(found[1], [q.name for q in t.ports if q.name != f.port]))
    if f.code == "parameter_not_declared":
        return close(f.message.split(" ", 1)[0], [q.name for q in m.parameters if q.declared]) is not None
    return t is not None and why_not_editable(m, t.name) is None


def close(name: str, among: list[str]) -> str | None:
    low = {a.lower(): a for a in among}
    found = difflib.get_close_matches(name.lower(), low, 1, 0.75)
    return low[found[0]] if found else None


def locate(m: Mapping, inc: IncidentContext) -> str:
    """The transformation the incident is about: named in the log, or the only one with that expression."""
    if inc.transformation and (t := next((t for t in m.transformations if t.name.lower() == inc.transformation.lower()), None)):
        return t.name
    if inc.expression:
        want = _squash(inc.expression)
        texts = [(t.name, p.expression) for t in m.transformations for p in t.ports] + [(t.name, r.text) for t in m.transformations for r in t.rules]
        found = {n for n, e in texts if e and len(want) > 5 and want in _squash(e)}
        if len(found) == 1:
            return found.pop()
    return ""


def decide(m: Mapping, findings: list[Finding], *, incident: IncidentContext | None = None, transformation: str = "", problem: str = "",
           facts: dict[str, str] | None = None) -> Decision:
    known = {k.lower() for k, v in (facts or {}).items() if v.strip()}
    if incident and incident.repair_type and incident.repair_type not in MAPPING_REPAIRS:
        return Decision(incident.repair_type, "refused", f"This incident does not call for a change to the mapping. {incident.rationale}".strip(),
                        checklist=incident.checklist)
    if transformation and (why := why_not_editable(m, transformation)):
        return Decision("no_mapping_change", "refused", why)
    start = transformation or (locate(m, incident) if incident else "")
    if incident and not start:
        return Decision(incident.repair_type or "no_mapping_change", "needs_information",
                        "The log does not say which transformation of this mapping failed.",
                        needs=[{"name": "transformation", "question": "Which transformation failed? Choose it, or add the complete log."}])
    if not transformation and start and (why := why_not_editable(m, start)):
        return Decision("no_mapping_change", "refused", why)

    found = [f for f in findings if f.code in REPAIRABLE | STRUCTURAL]
    usable = [f for f in found if f.severity != "info"]
    if start:  # the chosen transformation, and faults on the way to or from it
        g = Graph(m)
        near = {start}
        for p in (m.transformation(start).ports if m.transformation(start) else []):
            near |= {x["transformation"] for d in ("upstream", "downstream") for x in g.trace(start, p.name, d)}
        usable = [f for f in usable if f.transformation in near]
        # What a NULL should become is a business decision, so it is only taken up when nothing else was asked.
        if not usable and not incident and not problem.strip():
            usable = [f for f in found if f.transformation == start]
    can = [f for f in usable if _repairable(m, f)]
    cannot = [f for f in usable if f not in can]
    scope = list(dict.fromkeys([*([start] if start else []), *(f.transformation for f in can)]))
    faults = [{"id": f"F{i + 1}", **f.to_dict()} for i, f in enumerate(can)]
    left_out = [f.to_dict() for f in cannot]
    blocking = [f for f in cannot if f.severity == "error" and (not start or f.transformation in ("", start))]
    if blocking:
        return Decision("mapping_reconstruction", "refused",
                        "The mapping has faults in its structure, such as a missing port or a broken link. CrossSight can't put back what is "
                        "missing. Nothing was changed.", faults=faults, left_out=left_out)
    if not can and not problem.strip() and not (incident and start):
        if cannot:
            return Decision("mapping_reconstruction", "refused", "What was found can't be corrected by changing an expression or a condition.", left_out=left_out)
        return Decision("no_mapping_change", "refused", "No fault was found that a change to this mapping would correct.")
    if len(can) > MAX_FAULTS:
        return Decision("expression_repair", "refused", f"{len(can)} faults were found. One repair takes at most {MAX_FAULTS}, so that a person can review it.",
                        faults=faults[:MAX_FAULTS], left_out=left_out)
    if len(scope) > MAX_SCOPE:
        return Decision("expression_repair", "refused", f"Faults were found in {len(scope)} transformations. Choose one transformation to start with.",
                        faults=faults, left_out=left_out)
    if not scope:
        return Decision("no_mapping_change", "needs_information", "Choose the transformation the problem is in.",
                        needs=[{"name": "transformation", "question": "Which transformation is the problem in?"}])
    logic = any(not f.port for f in can)
    kind = "transformation_repair" if logic else "expression_repair"
    if incident and incident.needs_value:
        ask = [p for p in incident.parameters if p.lower() not in known]
        needs = [{"name": p, "question": f"What value did {p} have in the failing run? It is at the start of the session log and in the parameter file."} for p in ask]
        if not incident.parameters and INPUT_VALUE not in known:
            needs = [{"name": INPUT_VALUE, "question": "Which input value failed? Give the exact text, for example from the failing row in the session log."}]
        if needs:
            return Decision(kind, "needs_information", "The right correction depends on a value the log does not show. CrossSight does not guess it.",
                            scope, faults, left_out, needs)
    reason = f"{len(can)} fault{'s' * (len(can) != 1)} can be corrected by changing an expression or a condition." if can else \
        "The checks found no fault in the mapping itself, so a correction rests on the failure in the log." if incident else \
        "The checks found no fault in the mapping itself, so a correction rests on your description."
    return Decision(kind, "ready", reason, scope, faults, left_out)


def assess(m: Mapping, findings: list[Finding], check: Callable[[Mapping], list[Finding]], *, others: list[rebuild.Other] | None = None,
           incident: IncidentContext | None = None, transformation: str = "", problem: str = "",
           facts: dict[str, str] | None = None) -> tuple[Decision, rebuild.Plan | None]:
    """The decision for the whole mapping: first which pieces are put back, then what is left to correct."""
    asked = dict(incident=incident, transformation=transformation, problem=problem, facts=facts)
    first = decide(m, findings, **asked)
    structural = [Finding(**f) for f in first.left_out if f["code"] in rebuild.CODES]
    if not structural:
        return first, None
    plan = rebuild.plan(m, structural, check, others or [], facts or {})
    parts = [p.to_dict() for p in plan.parts]
    kind = "mapping_reconstruction"
    if plan.unsolved:
        return Decision(kind, "refused", "CrossSight can't put this mapping back together. " + " ".join(dict.fromkeys(plan.unsolved)) + " Nothing was changed.",
                        left_out=first.left_out), None
    if plan.needs and (plan.parts or first.status != "ready"):
        return Decision(kind, "needs_information", "Something is missing from the mapping, and neither the mapping nor another stored version shows what it was. "
                        "CrossSight does not guess it.", first.scope, left_out=first.left_out, needs=plan.needs, parts=parts), None
    if not plan.parts:
        return first, None
    now = check(plan.mapping)
    rest = decide(plan.mapping, now, **asked)
    number = f"{len(parts)} missing or wrong piece{'s' * (len(parts) != 1)} of the mapping can be put right."
    if rest.status == "needs_information" or (rest.status == "refused" and rest.repair_type == kind and any(f["severity"] == "error" for f in rest.left_out)):
        rest.repair_type, rest.parts = kind, parts
        return rest, None
    # Claude is only asked about expressions that are still wrong, or about what the log or the engineer adds.
    claude = rest.status == "ready" and bool(rest.faults or problem.strip() or (incident and incident.expression))
    if claude:
        return replace(rest, repair_type=kind, reason=f"{number} {rest.reason}", parts=parts), plan
    if len(rest.faults) > MAX_FAULTS:
        return replace(rest, repair_type=kind, parts=parts), None
    return Decision(kind, "ready", number, list(dict.fromkeys(p.transformation for p in plan.parts)), left_out=rest.left_out, parts=parts, use_claude=False), plan
