"""Checks of the logic inside a mapping: expressions, conditions, datatypes along links, and NULLs
reaching fields that refuse them. Deterministic; names of missing ports are reported by graph.check."""

from __future__ import annotations

import re
from collections import deque

from .expression import Node, NUMBER, STRING, check, type_of
from .graph import origins
from .model import OPAQUE_KINDS, Finding, Mapping, Port, Transformation
from .references import names, strip

CONDITIONS = {"filter": "filter condition", "join": "join condition", "lookup": "lookup condition", "router_group": "group condition",
              "update_strategy": "update strategy", "transaction_control": "transaction control expression"}
_HANDLES_NULL = re.compile(r"\bNULL\b|\bISNULL\b", re.IGNORECASE)


def computed(p: Port) -> bool:
    """The port's value is worked out by an expression that can be edited, not passed through."""
    return (p.is_output or p.is_variable) and not p.is_input and bool(p.expression.strip())


def _pairs(tree: Node) -> list[tuple[str, str]] | None:
    """The port pairs of `A = B AND C >= D`, or None when the condition has another form."""
    parts = tree.args if tree.kind == "operators" and set(tree.operators) == {"AND"} else [tree]
    out = []
    for p in parts:
        if p.kind != "operators" or len(p.args) != 2 or p.operators[0] not in ("=", "<>", "!=", "^=", "<", "<=", ">", ">=") or {a.kind for a in p.args} != {"name"}:
            return None
        out.append((p.args[0].text, p.args[1].text))
    return out


def _sides(t: Transformation, kind: str, tree: Node, ports: dict[str, Port]) -> list[str]:
    """Pairs of a lookup or join condition whose two ports are on the same side."""
    marker = "LOOKUP" if kind == "lookup" else "MASTER"
    if not any(marker in p.role.upper() for p in t.ports) or (pairs := _pairs(tree)) is None:
        return []
    out = []
    for a, b in pairs:
        pa, pb = ports.get(a.lower()), ports.get(b.lower())
        if pa and pb and (marker in pa.role.upper()) == (marker in pb.role.upper()):
            both = marker in pa.role.upper()
            sides = ("lookup table", "incoming data") if kind == "lookup" else ("master", "detail")
            out.append(f"{a} and {b} both belong to the {sides[0 if both else 1]} side. Each comparison needs one port from the {sides[0]} "
                       f"and one from the {sides[1]}.")
    return out


def _null_sources(m: Mapping) -> list[Finding]:
    """Target fields that refuse NULL but can be given one, with the last expression on the way."""
    by_name = {t.name: t for t in m.transformations}
    ports = {t.name: t.by_name() for t in m.transformations}
    into: dict[tuple[str, str], tuple[str, str]] = {(x.to_transformation, x.to_port.lower()): (x.from_transformation, x.from_port) for x in m.links}
    out = []
    for target in (t for t in m.transformations if t.kind == "target"):
        for f in (p for p in target.ports if not p.nullable):
            queue, seen = deque([(target.name, f.name, None)]), set()
            while queue:
                tn, pn, place = queue.popleft()
                if (tn, pn.lower()) in seen or (link := into.get((tn, pn.lower()))) is None:
                    continue
                seen.add((tn, pn.lower()))
                t, p = by_name.get(link[0]), ports.get(link[0], {}).get(link[1].lower())
                if t is None or p is None:
                    continue
                null_from = None
                todo = [p]
                done = set()
                while todo:  # inside one transformation
                    q = todo.pop()
                    if q.name.lower() in done:
                        continue
                    done.add(q.name.lower())
                    if computed(q):
                        if _HANDLES_NULL.search(strip(q.expression)):
                            continue
                        place = place or (t, q)
                        todo += [x for n in names(q.expression) if (x := ports[t.name].get(n.lower()))]
                    elif t.kind == "source":
                        null_from = f"{t.name}.{q.name}" if q.nullable else None
                    elif t.kind == "lookup" and "LOOKUP" in q.role.upper():
                        null_from = f"{t.name}.{q.name}, which is NULL when the lookup finds no row,"
                    elif q.is_input and not q.default:
                        guards = [r for r in t.rules if r.kind == "filter" and _HANDLES_NULL.search(r.text) and q.name.lower() in {n.lower() for n in names(r.text)}]
                        if not guards:
                            queue.append((t.name, q.name, place))
                    elif not q.is_input:
                        found, certain = origins(t, q, ports[t.name])
                        todo += [x for n in found if certain and (x := ports[t.name].get(n.lower()))]
                if null_from:
                    at, ap = place or (target, f)
                    text = f"{target.name}.{f.name} does not accept NULL, but the value comes from {null_from.rstrip(',')}" \
                           f"{',' if null_from.endswith(',') else ' which can be NULL,'} and nothing on the way handles it."
                    out.append(Finding("null_into_required_field", "info", text, at.name, ap.name, ap.line))
                    break
    return out


def check_logic(m: Mapping) -> list[Finding]:
    out: list[Finding] = []
    params = {p.name.lower(): type_of(p.datatype) for p in m.parameters if p.datatype}
    ports = {t.name: t.by_name() for t in m.transformations}
    for t in m.transformations:
        if not t.defined or t.kind in OPAQUE_KINDS or t.kind in ("source", "target"):
            continue
        types = {**params, **{k: type_of(p.datatype) for k, p in ports[t.name].items()}}
        aggregator = t.kind in ("aggregator", "rank")
        for p in t.ports:
            if not p.expression.strip() or p.expression.strip().lower() == p.name.lower():
                continue
            _, result, problems = check(p.expression, types, aggregator=aggregator)
            want = types[p.name.lower()]
            out += [Finding(x.code, x.severity, f"{t.name}.{p.name}: {x.message}", t.name, p.name, p.line) for x in problems]
            if result and want and result != want and want != STRING:
                out.append(Finding("datatype_mismatch", "warning", f"{t.name}.{p.name} is a {want}, but its expression gives a {result}.", t.name, p.name, p.line))
        seen: dict[str, str] = {}
        for r in t.rules:
            if r.kind not in CONDITIONS or not r.text.strip():
                continue
            what = f"{CONDITIONS[r.kind]}{' of ' + r.group if r.kind == 'router_group' else ''} in {t.name}"
            tree, result, problems = check(r.text, types, aggregator=aggregator)
            out += [Finding(x.code, x.severity, f"The {what}: {x.message}", t.name, "", r.line) for x in problems]
            if tree is not None and r.kind in ("lookup", "join"):
                out += [Finding(f"{r.kind}_condition", "error", f"The {what}: {x}", t.name, "", r.line) for x in _sides(t, r.kind, tree, ports[t.name])]
            if result not in (None, NUMBER):
                out.append(Finding("datatype_mismatch", "warning", f"The {what} gives a {result}, not true or false.", t.name, "", r.line))
            if r.kind == "router_group":
                key = re.sub(r"\s+", "", r.text).lower()
                if key in seen:
                    out.append(Finding("router_same_condition", "warning", f"The groups {seen[key]} and {r.group} of {t.name} have the same condition, "
                                       "so the same rows go to both.", t.name, "", r.line))
                seen.setdefault(key, r.group)
    by_name = {t.name: t for t in m.transformations}
    for x in m.links:
        a, b = ports.get(x.from_transformation, {}).get(x.from_port.lower()), ports.get(x.to_transformation, {}).get(x.to_port.lower())
        if a is None or b is None:
            continue
        ta, tb = type_of(a.datatype), type_of(b.datatype)
        if ta and tb and ta != tb and tb != STRING:
            source = by_name[x.from_transformation]
            at, ap = (source, a) if computed(a) else (by_name[x.to_transformation], b)
            out.append(Finding("link_datatype", "warning", f"{x.from_transformation}.{a.name} is a {ta} ({a.datatype}) and is linked to {x.to_transformation}.{b.name}, "
                               f"a {tb} ({b.datatype}). Values that don't convert are rejected.", at.name, ap.name, x.line))
    return out + _null_sources(m)
