"""Reads a PowerCenter repository export (the XML that Repository Manager / Designer "Export
Objects" or `pmrep objectexport` writes) into a MappingDefinition.

The export is untrusted input: entity declarations are refused (no entity expansion, no
external entities), and the size is capped by the caller."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from typing import Any

from .definition import ConnectorDef, FieldDef, InstanceDef, MappingDefinition


class MappingParseError(ValueError):
    pass


_ENTITY = re.compile(rb"<!ENTITY", re.IGNORECASE)


def _int(v: str | None) -> int:
    try:
        return int(v or 0)
    except ValueError:
        return 0


def _field(el: ET.Element) -> FieldDef:
    return FieldDef(
        name=el.get("NAME", ""),
        datatype=el.get("DATATYPE", ""),
        precision=_int(el.get("PRECISION")),
        scale=_int(el.get("SCALE")),
        nullable=el.get("NULLABLE", "NULL").upper() != "NOTNULL",
        port_type=el.get("PORTTYPE", ""),
        expression=el.get("EXPRESSION", ""),
    )


def _transformation(el: ET.Element, name: str | None = None) -> InstanceDef:
    return InstanceDef(
        name=name or el.get("NAME", ""),
        kind="transformation",
        type=el.get("TYPE", ""),
        definition=el.get("NAME", ""),
        fields=[_field(f) for f in el.findall("TRANSFORMFIELD")],
        attributes={a.get("NAME", ""): a.get("VALUE", "") for a in el.findall("TABLEATTRIBUTE")},
    )


def _check_entities(data: bytes) -> None:
    # Zero bytes are dropped for this check so that a UTF-16 file cannot hide a declaration.
    if _ENTITY.search(data.replace(b"\x00", b"")):
        raise MappingParseError("The export declares XML entities, which CrossSight does not accept.")


def read_elements(data: bytes) -> Iterator[tuple[str, dict[str, str]]]:
    """Tag and attributes of every element in file order, without keeping the whole tree in memory."""
    _check_entities(data)
    try:
        for event, el in ET.iterparse(io.BytesIO(data.replace(b"\x1f", b" ")), events=("start", "end")):
            if event == "start":
                yield el.tag, el.attrib
            else:
                el.clear()
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise MappingParseError(f"Not a readable XML file: {exc}") from exc


def read_root(data: bytes) -> ET.Element:
    """The POWERMART element of an export. The file is never changed, only read."""
    _check_entities(data)
    try:
        # ASCII 31 is not allowed in XML 1.0, but PowerCenter exports can contain it; read past it
        # and report it (the PowerCenter to cloud conversion fails on it).
        root = ET.fromstring(data.replace(b"\x1f", b" "))
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise MappingParseError(f"Not a readable XML file: {exc}") from exc
    if root.tag != "POWERMART":
        raise MappingParseError("Not a PowerCenter export: the root element is not POWERMART.")
    return root


def inspect_export(root: ET.Element) -> list[dict[str, Any]]:
    """What the export says about each mapping in it. Nothing is inferred: an attribute the file does
    not have is null."""
    found = []
    for repo in root.findall("./REPOSITORY"):
        for folder in repo.findall("FOLDER"):
            sessions: dict[str, list[str]] = {}
            for s in folder.iter("SESSION"):
                sessions.setdefault(s.get("MAPPINGNAME", ""), []).append(s.get("NAME", ""))
            for m in folder.findall("MAPPING"):
                name = m.get("NAME", "")
                found.append({
                    "repository": repo.get("NAME", ""), "folder": folder.get("NAME", ""), "name": name,
                    "details": {
                        "exported_at": root.get("CREATION_DATE"), "repository_version": root.get("REPOSITORY_VERSION"),
                        "native_version": m.get("VERSIONNUMBER"), "marked_valid": m.get("ISVALID"),
                        "description": (m.get("DESCRIPTION") or "")[:1000] or None,
                        "objects": len(m.findall("INSTANCE")), "links": len(m.findall("CONNECTOR")),
                        "sessions": sorted(set(sessions.get(name, [])))[:50],
                    },
                })
    return found


def parse_export(data: bytes, mapping_name: str | None = None, root: ET.Element | None = None) -> MappingDefinition:
    """Parse the export and return the mapping named `mapping_name` (letter case ignored), or the
    only / first mapping when that name is not given or not found."""
    root = read_root(data) if root is None else root
    unit_separator = b"\x1f" in data

    folders = root.findall("./REPOSITORY/FOLDER")
    mappings = [(f, m) for f in folders for m in f.findall("MAPPING")]
    if not mappings:
        raise MappingParseError("The export contains no mapping. Export the mapping (or its workflow) with dependencies.")
    chosen = None
    if mapping_name:
        chosen = next(((f, m) for f, m in mappings if m.get("NAME", "").lower() == mapping_name.lower()), None)
    folder, mapping = chosen or mappings[0]

    sources = {s.get("NAME", ""): s for f in folders for s in f.findall("SOURCE")}
    targets = {t.get("NAME", ""): t for f in folders for t in f.findall("TARGET")}
    reusable = {t.get("NAME", ""): t for f in folders for t in f.findall("TRANSFORMATION")}
    mapplets = {m.get("NAME", ""): m for f in folders for m in f.findall("MAPPLET")}
    local = {t.get("NAME", ""): t for t in mapping.findall("TRANSFORMATION")}

    md = MappingDefinition(name=mapping.get("NAME", ""), folder=folder.get("NAME", ""))
    md.repository = next((r.get("NAME", "") for r in root.findall("./REPOSITORY") if folder in r.findall("FOLDER")), "")
    md.export_facts = {
        "bytes": str(len(data)),
        "unit_separator": "yes" if unit_separator or b"&#31;" in data or b"&#x1f;" in data.lower() else "no",
        "target_load_order_groups": str(len(mapping.findall("TARGETLOADORDER"))),
    }
    # Session names used by more than one workflow in the same folder.
    dupes = []
    for f in folders:
        seen: dict[str, set[str]] = {}
        for wf in f.findall("WORKFLOW"):
            for sess in wf.findall("SESSION"):
                seen.setdefault(sess.get("NAME", ""), set()).add(wf.get("NAME", ""))
            for ti in wf.findall("TASKINSTANCE"):
                if ti.get("TASKTYPE") == "Session":
                    seen.setdefault(ti.get("TASKNAME", ti.get("NAME", "")), set()).add(wf.get("NAME", ""))
        dupes += [f"{n} ({', '.join(sorted(w))})" for n, w in seen.items() if len(w) > 1]
    md.export_facts["duplicate_session_names"] = "; ".join(sorted(dupes))
    md.other_mappings = [m.get("NAME", "") for _, m in mappings if m is not mapping]

    for inst in mapping.findall("INSTANCE"):
        name = inst.get("NAME", "")
        ref = inst.get("TRANSFORMATION_NAME", name)
        ttype = inst.get("TRANSFORMATION_TYPE", "")
        kind = inst.get("TYPE", "").upper()
        if kind == "SOURCE" or ttype == "Source Definition":
            s = sources.get(ref)
            md.instances.append(InstanceDef(
                name=name, kind="source", type="Source Definition", definition=ref,
                database_type=s.get("DATABASETYPE", "") if s is not None else "",
                fields=[_field(f) for f in s.findall("SOURCEFIELD")] if s is not None else [],
                attributes={"owner": s.get("OWNERNAME", "")} if s is not None else {},
            ))
        elif kind == "TARGET" or ttype == "Target Definition":
            t = targets.get(ref)
            md.instances.append(InstanceDef(
                name=name, kind="target", type="Target Definition", definition=ref,
                database_type=t.get("DATABASETYPE", "") if t is not None else "",
                fields=[_field(f) for f in t.findall("TARGETFIELD")] if t is not None else [],
            ))
        elif ttype == "Mapplet":
            mp = mapplets.get(ref)
            md.instances.append(InstanceDef(
                name=name, kind="mapplet", type="Mapplet", definition=ref,
                fields=[f for t in (mp.findall("TRANSFORMATION") if mp is not None else [])
                        if t.get("TYPE") in ("Input Transformation", "Output Transformation") for f in _transformation(t).fields],
                attributes={"transformation_types": ",".join(sorted({t.get("TYPE", "") for t in mp.findall("TRANSFORMATION")}))}
                if mp is not None else {},
            ))
        else:
            t = local.get(ref) if ref in local else reusable.get(ref)
            if t is not None:
                md.instances.append(_transformation(t, name))
            else:
                md.instances.append(InstanceDef(name=name, kind="transformation", type=ttype, definition=ref))

    for c in mapping.findall("CONNECTOR"):
        md.connectors.append(ConnectorDef(c.get("FROMINSTANCE", ""), c.get("FROMFIELD", ""),
                                          c.get("TOINSTANCE", ""), c.get("TOFIELD", "")))

    for f in folders:
        for s in f.findall("SESSION") + [x for wf in f.findall("WORKFLOW") for x in wf.findall("SESSION")]:
            if s.get("MAPPINGNAME", "").lower() == md.name.lower():
                md.session_attributes.update({a.get("NAME", ""): a.get("VALUE", "") for a in s.findall("ATTRIBUTE")})
                md.session_attributes["session_name"] = s.get("NAME", "")
        for cfg in f.findall("CONFIG"):
            for a in cfg.findall("ATTRIBUTE"):
                md.session_attributes.setdefault(a.get("NAME", ""), a.get("VALUE", ""))
        for t in f.findall("TASK"):
            md.workflow_objects.append({"kind": "task", "type": t.get("TYPE", ""), "name": t.get("NAME", "")})
        for wf in f.findall("WORKFLOW"):
            md.workflow_objects.append({"kind": "workflow", "type": "Workflow", "name": wf.get("NAME", "")})
            for ti in wf.findall("TASKINSTANCE"):
                md.workflow_objects.append({"kind": "task", "type": ti.get("TASKTYPE", ""), "name": ti.get("NAME", ""),
                                            "workflow": wf.get("NAME", "")})
            for t in wf.findall("TASK"):
                attrs = {a.get("NAME", ""): a.get("VALUE", "") for a in t.findall("ATTRIBUTE")}
                md.workflow_objects.append({"kind": "task", "type": t.get("TYPE", ""), "name": t.get("NAME", ""),
                                            "workflow": wf.get("NAME", ""),
                                            "expression": " ".join(v.get("EXPRESSION", "") for v in t.findall("VALUEPAIR"))
                                            or attrs.get("Condition", "")})
    return md
