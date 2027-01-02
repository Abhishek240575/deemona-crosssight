"""Makes named changes inside a PowerCenter export and proves that nothing else changed.

Informatica allows mappings in an exported file to be edited and imported again, with limits that are
enforced here: elements that carry a CRCVALUE code, Java transformations, and mappings built on
PeopleSoft or SAP tables are refused (PowerCenter Repository Guide, "Modifiable Objects" and "CRCVALUE Codes")."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from ..lossless import Document, Element, LosslessError
from ..powercenter_xml import read_elements
from .powercenter import PowerCenterAdapter

PORT_FIELDS = {"expression": "EXPRESSION", "default": "DEFAULTVALUE", "datatype": "DATATYPE", "precision": "PRECISION", "scale": "SCALE"}
PROPERTIES = ("Filter Condition", "Join Condition", "Lookup condition", "Update Strategy Expression", "Transaction Control Expression", "Join Type",
              "Lookup policy on multiple match")
FIELDS = (*PORT_FIELDS, "property", "group_condition")
_NOT_MODIFIABLE = re.compile(r"peoplesoft|\bsap\b|siebel", re.IGNORECASE)
_ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class ChangeRefused(ValueError):
    pass


@dataclass
class Change:
    transformation: str
    field: str  # one of FIELDS
    name: str  # the port, property or router group
    before: str
    after: str
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def where(self) -> str:
        return f"{self.transformation}.{self.name}" + ("" if self.field in ("expression", "property", "group_condition") else f" ({self.field})")


def same(a: str, b: str) -> bool:
    """Equal apart from line-end style and outer spaces, which do not survive being quoted back."""
    return a.replace("\r\n", "\n").strip() == b.replace("\r\n", "\n").strip()


def _escape(value: str) -> str:
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")
    return value.replace("\r", "&#xD;").replace("\n", "&#xA;").replace("\t", "&#x9;")


def _one(found: list[Element], what: str) -> Element:
    if len(found) != 1:
        raise ChangeRefused(f"The export has {len(found) or 'no'} {what}.")
    return found[0]


def own_definition(mapping: Element, name: str) -> tuple[Element, Element]:
    """The instance called `name` and its definition, when the definition belongs to this use alone."""
    inst = _one([i for i in mapping.find("INSTANCE") if i.attrs().get("NAME") == name], f"transformation called {name}")
    a = inst.attrs()
    ref = a.get("TRANSFORMATION_NAME") or a.get("NAME", "")
    local = [t for t in mapping.find("TRANSFORMATION") if t.attrs().get("NAME") == ref]
    if not local:
        raise ChangeRefused(f"{name} is not defined inside this mapping. Changing a shared object would change every mapping that uses it.")
    definition = _one(local, f"definition of {ref}")
    if sum((i.attrs().get("TRANSFORMATION_NAME") or i.attrs().get("NAME")) == ref for i in mapping.find("INSTANCE")) > 1:
        raise ChangeRefused(f"{ref} is used more than once in the mapping, so changing it would change each use.")
    if "java" in (definition.attrs().get("TEMPLATENAME", "") + definition.attrs().get("TYPE", "")).lower():
        raise ChangeRefused("Informatica does not allow Java transformations to be changed in an export.")
    if any("CRCVALUE" in x.attrs() for x in (inst, definition)):
        raise ChangeRefused(f"{name} carries a CRCVALUE code, and PowerCenter refuses to import it after a change. Correct it in Designer.")
    return inst, definition


def _place(mapping: Element, c: Change) -> tuple[Element, str]:
    """The element and attribute that hold the value to change."""
    inst, definition = own_definition(mapping, c.transformation)
    low = c.name.lower()

    def named(el: Element, tag: str) -> list[Element]:
        return [x for x in el.find(tag) if x.attrs().get("NAME", "").lower() == low]

    if c.field in PORT_FIELDS:
        el, attr = _one(named(definition, "TRANSFORMFIELD"), f"port called {c.name} in {c.transformation}"), PORT_FIELDS[c.field]
    elif c.field == "group_condition":
        el, attr = _one(named(definition, "GROUP"), f"group called {c.name} in {c.transformation}"), "EXPRESSION"
    elif c.field == "property" and low in {p.lower() for p in PROPERTIES}:
        # A value set where the transformation is used wins over the one in its definition.
        el, attr = _one(named(inst, "TABLEATTRIBUTE") or named(definition, "TABLEATTRIBUTE"), f"property called {c.name} in {c.transformation}"), "VALUE"
    else:
        raise ChangeRefused(f"CrossSight does not change {c.name} of {c.transformation}.")
    if attr not in el.attrs():
        raise ChangeRefused(f"{c.where} has no value in the export to change.")
    if "CRCVALUE" in el.attrs():
        raise ChangeRefused(f"{c.where} carries a CRCVALUE code, and PowerCenter refuses to import it after a change. Correct it in Designer.")
    return el, attr


def editable_mapping(adapter: PowerCenterAdapter, identity: tuple[str, str, str]) -> Element:
    """The mapping's element, when Informatica allows this mapping to be changed in an export."""
    doc, mapping = adapter.doc, adapter.element(*identity)
    holders = [doc.root, *doc.root.find("REPOSITORY"), *(f for r, n, f in adapter.folders if (r, n) == identity[:2]), mapping]
    if any("CRCVALUE" in h.attrs() for h in holders):
        raise ChangeRefused("The export carries a CRCVALUE code for this mapping, and PowerCenter refuses to import it after a change. Correct it in Designer.")
    kinds = " ".join(i.attrs().get("TRANSFORMATION_TYPE", "") for i in mapping.find("INSTANCE"))
    used = {i.attrs().get("TRANSFORMATION_NAME") for i in mapping.find("INSTANCE")}
    kinds += " " + " ".join(x.attrs().get("DATABASETYPE", "") for _, _, f in adapter.folders for x in f.find("SOURCE") + f.find("TARGET") if x.attrs().get("NAME") in used)
    if _NOT_MODIFIABLE.search(kinds):
        raise ChangeRefused("Informatica does not allow mappings with PeopleSoft, SAP or Siebel objects to be changed in an export. Correct it in Designer.")
    return mapping


def apply(adapter: PowerCenterAdapter, identity: tuple[str, str, str], changes: list[Change]) -> bytes:
    """The export with exactly these changes. Fills in each change's `before` and `line` from the file."""
    doc, mapping = adapter.doc, editable_mapping(adapter, identity)
    edits: list[tuple[int, int, str]] = []
    for c in changes:
        el, attr = _place(mapping, c)
        actual = el.attrs()[attr]
        if not same(actual, c.before):
            raise ChangeRefused(f"The current value of {c.where} is not what the proposal says it is.")
        if _ILLEGAL.search(c.after):
            raise ChangeRefused(f"The new value of {c.where} has characters that are not allowed in the file.")
        after = c.after.replace("\r\n", "\n").strip()
        if "\r\n" in actual:
            after = after.replace("\n", "\r\n")
        try:
            after.encode(doc.encoding)
        except UnicodeEncodeError as exc:
            raise ChangeRefused(f"The new value of {c.where} has characters that the file's encoding ({doc.encoding}) can't hold.") from exc
        if after == actual.strip():
            raise ChangeRefused(f"The proposal leaves {c.where} as it is.")
        c.before, c.after, c.line = actual, after, el.line
        edits.append((*el.spans()[attr], _escape(after)))
    edits.sort()
    if any(a[1] > b[0] or a[:2] == b[:2] for a, b in zip(edits, edits[1:])):
        raise ChangeRefused("The proposal changes the same value twice.")
    data = doc.write(edits)
    _prove(doc, data, edits, len(changes))
    return data


def _prove(doc: Document, data: bytes, edits: list[tuple[int, int, str]], n: int) -> None:
    """Read both files again and compare: the same elements, exactly `n` different values, and every
    character outside those values the same."""
    new = Document(data)
    new.check_against(data, read_elements(data))
    moved, blank = 0, []
    for start, end, text in edits:
        blank.append((start + moved, start + moved + len(text), ""))
        moved += len(text) - (end - start)
    if new.write(blank) != doc.write([(s, e, "") for s, e, _ in edits]):
        raise LosslessError("The changed file differs outside the changed values.")
    differing = 0
    for a, b in zip(doc.root.iter(), new.root.iter(), strict=True):
        x, y = a.attrs(), b.attrs()
        if a.tag != b.tag or x.keys() != y.keys():
            raise LosslessError("The changed file has other elements than the original.")
        differing += sum(x[k] != y[k] for k in x)
    if differing != n:
        raise LosslessError(f"The changed file differs in {differing} values instead of {n}.")
