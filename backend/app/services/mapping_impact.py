"""Dependency and impact reports of one stored mapping version: what it takes from and gives to, in its own
export and in the other mappings stored here. Each report says what it could not see."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..mapping.graph import Graph
from ..mapping.model import Mapping
from ..models import MappingAnalysis, MappingAsset, MappingDependency, MappingVersion


def _others(db: Session, v: MappingVersion, wanted: dict[str, set[str]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """(kind, lower-case name) -> other mappings whose newest uploaded version has that dependency."""
    names = {n.lower() for ns in wanted.values() for n in ns}
    if not names:
        return {}
    newest = (select(MappingVersion.asset_id, func.max(MappingVersion.version_no).label("no"))
              .where(MappingVersion.tenant_id == v.tenant_id, MappingVersion.origin == "original").group_by(MappingVersion.asset_id).subquery())
    rows = db.execute(
        select(MappingDependency.kind, func.lower(MappingDependency.name), MappingAsset.id, MappingAsset.name, MappingAsset.folder, MappingVersion.id, MappingVersion.version_no)
        .join(MappingVersion, MappingVersion.id == MappingDependency.version_id).join(MappingAsset, MappingAsset.id == MappingVersion.asset_id)
        .join(newest, (newest.c.asset_id == MappingVersion.asset_id) & (newest.c.no == MappingVersion.version_no))
        .where(MappingDependency.tenant_id == v.tenant_id, MappingVersion.asset_id != v.asset_id, func.md5(func.lower(MappingDependency.name)).in_([func.md5(n) for n in names]))
        .distinct().order_by(MappingAsset.name, MappingAsset.id).limit(2000))
    out: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for kind, name, asset_id, mapping, folder, version_id, no in rows:
        if name in names:
            out[kind, name].append({"mapping_id": asset_id, "version_id": version_id, "version_no": no, "mapping": mapping, "folder": folder})
    return out


def _report(key: str, title: str, rows: list[dict[str, Any]], not_seen: list[str]) -> dict[str, Any]:
    return {"key": key, "title": title, "rows": rows, "not_seen": not_seen}


def reports(db: Session, v: MappingVersion, m: Mapping, transformation: str = "") -> list[dict[str, Any]]:
    """The six reports. With `transformation`, up- and downstream show only what is connected to it."""
    graph, ts = Graph(m), {t.name: t for t in m.transformations}
    reach: dict[str, dict[str, set[str]]] = {}
    for direction in ("upstream", "downstream"):
        fields: dict[str, set[str]] = defaultdict(set)
        if transformation:
            for p in ts[transformation].ports:
                for x in graph.trace(transformation, p.name, direction):
                    fields[x["transformation"]].add(x["port"])
        reach[direction] = fields

    names: dict[str, set[str]] = defaultdict(set)
    for d in m.dependencies:
        names[d.kind].add(d.name)
    others = _others(db, v, names)

    def used_by(name: str, *kinds: str) -> list[dict[str, Any]]:
        seen: dict[Any, dict[str, Any]] = {}
        for k in kinds:
            for x in others.get((k, name.lower()), []):
                seen.setdefault(x["mapping_id"], {**x, "as": k})
        return list(seen.values())

    def flow(kind: str, direction: str, *other_kinds: str) -> list[dict[str, Any]]:
        out = []
        for d in m.dependencies:
            if d.kind != kind or (transformation and d.via not in reach[direction] and d.via != transformation):
                continue
            t = ts.get(d.via)
            fields = sorted(reach[direction].get(d.via, ())) if transformation else [p.name for p in t.ports] if t else []
            out.append({"kind": kind, "name": d.name, "through": d.via, "fields": fields[:300], "others": used_by(d.name, *other_kinds)})
        return out

    here = "Only mappings stored in CrossSight are searched, each in its newest uploaded version."
    by_name = "Tables are matched by name only. Two tables with the same name in different databases or schemas look like one."
    missing = [t.name for t in m.transformations if not t.defined]
    gone = [f"The export does not contain {', '.join(missing[:10])}, so values can't be followed through them."] if missing else []
    sessions = [d for d in m.dependencies if d.kind == "session"]
    no_session = [] if sessions else ["This export has no session, so connections, parameter files and workflows are not known. Export the workflow to see them."]

    upstream = flow("source", "upstream", "target")
    upstream += [{"kind": "lookup_object", "name": d.name, "through": d.via, "fields": [], "others": used_by(d.name, "target")} for d in m.dependencies
                 if d.kind == "lookup_object" and (not transformation or d.via == transformation or d.via in reach["upstream"])]
    sql = [t.name for t in m.transformations if any(r.kind == "sql" for r in t.rules)]
    hidden = [f"Tables named only in the SQL of {', '.join(sql[:10])} are not listed."] if sql else []

    shared = [{"kind": d.kind, "name": d.name, "through": d.via, "fields": [], "others": used_by(d.name, d.kind)} for d in m.dependencies if d.kind in ("reusable", "mapplet")]
    if transformation:
        ends = [{"kind": "transformation", "name": n, "through": "", "fields": sorted(f)[:300], "others": []} for n, f in reach["downstream"].items() if n in ts and ts[n].kind != "target"]
    else:
        ends = []
    params = [{"kind": p.kind, "name": p.name, "through": ", ".join(p.used_in[:20]) or "nowhere", "fields": [], "others": []} for p in m.parameters]
    params += [{"kind": "parameter_file", "name": d.name, "through": d.via, "fields": [], "others": used_by(d.name, "parameter_file")} for d in m.dependencies if d.kind == "parameter_file"]
    return [
        _report("upstream", "What it depends on: sources and lookups", upstream, [here, by_name, *hidden, *gone]),
        _report("downstream", "What depends on it: targets and the mappings that read them", flow("target", "downstream", "source", "lookup_object"),
                [here, by_name, "Reports, views and other programs that read these tables are not known.", *gone]),
        _report("connections", "Connections", [{"kind": "connection", "name": d.name, "through": d.via, "fields": [], "others": used_by(d.name, "connection")}
                                               for d in m.dependencies if d.kind == "connection"], [*no_session, "What a connection points to is not in an export.", here]),
        _report("parameters", "Parameters", params, [*no_session, "The values, and whether the parameter file defines them, are not known."]),
        _report("transformations", "Shared and connected transformations", ends + shared, [here, *gone]),
        _report("deployment", "What a deployment touches", [{"kind": d.kind, "name": d.name, "through": d.via, "fields": [], "others": used_by(d.name, d.kind)}
                                                            for d in m.dependencies if d.kind in ("session", "workflow")],
                [*no_session, "Sessions and workflows outside this export that run the mapping are not known. Look at its dependencies in the Repository Manager.",
                 "Shared objects in the file reach every mapping that uses them: see the report on transformations."]),
    ]


def unread(db: Session, v: MappingVersion) -> int:
    """Uploaded versions whose model isn't there, so the search misses them."""
    return db.scalar(select(func.count()).select_from(MappingVersion).outerjoin(MappingAnalysis, MappingAnalysis.version_id == MappingVersion.id)
                     .where(MappingVersion.tenant_id == v.tenant_id, MappingVersion.origin == "original", func.coalesce(MappingAnalysis.status, "") != "ready")) or 0
