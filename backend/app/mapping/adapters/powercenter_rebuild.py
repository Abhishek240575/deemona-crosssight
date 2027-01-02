"""Adds, changes and removes whole pieces of a PowerCenter export: ports, links and transformations.

No XML is invented. A piece is either copied character for character from another export of the same
mapping, or has the form of a neighbour in this file with only its names and datatype replaced. Afterwards
both files are read again and must differ in exactly the planned pieces."""

from __future__ import annotations

import re

from ..lossless import Document, Element, LosslessError
from ..powercenter_xml import read_elements
from ..repair.rebuild import Part, Plan
from .powercenter import PowerCenterAdapter
from .powercenter_edit import _ILLEGAL, ChangeRefused, _escape, editable_mapping, own_definition

# The attributes whose meaning is known. A neighbour with any other is not used as a pattern.
_PORT = {"DATATYPE", "DEFAULTVALUE", "DESCRIPTION", "EXPRESSION", "EXPRESSIONTYPE", "NAME", "PICTURETEXT", "PORTTYPE", "PRECISION", "SCALE"}
_LINK = {"FROMFIELD", "FROMINSTANCE", "FROMINSTANCETYPE", "TOFIELD", "TOINSTANCE", "TOINSTANCETYPE"}
# Informatica does not list these mappings among those that may be defined in the XML file.
_NOT_BUILT = re.compile(r"xml|\bmq|vsam", re.IGNORECASE)

Tree = tuple[str, dict[str, str], list]


def _tree(el: Element) -> Tree:
    return el.tag, el.attrs(), [_tree(c) for c in el.children]


def _raw(el: Element) -> str:
    return el.doc.text[el.start:el.close]


class _Edit:
    """Edits of the text, and the same changes on a tree of values to compare the result with."""

    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self.edits: list[tuple[int, int, str]] = []
        self.values: dict[int, dict[str, str]] = {}
        self.gone: set[int] = set()
        self.after: dict[int, list[Tree]] = {}
        self.before: dict[int, list[Tree]] = {}

    def set(self, el: Element, values: dict[str, str]) -> None:
        spans, now = el.spans(), el.attrs()
        for k, v in values.items():
            if k in spans and now[k] != v:
                self.edits.append((*spans[k], _escape(v)))
                self.values.setdefault(id(el), {})[k] = v

    def _gap(self, el: Element) -> int:
        """Where the blank space before the element starts."""
        at = el.start
        while at and self.doc.text[at - 1] in " \t\r\n":
            at -= 1
        return at

    def insert(self, raw: str, tree: Tree, beside: Element, *, before: bool = False) -> None:
        gap = self.doc.text[self._gap(beside):beside.start]
        if before:
            self.edits.append((beside.start, beside.start, raw + gap))
        else:
            self.edits.append((beside.close, beside.close, gap + raw))
        (self.before if before else self.after).setdefault(id(beside), []).append(tree)

    def remove(self, el: Element) -> None:
        self.edits.append((self._gap(el), el.close, ""))
        self.gone.add(id(el))

    def expected(self, el: Element) -> Tree:
        children: list[Tree] = []
        for c in el.children:
            children += self.before.get(id(c), [])
            if id(c) not in self.gone:
                children.append(self.expected(c))
            children += self.after.get(id(c), [])
        return el.tag, {**el.attrs(), **self.values.get(id(el), {})}, children

    def finish(self) -> bytes:
        # Python's sort is stable: pieces put in at the same place keep their order.
        self.edits.sort(key=lambda e: e[:2])
        try:
            data = self.doc.write(self.edits)
        except UnicodeEncodeError as exc:
            raise ChangeRefused(f"A piece has characters that the file's encoding ({self.doc.encoding}) can't hold.") from exc
        new = Document(data)
        new.check_against(data, read_elements(data))
        moved, blank = 0, []
        for start, end, text in self.edits:
            blank.append((start + moved, start + moved + len(text), ""))
            moved += len(text) - (end - start)
        if new.write(blank) != self.doc.write([(s, e, "") for s, e, _ in self.edits]):
            raise LosslessError("The changed file differs outside the planned pieces.")
        if _tree(new.root) != self.expected(self.doc.root):
            raise LosslessError("The changed file does not hold exactly the planned pieces.")
        return data


def _connector(mapping: Element, p: Part, end: tuple[str, str]) -> Element:
    want = (end[0], end[1].lower(), p.transformation, p.name.lower())
    found = [c for c in mapping.find("CONNECTOR") if (a := c.attrs()) and
             (a.get("FROMINSTANCE"), a.get("FROMFIELD", "").lower(), a.get("TOINSTANCE"), a.get("TOFIELD", "").lower()) == want]
    if not found:
        raise ChangeRefused(f"The export has no link from {'.'.join(end)} to {p.transformation}.{p.name}.")
    return found[0]


def _copied(el: Element) -> tuple[str, Tree]:
    """An element of another export, word for word."""
    if any("CRCVALUE" in x.attrs() for x in el.iter()):
        raise ChangeRefused(f"{el.attrs().get('NAME')} carries a CRCVALUE code, so PowerCenter would refuse it in another file.")
    if "java" in (el.attrs().get("TEMPLATENAME", "") + el.attrs().get("TYPE", "")).lower():
        raise ChangeRefused("Informatica does not allow Java transformations to be changed in an export.")
    return _raw(el), _tree(el)


def _like(el: Element, known: set[str], values: dict[str, str]) -> tuple[str, Tree]:
    """An element in the form of `el` with other values."""
    now, spans = el.attrs(), el.spans()
    if strange := now.keys() - known:
        raise ChangeRefused(f"{el.tag} elements in this export have {', '.join(sorted(strange))}, which CrossSight does not know how to fill in.")
    if el.children or any(_ILLEGAL.search(v) for v in values.values()):
        raise ChangeRefused(f"A new {el.tag} can't be written in the form of its neighbour.")
    out, at = [], el.start
    for k, (s, e) in sorted(spans.items(), key=lambda x: x[1]):
        out += [el.doc.text[at:s], _escape(values[k]) if k in values else el.doc.text[s:e]]
        at = e
    return "".join([*out, el.doc.text[at:el.close]]), (el.tag, {k: values.get(k, v) for k, v in now.items()}, [])


def _apply(adapter: PowerCenterAdapter, identity: tuple[str, str, str], parts: list[Part], others: dict[int, PowerCenterAdapter]) -> bytes:
    mapping = editable_mapping(adapter, identity)
    edit = _Edit(adapter.doc)
    types = {i.attrs().get("NAME", ""): i.attrs().get("TRANSFORMATION_TYPE", "") for i in mapping.find("INSTANCE")}
    if bad := next((t for t in types.values() if _NOT_BUILT.search(t)), None):
        raise ChangeRefused(f"Informatica does not list mappings with a {bad} among those that can be built in an export. Correct it in Designer.")
    placed: dict[tuple[str, str], tuple[Element, bool]] = {}  # new ports -> the existing element they stand next to

    ports: dict[tuple[int, str], tuple[dict[str, Element], Element | None]] = {}

    def other(p: Part) -> Element:
        return others[p.version].element(*identity)

    def fields_of(p: Part, version: int) -> tuple[dict[str, Element], Element | None]:
        """The ports of a transformation by name, and the first one. Read once: a wide transformation can miss many."""
        key = (version, p.transformation)
        if key not in ports:
            found = own_definition(other(p) if version else mapping, p.transformation)[1].find("TRANSFORMFIELD")
            ports[key] = {f.attrs().get("NAME", "").lower(): f for f in found}, found[0] if found else None
        return ports[key]

    for p in parts:
        if p.kind == "transformation":
            source = other(p)
            inst = next(i for i in source.find("INSTANCE") if i.attrs().get("NAME") == p.transformation)
            _, definition = own_definition(source, p.transformation)
            if any(t.attrs().get("NAME") == definition.attrs().get("NAME") for t in mapping.find("TRANSFORMATION")):
                raise ChangeRefused(f"The mapping already has a definition called {definition.attrs().get('NAME')}.")
            for tag, el in (("TRANSFORMATION", definition), *([] if p.transformation in types else [("INSTANCE", inst)])):
                beside = mapping.find(tag)
                if not beside:
                    raise ChangeRefused(f"The export has no {tag} to put {p.transformation} next to.")
                edit.insert(*_copied(el), beside[-1])
            types.setdefault(p.transformation, inst.attrs().get("TRANSFORMATION_TYPE", ""))
            p.line = mapping.find("TRANSFORMATION")[-1].line
        elif p.kind == "port":
            by_name, first = fields_of(p, 0)
            if first is None:
                raise ChangeRefused(f"{p.transformation} has no port to put {p.name} next to.")
            if not p.after:
                place = (first, True)
            else:
                place = placed.get((p.transformation, p.after.lower())) or (by_name[p.after.lower()], False)
            placed[p.transformation, p.name.lower()] = place
            if p.like:
                q = p.port
                new = _like(by_name[p.like.lower()], _PORT, {"NAME": q.name, "DATATYPE": q.datatype, "PRECISION": str(q.precision), "SCALE": str(q.scale),
                                                             "EXPRESSION": q.expression, "DESCRIPTION": ""})
            else:
                new = _copied(fields_of(p, p.version)[0][p.name.lower()])
            edit.insert(*new, place[0], before=place[1])
            p.line = place[0].line
        else:
            ends = {}
            if p.new:
                ends = {"FROMINSTANCE": p.new[0], "FROMFIELD": p.new[1], "FROMINSTANCETYPE": types.get(p.new[0], "")}
            if p.old:
                el = _connector(mapping, p, p.old)
                edit.set(el, ends) if p.new else edit.remove(el)
            else:
                links = mapping.find("CONNECTOR")
                if not links:
                    raise ChangeRefused("The export has no link to take the form of a new one from.")
                el = next((c for c in reversed(links) if c.attrs().get("TOINSTANCE") == p.transformation), links[-1])
                edit.insert(*_like(el, _LINK, {**ends, "TOINSTANCE": p.transformation, "TOFIELD": p.name, "TOINSTANCETYPE": types.get(p.transformation, "")}), el)
            p.line = el.line
    return edit.finish()


def rebuild(adapter: PowerCenterAdapter, identity: tuple[str, str, str], plan: Plan, others: dict[int, PowerCenterAdapter]) -> bytes:
    """The export with every part of the plan, one round after the other. `line` is where a part was put in the file of its round."""
    data = b""
    for parts in plan.rounds:
        data = _apply(adapter, identity, parts, others)
        adapter = PowerCenterAdapter(Document(data))
    return data
