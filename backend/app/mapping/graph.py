"""The mapping as a directed graph of ports: tracing, and structural checks. No Claude call.

Links join ports of different transformations. Inside a transformation an output depends on the ports
its expression names, on the origin the export states, or (when the inside is not visible) possibly
on every input. Such steps are marked `certain: False`."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterable

from .model import OPAQUE_KINDS, Finding, Mapping, Port, Transformation
from .references import called, names, parameters

Node = tuple[str, str]  # transformation, port (lower case: Informatica port names ignore case)


def _node(t: str, p: str) -> Node:
    return (t, p.lower())


def origins(t: Transformation, p: Port, ports: dict[str, Port]) -> tuple[list[str], bool]:
    """Ports of `t` that `p` is made from, and whether that is certain."""
    if p.is_input and not p.is_variable and (not p.expression or p.expression.strip().lower() == p.name.lower()):
        return [], True
    if p.fed_by:
        return p.fed_by, True
    if p.expression:
        found = [q.name for n in names(p.expression) if (q := ports.get(n.lower())) is not None and q.name.lower() != p.name.lower()]
        return found, True
    if not p.is_output or t.kind in ("source", "target", "sequence", "source_qualifier"):
        return [], True
    if t.kind == "lookup":  # a looked-up value is chosen by the inputs of the condition
        used = {n.lower() for r in t.rules if r.kind == "lookup" for n in names(r.text)}
        return [q.name for q in t.ports if q.is_input and q.name.lower() in used], True
    inputs = [q.name for q in t.ports if q.is_input]
    return inputs, not inputs


class Graph:
    def __init__(self, m: Mapping) -> None:
        self.m = m
        self.back: dict[Node, list[tuple[Node, bool]]] = defaultdict(list)
        self.forward: dict[Node, list[tuple[Node, bool]]] = defaultdict(list)
        self.label: dict[Node, Node] = {}
        self._seen: set[tuple[Node, Node]] = set()
        for t in m.transformations:
            for p in t.ports:
                self.label.setdefault(_node(t.name, p.name), (t.name, p.name))
        for t in m.transformations:
            ports = t.by_name()
            for p in t.ports:
                found, certain = origins(t, p, ports)
                for o in found:
                    self._add(_node(t.name, o), _node(t.name, p.name), certain)
        for link in m.links:
            a, b = _node(link.from_transformation, link.from_port), _node(link.to_transformation, link.to_port)
            if a in self.label and b in self.label:
                self._add(a, b, True)

    def _add(self, a: Node, b: Node, certain: bool) -> None:
        if (a, b) not in self._seen:
            self._seen.add((a, b))
            self.forward[a].append((b, certain))
            self.back[b].append((a, certain))

    def trace(self, transformation: str, port: str, direction: str) -> list[dict]:
        """Every port that `port` comes from (upstream) or reaches (downstream), nearest first. A port is
        certain when at least one path to it is."""
        edges = self.back if direction == "upstream" else self.forward
        start = _node(transformation, port)
        certain: dict[Node, bool] = {start: True}
        queue = deque([start])
        while queue:
            n = queue.popleft()
            for other, sure in edges[n]:
                now = certain[n] and sure
                if other not in certain or (now and not certain[other]):
                    certain[other] = now
                    queue.append(other)
        return [{"transformation": self.label[n][0], "port": self.label[n][1], "certain": c} for n, c in certain.items() if n != start]


def _reach(starts: Iterable[str], edges: dict[str, set[str]]) -> set[str]:
    seen = set(starts)
    queue = deque(seen)
    while queue:
        for n in edges[queue.popleft()] - seen:
            seen.add(n)
            queue.append(n)
    return seen


def _cycle(nodes: list[str], forward: dict[str, set[str]], back: dict[str, set[str]]) -> list[str]:
    """Transformations left when everything that has no open input is removed again and again, from
    both ends: what remains is on a loop, or between two loops."""
    left = set(nodes)
    for edges in (back, forward):
        degree = {n: len(edges[n] & left) for n in left}
        queue = deque(n for n in left if degree[n] == 0)
        opposite = forward if edges is back else back
        while queue:
            n = queue.popleft()
            left.discard(n)
            for o in opposite[n] & left:
                degree[o] -= 1
                if degree[o] == 0:
                    queue.append(o)
    return sorted(left)


_REQUIRED = {"joiner": ("join", "has no join condition"), "lookup": ("lookup", "has no lookup condition"),
             "update_strategy": ("update_strategy", "has no update strategy expression")}


def check(m: Mapping) -> list[Finding]:
    """Structural problems. An error is something the definition itself contradicts; a warning needs a
    person to look; info is worth knowing."""
    out: list[Finding] = []

    def add(code: str, severity: str, message: str, t: str = "", p: str = "", line: int = 0) -> None:
        out.append(Finding(code, severity, message, t, p, line))

    by_name = {t.name: t for t in m.transformations}
    ports = {t.name: t.by_name() for t in m.transformations}
    for name, n in Counter(t.name for t in m.transformations).items():
        if n > 1:
            add("duplicate_transformation", "error", f"{n} transformations are called {name}.", name, line=by_name[name].line)
    for t in m.transformations:
        if not t.defined:
            add("definition_missing", "warning", f"The export uses {t.definition or t.name} but does not contain its definition, so its "
                "ports can't be checked. Export it with dependencies.", t.name, line=t.line)
        for low, n in Counter(p.name.lower() for p in t.ports).items():
            if n > 1 and t.kind != "mapplet":
                p = t.port(low)
                add("duplicate_port", "error", f"{n} ports are called {p.name}.", t.name, p.name, p.line)

    # Links
    forward: dict[str, set[str]] = defaultdict(set)
    back: dict[str, set[str]] = defaultdict(set)
    into: Counter[Node] = Counter()
    linked: set[Node] = set()
    for link in m.links:
        ok = True
        for side, tn, pn, want in (("from", link.from_transformation, link.from_port, "output"), ("to", link.to_transformation, link.to_port, "input")):
            t = by_name.get(tn)
            if t is None:
                add("broken_link", "error", f"A link goes {side} {tn}.{pn}, but the mapping has no {tn}.", "", pn, link.line)
                ok = False
            elif t.defined and (p := ports[tn].get(pn.lower())) is None:
                add("broken_link", "error", f"A link goes {side} {tn}.{pn}, but {tn} has no port {pn}.", tn, pn, link.line)
                ok = False
            elif t.defined and not (p.is_output if want == "output" else p.is_input):
                add("link_direction", "error", f"A link goes {side} {tn}.{pn}, which is not an {want} port.", tn, pn, link.line)
        if ok:
            forward[link.from_transformation].add(link.to_transformation)
            back[link.to_transformation].add(link.from_transformation)
            into[_node(link.to_transformation, link.to_port)] += 1
            linked |= {_node(link.from_transformation, link.from_port), _node(link.to_transformation, link.to_port)}
    for (tn, low), n in into.items():
        if n > 1:
            p = ports[tn].get(low)
            add("several_links_into_port", "error", f"{n} links go into {tn}.{p.name if p else low}. An input port takes one.", tn,
                p.name if p else low, p.line if p else 0)
    if loop := _cycle(list(by_name), forward, back):
        add("loop", "error", f"These transformations feed each other in a loop: {', '.join(loop)}.", loop[0], line=by_name[loop[0]].line)

    # Use of transformations
    use = {c.lower() for t in m.transformations for text in [p.expression for p in t.ports] + [r.text for r in t.rules] for c in called(text)}
    targets, sources = [t.name for t in m.transformations if t.kind == "target"], [t.name for t in m.transformations if t.kind == "source"]
    if not targets:
        add("no_target", "error", "The mapping has no target.")
    if not sources:
        add("no_source", "warning", "The mapping has no source in this export.")
    reaches = _reach(targets, back)
    for t in m.transformations:
        alone = not forward[t.name] and not back[t.name]
        if alone and t.name.lower() not in use:
            add("not_connected", "warning", f"{t.name} is not connected to anything.", t.name, line=t.line)
        elif not alone and targets and t.name not in reaches:
            add("does_not_reach_target", "warning", f"Nothing from {t.name} reaches a target.", t.name, line=t.line)

    # Ports, conditions and parameters
    declared = {p.name.lower() for p in m.parameters if p.declared}
    for t in m.transformations:
        if t.kind in _REQUIRED and t.defined and t.name.lower() not in use and back[t.name]:
            kind, text = _REQUIRED[t.kind]
            if not any(r.kind == kind and r.text.strip() for r in t.rules):
                add("property_missing", "warning", f"{t.name} {text} in the export.", t.name, line=t.line)
        texts = [(p.name, p.expression, p.line) for p in t.ports if p.expression]
        texts += [("", r.text, r.line) for r in t.rules if r.kind not in ("sql", "source_filter", "lookup")]
        used: set[str] = set()
        for port, text, line in texts:
            found = names(text)
            used |= {n.lower() for n in found if n.lower() != port.lower()}
            if t.kind not in OPAQUE_KINDS and t.defined:
                for n in found:
                    if n.lower() not in ports[t.name]:
                        where = f"The expression of {t.name}.{port}" if port else f"A condition in {t.name}"
                        add("unknown_name", "error", f"{where} uses {n}, which is not a port of {t.name}.", t.name, port, line)
            for n in parameters(text):
                if n.startswith("$$") and n.lower() not in declared:
                    add("parameter_not_declared", "warning", f"{n} is used in {t.name}{'.' + port if port else ''} but the mapping does not declare it.",
                        t.name, port, line)
        if not t.defined or t.name not in reaches or not (forward[t.name] or back[t.name]):
            continue
        for p in t.ports:
            free = _node(t.name, p.name) not in linked
            if t.kind == "target" and free and not p.nullable:
                add("required_target_field_not_fed", "warning", f"{t.name}.{p.name} does not accept NULL and nothing is linked to it.", t.name, p.name, p.line)
            elif t.kind != "target" and p.is_input and free and p.name.lower() in used:
                add("used_input_not_fed", "warning", f"{t.name}.{p.name} is used in an expression or condition, but nothing is linked to it.",
                    t.name, p.name, p.line)
        idle = [p.name for p in t.ports if t.kind not in ("source", "target") and not p.is_variable and _node(t.name, p.name) not in linked
                and p.name.lower() not in used]
        if idle:
            more = f" and {len(idle) - 20} more" if len(idle) > 20 else ""
            add("unused_ports", "info", f"Not linked or used in {t.name}: {', '.join(idle[:20])}{more}.", t.name, line=t.line)
    order = {"error": 0, "warning": 1, "info": 2}
    return sorted(out, key=lambda f: (order[f.severity], f.line))
