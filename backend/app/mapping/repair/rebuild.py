"""Plans how missing ports, links and transformations are put back, without Claude.

Every part has one of three sources: the mapping itself (when it leaves only one answer), another stored
version of the same mapping, or an engineer's answer. What none of them gives is asked for. Business
logic is never written here: an expression only comes back word for word from another version."""

from __future__ import annotations

import copy
import difflib
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from ..expression import type_of
from ..model import OPAQUE_KINDS, Finding, Link, Mapping, Port, Transformation
from ..references import names

MAX_PARTS = 200
MAX_ROUNDS = 5
MAX_NEEDS = 10
EXPORT = "export"  # a need that is met by uploading another export, not by typing an answer
REMOVE = "remove"
# Codes this can work on. An error that stays stops the repair; a warning that stays is only reported.
CODES = frozenset({"broken_link", "link_direction", "several_links_into_port", "unknown_name", "definition_missing", "required_target_field_not_fed",
                   "used_input_not_fed"})
# Transformations whose input ports only carry a value in, so a new one is fully described by what feeds it.
_PLAIN = ("expression", "filter", "update_strategy", "aggregator", "lookup", "joiner")

End = tuple[str, str]  # transformation, port


@dataclass
class Part:
    """One added, changed or removed piece."""

    kind: str  # port | link | transformation
    transformation: str
    name: str  # the port; for a link, the port it goes into
    source: str  # mapping | earlier_version | engineer
    reason: str
    version: int = 0  # the stored version it comes from
    old: End | None = None  # link: where it came from before
    new: End | None = None  # link: where it comes from now; None removes it
    after: str = ""  # port: the port it follows; "" puts it first
    like: str = ""  # port: the neighbour whose form in the file it copies
    port: Port | None = None
    body: Transformation | None = None
    line: int = 0

    @property
    def before_text(self) -> str:
        return ".".join(self.old) if self.old else ""

    @property
    def after_text(self) -> str:
        if self.kind == "link":
            return ".".join(self.new) if self.new else ""
        if self.kind == "transformation":
            return f"{self.body.native_type} with {len(self.body.ports)} port{'s' * (len(self.body.ports) != 1)}"
        p = self.port
        own = p.expression if p.expression.strip().lower() != p.name.lower() else ""
        return f"{p.role} {p.datatype}({p.precision},{p.scale})" + (f" = {own}" if own else "")

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "transformation": self.transformation, "name": self.name, "before": self.before_text, "after": self.after_text,
                "source": self.source, "version": self.version, "reason": self.reason}


@dataclass
class Plan:
    mapping: Mapping  # as it will be
    rounds: list[list[Part]] = field(default_factory=list)  # applied one after the other
    needs: list[dict[str, str]] = field(default_factory=list)
    unsolved: list[str] = field(default_factory=list)  # errors nobody can answer a question about

    @property
    def parts(self) -> list[Part]:
        return [p for r in self.rounds for p in r]


@dataclass
class Other:
    """Another stored version of the same mapping."""

    version_no: int
    mapping: Mapping


def _port(m: Mapping, end: End) -> Port | None:
    t = m.transformation(end[0])
    return t.port(end[1]) if t else None


def _same(a: End, b: End) -> bool:
    return a[0] == b[0] and a[1].lower() == b[1].lower()


def _feeds(m: Mapping, end: End) -> list[End]:
    return [(x.from_transformation, x.from_port) for x in m.links if _same((x.to_transformation, x.to_port), end)]


def _gives(m: Mapping, end: End) -> bool:
    return (p := _port(m, end)) is not None and p.is_output


def _own(m: Mapping, name: str) -> bool:
    """Defined inside this mapping and used nowhere else, so a port may be added to it."""
    t = m.transformation(name)
    return bool(t and t.defined and t.kind not in ("source", "target") and t.kind not in OPAQUE_KINDS
                and not any(d.kind == "reusable" and d.via == name for d in m.dependencies))


def _uses(t: Transformation, port: str) -> bool:
    low = port.lower()
    return any(low in {n.lower() for n in names(text)} for text in [p.expression for p in t.ports if p.name.lower() != low] + [r.text for r in t.rules])


class _Round:
    def __init__(self, m: Mapping, others: list[Other], facts: dict[str, str]) -> None:
        self.m, self.others = m, others
        self.facts = {k.lower(): v.strip() for k, v in facts.items()}
        self.parts: dict[tuple, Part] = {}
        self.needs: dict[str, str] = {}
        self.unsolved: list[str] = []
        self.warned: dict[str, str] = {}  # questions worth asking only when nothing else is to be done

    def add(self, p: Part) -> None:
        self.parts.setdefault((p.kind, p.transformation, p.name.lower(), p.before_text.lower()), p)

    # --- answers ---

    def answer(self, into: End) -> End | str | None:
        """An engineer's answer to what should feed a port: a port, REMOVE, or None when there is no usable one."""
        text = self.facts.get(".".join(into).lower(), "")
        if text.lower() == REMOVE:
            return REMOVE
        t, _, p = text.partition(".")
        found = next((x for x in self.m.transformations if x.name.lower() == t.strip().lower()), None)
        port = found.port(p.strip()) if found else None
        return (found.name, port.name) if port and port.is_output else None

    def question(self, into: End, why: str, near: End | None, removable: bool) -> str:
        want = _port(self.m, into)
        kind = type_of(want.datatype) if want else None
        options = []
        if near and (t := self.m.transformation(near[0])):
            out = [p for p in t.ports if p.is_output and (kind is None or type_of(p.datatype) == kind)]
            close = difflib.get_close_matches(near[1].lower(), [p.name.lower() for p in out], 3, 0.5)
            options = [f"{t.name}.{p.name}" for p in out if p.name.lower() in close]
        given = self.facts.get(".".join(into).lower())
        return (f"{why} Which port should feed {'.'.join(into)}? Write it as TRANSFORMATION.PORT."
                + (f" Ports with a similar name: {', '.join(options)}." if options else "")
                + (" Write remove to delete the link." if removable else "")
                + (f" {given} is not an output port of this mapping." if given else ""))

    # --- sources ---

    def from_versions(self, into: End) -> tuple[int, End] | None:
        """What fed this port in another version where that link was sound."""
        for o in self.others:
            found = _feeds(o.mapping, into)
            if len(found) == 1 and _gives(o.mapping, found[0]) and (p := _port(o.mapping, into)) is not None and p.is_input:
                return o.version_no, found[0]
        return None

    def restore_port(self, end: End) -> bool:
        if not _own(self.m, end[0]):
            return False
        for o in self.others:
            t = o.mapping.transformation(end[0])
            p = t.port(end[1]) if t and _own(o.mapping, t.name) and t.kind == self.m.transformation(end[0]).kind else None
            if p is None:
                continue
            here = self.m.transformation(end[0]).by_name()
            order = [q.name for q in t.ports]
            earlier = order[:order.index(p.name)]
            after = next((here[n.lower()].name for n in reversed(earlier) if n.lower() in here), "")
            self.add(Part("port", end[0], p.name, "earlier_version", f"Version {o.version_no} has this port. It is put back unchanged.", o.version_no,
                          after=after, port=copy.deepcopy(p)))
            return True
        return False

    def restore_transformation(self, name: str) -> bool:
        here = self.m.transformation(name)
        for o in self.others:
            t = o.mapping.transformation(name)
            if t is None or not t.defined or t.kind in ("source", "target", "mapplet") or (here and here.native_type != t.native_type) or \
                    any(d.kind == "reusable" and d.via == name for d in o.mapping.dependencies):
                continue
            self.add(Part("transformation", name, name, "earlier_version", f"Version {o.version_no} has this transformation. It is put back unchanged.",
                          o.version_no, body=copy.deepcopy(t)))
            present = {x.name for x in self.m.transformations} | {name}
            for x in o.mapping.links:
                a, b = (x.from_transformation, x.from_port), (x.to_transformation, x.to_port)
                if name in (a[0], b[0]) and a[0] in present and b[0] in present and not _feeds(self.m, b) and _gives(o.mapping, a) and \
                        (a[0] == name or _gives(self.m, a)) and (b[0] == name or _port(self.m, b)):
                    self.add(Part("link", b[0], b[1], "earlier_version", f"Version {o.version_no} has this link.", o.version_no, new=a))
            return True
        return False

    def build_input(self, into: End, feed: End, source: str) -> bool:
        """A new input port, when what feeds it and a neighbour fed by the same transformation settle everything about it."""
        t, given, giver = self.m.transformation(into[0]), _port(self.m, feed), self.m.transformation(feed[0])
        if t is None or t.kind not in _PLAIN or not _own(self.m, t.name) or giver is None or giver.kind == "source" or given is None or not given.is_output:
            return False
        if any(_same((x.from_transformation, x.from_port), into) for x in self.m.links) or not _uses(t, into[1]):
            return False  # it also passes a value on, or nothing needs it
        fed = {x.to_port.lower() for x in self.m.links if x.to_transformation == t.name and x.from_transformation == feed[0]}
        like = next((p for p in reversed(t.ports) if p.name.lower() in fed and p.is_input and not p.is_variable and not p.default and not p.fed_by
                     and p.expression.strip().lower() in ("", p.name.lower()) and (t.kind == "joiner" or not p.is_output)
                     and (t.kind != "aggregator" or p.role == "INPUT")), None)
        if like is None:
            return False
        port = replace(like, name=into[1], datatype=given.datatype, precision=given.precision, scale=given.scale,
                       expression=into[1] if like.expression else "", fed_by=[])
        self.add(Part("port", t.name, into[1], source, f"{t.name} uses {into[1]}, and {'.'.join(feed)} feeds it. It gets the datatype of {'.'.join(feed)} "
                      f"and the same form as its neighbour {like.name}.", after=like.name, like=like.name, port=port))
        return True

    # --- faults ---

    def fix_link(self, x: Link) -> None:
        a, b = (x.from_transformation, x.from_port), (x.to_transformation, x.to_port)
        ta, tb = self.m.transformation(a[0]), self.m.transformation(b[0])
        name = f"The link from {'.'.join(a)} to {'.'.join(b)}"
        said = self.answer(b)
        if said == REMOVE:
            self.add(Part("link", *b, "engineer", "You answered that this link should be removed.", old=a))
            return
        if said:
            if not _same(said, a):
                self.add(Part("link", *b, "engineer", f"You answered that {'.'.join(said)} feeds this port.", old=a, new=said))
                return
        elif not _gives(self.m, a):
            if (was := self.from_versions(b)) and (_gives(self.m, was[1]) or _same(was[1], a)):
                if not _same(was[1], a):
                    self.add(Part("link", *b, "earlier_version", f"Version {was[0]} feeds this port from {'.'.join(was[1])}, which still exists.", was[0],
                                  old=a, new=was[1]))
                    return
                if (self.restore_transformation(a[0]) if ta is None else self.restore_port(a) if _port(self.m, a) is None else False):
                    return
            if tb is None and not self.restore_transformation(b[0]):
                self.needs[EXPORT] = f"{name} is broken on both sides. Upload an export of this mapping that has {a[0]} and {b[0]}."
                return
            self.needs[".".join(b)] = self.question(b, f"{name} is broken: {a[0]} has no such output port." if ta else
                                                    f"{name} is broken: the mapping has no {a[0]}, and no stored version has it.", a, True)
            return
        if tb is None:
            if not self.restore_transformation(b[0]):
                self.needs[EXPORT] = f"{name} goes to {b[0]}, which the mapping does not have. Upload an export of this mapping that has {b[0]}."
        elif _port(self.m, b) is None:
            if not (self.restore_port(b) or self.build_input(b, a, "mapping")):
                if _own(self.m, b[0]) and not _uses(tb, b[1]) and not any(_same((y.from_transformation, y.from_port), b) for y in self.m.links):
                    self.needs[".".join(b)] = f"{name} goes to a port that does not exist and that nothing uses. Write remove to delete the link, or " \
                                              f"upload an export of this mapping that has {'.'.join(b)}."
                else:
                    self.needs[EXPORT] = f"{b[0]} has no port {b[1]}, and the mapping does not show what it should look like. Upload an export of this " \
                                         "mapping that has it."
        else:
            self.unsolved.append(f"{name} goes into a port that takes no input.")

    def run(self, findings: list[Finding]) -> None:
        bad = {(f.code, f.line) for f in findings if f.code in ("broken_link", "link_direction")}
        for x in self.m.links:
            if {("broken_link", x.line), ("link_direction", x.line)} & bad and not (_gives(self.m, (x.from_transformation, x.from_port)) and
                                                                                   (p := _port(self.m, (x.to_transformation, x.to_port))) and p.is_input):
                self.fix_link(x)
        for f in findings:
            into = (f.transformation, f.port)
            if f.code == "several_links_into_port":
                feeds = _feeds(self.m, into)
                said, was = self.answer(into), self.from_versions(into)
                keep = said if said and said != REMOVE else was[1] if was else None
                if keep and any(_same(keep, x) for x in feeds):
                    dropped = list(feeds)
                    dropped.remove(next(x for x in feeds if _same(keep, x)))
                    for x in dropped:
                        self.add(Part("link", *into, "engineer" if said else "earlier_version", f"{'You answered' if said else f'Version {was[0]} shows'} that "
                                      f"{'.'.join(keep)} feeds this port.", 0 if said else was[0], old=x))
                else:
                    self.needs[".".join(into)] = f"{' and '.join('.'.join(x) for x in feeds)} both go into {'.'.join(into)}, which takes one link. " \
                                                 "Which one should stay? Write it as TRANSFORMATION.PORT."
            elif f.code == "unknown_name":
                found = re.search(r" uses (\S+), which is not a port", f.message)
                port = (f.transformation, found[1]) if found else None
                if port is None or _feeds(self.m, port):  # its broken link is handled above
                    continue
                said = self.answer(port)
                if said and said != REMOVE and self.build_input(port, said, "engineer"):
                    self.add(Part("link", *port, "engineer", f"You answered that {'.'.join(said)} feeds this port.", new=said))
                elif self.restore_port(port):
                    if (was := self.from_versions(port)) and _gives(self.m, was[1]):  # otherwise the next round finds it
                        self.add(Part("link", *port, "earlier_version", f"Version {was[0]} has this link.", was[0], new=was[1]))
                else:
                    self.needs[".".join(port)] = self.question(port, f"{f.transformation} uses {port[1]}, but has no such port.", None, False)
            elif f.code == "definition_missing":
                if not self.restore_transformation(f.transformation):
                    self.warned[EXPORT] = f"The export does not contain the definition of {f.transformation}. Export the mapping with its dependencies and upload it."
            elif f.code in ("required_target_field_not_fed", "used_input_not_fed"):
                said, was = self.answer(into), self.from_versions(into)
                if said and said != REMOVE:
                    self.add(Part("link", *into, "engineer", f"You answered that {'.'.join(said)} feeds this port.", new=said))
                elif was and _gives(self.m, was[1]):
                    self.add(Part("link", *into, "earlier_version", f"Version {was[0]} has this link.", was[0], new=was[1]))
                elif not (was and (self.restore_port(was[1]) if self.m.transformation(was[1][0]) else self.restore_transformation(was[1][0]))):
                    self.warned[".".join(into)] = self.question(into, f"Nothing is linked to {'.'.join(into)}.", into, False)


def _put(m: Mapping, p: Part) -> None:
    """Make the same change in the model."""
    if p.kind == "port":
        ports = m.transformation(p.transformation).ports
        at = next((i + 1 for i, q in enumerate(ports) if q.name.lower() == p.after.lower()), 0) if p.after else 0
        ports.insert(at, copy.deepcopy(p.port))
    elif p.kind == "transformation":
        t, body = m.transformation(p.transformation), copy.deepcopy(p.body)
        if t is None:
            m.transformations.append(body)
        else:
            body.properties = {**body.properties, **t.properties}
            m.transformations[m.transformations.index(t)] = body
    elif p.old is None:
        m.links.append(Link(*p.new, p.transformation, p.name))
    else:
        x = next(x for x in m.links if _same((x.to_transformation, x.to_port), (p.transformation, p.name)) and _same((x.from_transformation, x.from_port), p.old))
        if p.new is None:
            m.links.remove(x)
        else:
            x.from_transformation, x.from_port = p.new


def plan(m: Mapping, findings: list[Finding], check, others: list[Other], facts: dict[str, str]) -> Plan:
    """What to put back so that `findings` go away. `check(mapping)` gives the findings of a changed mapping;
    parts put back in one round can show what is missing next."""
    out = Plan(copy.deepcopy(m))
    for i, x in enumerate(out.mapping.links):  # lines identify links here, so each needs its own
        x.line = x.line or -1 - i
    todo = [f for f in findings if f.code in CODES]
    start = {(f.code, f.transformation, f.port, f.message) for f in check(out.mapping)}
    for _ in range(MAX_ROUNDS):
        r = _Round(out.mapping, others, facts)
        r.run(todo)
        out.needs = [{"name": k, "question": q} for k, q in r.needs.items()][:MAX_NEEDS]
        out.unsolved = r.unsolved
        if not out.rounds and not r.parts and not r.needs and not r.unsolved:
            out.needs = [{"name": k, "question": q} for k, q in r.warned.items()][:MAX_NEEDS]
        if not r.parts:
            return out
        # Ports in the order they have in the version they come from, so that neighbours put back together stay in order.
        order = {o.version_no: {(t.name, p.name): i for t in o.mapping.transformations for i, p in enumerate(t.ports)} for o in others}
        parts = sorted(r.parts.values(), key=lambda p: ({"transformation": 0, "port": 1, "link": 2}[p.kind], order.get(p.version, {}).get((p.transformation, p.name), 0)
                                                        if p.kind == "port" else 0))
        last: dict[tuple[str, str], str] = {}
        for p in parts:  # several ports after the same neighbour: each follows the one before it
            if p.kind == "port":
                key = (p.transformation, p.after.lower())
                p.after, last[key] = last.get(key, p.after), p.name
            _put(out.mapping, p)
        for i, x in enumerate(out.mapping.links):
            x.line = x.line or -100000 - i
        out.rounds.append(parts)
        if len(out.parts) > MAX_PARTS:
            out.unsolved = [f"More than {MAX_PARTS} parts are missing. Start from a complete export instead."]
            return out
        had = {(f.code, f.transformation, f.port, f.message) for f in todo}
        todo = [f for f in check(out.mapping) if f.code in CODES and ((k := (f.code, f.transformation, f.port, f.message)) in had or k not in start)]
    out.unsolved = ["The missing parts depend on each other in a way CrossSight can't settle."]
    return out


def differences(planned: Mapping, actual: Mapping) -> list[str]:
    """Where the mapping read back from the new file is not the planned one."""
    def shape(t: Transformation) -> dict[str, Any]:
        d = asdict(t)
        d["line"] = 0
        d["ports"] = [{**p, "line": 0} for p in d["ports"]]
        d["rules"] = sorted(({**r, "line": 0} for r in d["rules"]), key=str)
        return d

    def links(m: Mapping) -> list[tuple]:
        return sorted((x.from_transformation, x.from_port.lower(), x.to_transformation, x.to_port.lower()) for x in m.links)
    want, got = {t.name: shape(t) for t in planned.transformations}, {t.name: shape(t) for t in actual.transformations}
    out = [n for n in sorted(want.keys() | got.keys()) if want.get(n) != got.get(n)]
    return out + (["the links"] if links(planned) != links(actual) else [])
