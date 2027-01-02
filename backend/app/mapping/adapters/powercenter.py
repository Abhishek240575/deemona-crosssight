"""PowerCenter repository export -> canonical mapping model.

Element and attribute names follow PowerCenter's export format. Whatever the export holds that this
adapter does not read is counted in `not_modelled`; it stays in the original file."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..lossless import Document, Element
from ..model import HIDDEN, Dependency, Link, Mapping, Parameter, Port, Rule, Transformation
from ..references import parameters

KIND = {
    "source definition": "source", "target definition": "target", "source qualifier": "source_qualifier",
    "application source qualifier": "source_qualifier", "xml source qualifier": "source_qualifier", "mq source qualifier": "source_qualifier",
    "expression": "expression", "filter": "filter", "lookup procedure": "lookup", "lookup": "lookup", "joiner": "joiner", "router": "router",
    "aggregator": "aggregator", "sorter": "sorter", "rank": "rank", "sequence": "sequence", "sequence generator": "sequence",
    "normalizer": "normalizer", "update strategy": "update_strategy", "transaction control": "transaction_control",
    "stored procedure": "stored_procedure", "external procedure": "stored_procedure", "xml parser": "hierarchy_parser",
    "xml generator": "hierarchy_builder", "mapplet": "mapplet", "custom transformation": "custom",
}
TEMPLATE = {"union transformation": "union", "java transformation": "java", "sql transformation": "sql", "sorter": "sorter"}
RULE = {
    "filter condition": "filter", "join condition": "join", "lookup condition": "lookup", "update strategy expression": "update_strategy",
    "transaction control expression": "transaction_control", "source filter": "source_filter", "lookup source filter": "source_filter",
    "user defined join": "source_filter", "sql query": "sql", "lookup sql override": "sql",
}
_SECRET = re.compile(r"passw|pwd|secret|credential|private.?key|access.?key|api.?key|\btoken\b", re.IGNORECASE)
# Read from the children of a transformation or mapping; anything else is counted as not modelled.
_READ = {"TRANSFORMFIELD", "SOURCEFIELD", "TARGETFIELD", "TABLEATTRIBUTE", "GROUP", "FIELDDEPENDENCY", "TRANSFORMATION", "INSTANCE", "CONNECTOR",
         "MAPPINGVARIABLE"}


class MappingNotFound(ValueError):
    pass


def _int(v: str | None) -> int:
    return int(v) if v and v.strip().lstrip("-").isdigit() else 0


def _properties(el: Element, tag: str = "TABLEATTRIBUTE") -> dict[str, str]:
    """Non-empty properties. The value of anything named like a secret is not kept."""
    out = {}
    for a in (c.attrs() for c in el.find(tag)):
        if a.get("VALUE", "") != "":
            out[a.get("NAME", "")] = HIDDEN if _SECRET.search(a.get("NAME", "")) and not a["VALUE"].startswith("$") else a["VALUE"]
    return out


def _port(el: Element) -> Port:
    a = el.attrs()
    role = a.get("PORTTYPE", "").upper()
    parts = {p.strip() for p in role.split("/")}
    variable = "LOCAL VARIABLE" in parts or "VARIABLE" in parts
    extra = [a[k].upper() for k in ("EXPRESSIONTYPE",) if a.get(k, "GENERAL").upper() != "GENERAL"]
    if a.get("ISSORTKEY", "").upper() == "YES":
        extra.append(f"SORT KEY {a.get('SORTDIRECTION', '')}".strip())
    return Port(
        name=a.get("NAME", ""), is_input="INPUT" in parts, is_output="OUTPUT" in parts, is_variable=variable,
        datatype=a.get("DATATYPE", ""), precision=_int(a.get("PRECISION")), scale=_int(a.get("SCALE")),
        nullable=a.get("NULLABLE", "NULL").upper() != "NOTNULL", default=a.get("DEFAULTVALUE", ""), expression=a.get("EXPRESSION", ""),
        group=a.get("GROUP", ""), role=" ".join([role, *extra]).strip(), fed_by=[a["REF_FIELD"]] if a.get("REF_FIELD") else [], line=el.line,
    )


def _object_ports(el: Element | None, tag: str, *, source: bool) -> list[Port]:
    out = [_port(f) for f in el.find(tag)] if el else []
    for p, f in zip(out, el.find(tag) if el else [], strict=True):
        p.is_output, p.is_input = source, not source
        key = f.attrs().get("KEYTYPE", "NOT A KEY")
        p.role = "" if key == "NOT A KEY" else key
    return out


def _fill(t: Transformation, el: Element) -> None:
    """Ports, groups, rules and properties of a transformation definition."""
    t.ports = [_port(f) for f in el.find("TRANSFORMFIELD")]
    ports = t.by_name()
    for a in (g.attrs() for g in el.find("FIELDDEPENDENCY")):
        if (p := ports.get(a.get("OUTPUTFIELD", "").lower())) is not None and a.get("INPUTFIELD"):
            p.fed_by.append(a["INPUTFIELD"])
    for g in el.find("GROUP"):
        a = g.attrs()
        t.groups.append(a.get("NAME", ""))
        if a.get("EXPRESSION"):
            t.rules.append(Rule("router_group", a["EXPRESSION"], a.get("NAME", ""), g.line))
    _apply(t, el)


def _apply(t: Transformation, el: Element) -> None:
    """Properties set on a definition, or overridden on its instance."""
    props = _properties(el)
    lines = {a.attrs().get("NAME", ""): a.line for a in el.find("TABLEATTRIBUTE")}
    for name, value in props.items():
        if kind := RULE.get(name.lower()):
            t.rules = [r for r in t.rules if (r.kind, r.group) != (kind, name)]
            t.rules.append(Rule(kind, value, name, lines[name]))
        else:
            t.properties[name] = value


class PowerCenterAdapter:
    """One export, read once; `mapping()` gives the model of each mapping in it."""

    platform = "powercenter"

    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self.folders = [(r.attrs().get("NAME", ""), f.attrs().get("NAME", ""), f) for r in doc.root.find("REPOSITORY") for f in r.find("FOLDER")]
        self._objects: dict[tuple[str, str], list[tuple[str, Element]]] = defaultdict(list)
        for _, folder, f in self.folders:
            for c in f.children:
                if c.tag in ("SOURCE", "TARGET", "TRANSFORMATION", "MAPPLET", "SHORTCUT"):
                    self._objects[c.tag, c.attrs().get("NAME", "")].append((folder, c))

    def _find(self, tag: str, name: str, folder: str, dbd: str | None = None) -> Element | None:
        """An object by name: in the mapping's folder first, then through a shortcut, then anywhere in
        the file when only one object fits."""
        found = self._objects.get((tag, name), [])
        if dbd:
            found = [f for f in found if f[1].attrs().get("DBDNAME", dbd) == dbd]
        here = [e for f, e in found if f == folder]
        if here:
            return here[0]
        for f, s in self._objects.get(("SHORTCUT", name), []):
            a = s.attrs()
            if f == folder and a.get("REFOBJECTNAME"):
                away = [e for g, e in self._objects.get((tag, a["REFOBJECTNAME"]), []) if g == a.get("FOLDERNAME", g)]
                return away[0] if len(away) == 1 else None
        return found[0][1] if len(found) == 1 else None

    def element(self, repository: str, folder: str, name: str) -> Element:
        """Where the mapping is in the file."""
        el = next((m for r, f, fe in self.folders if (r, f) == (repository, folder) for m in fe.find("MAPPING") if m.attrs().get("NAME", "") == name), None)
        if el is None:
            raise MappingNotFound(f"The export has no mapping {name} in folder {folder}.")
        return el

    def mapping(self, repository: str, folder: str, name: str) -> Mapping:
        el = self.element(repository, folder, name)
        folder_el = next(fe for r, f, fe in self.folders if (r, f) == (repository, folder) and el in fe.children)
        m = Mapping(name=name, platform=self.platform, folder=folder, repository=repository)
        left_out: Counter[str] = Counter(c.tag for c in el.children if c.tag not in _READ)
        local = {t.attrs().get("NAME", ""): t for t in el.find("TRANSFORMATION")}

        for inst in el.find("INSTANCE"):
            a = inst.attrs()
            ref = a.get("TRANSFORMATION_NAME") or a.get("NAME", "")
            native = a.get("TRANSFORMATION_TYPE", "")
            t = Transformation(name=a.get("NAME", ""), kind=KIND.get(native.lower(), "other"), native_type=native, definition=ref, line=inst.line)
            m.transformations.append(t)
            if t.kind in ("source", "target"):
                tag = t.kind.upper()
                d = self._find(tag, ref, folder, a.get("DBDNAME") if t.kind == "source" else None)
                t.ports = _object_ports(d, f"{tag}FIELD", source=t.kind == "source")
                if d is not None:
                    da = d.attrs()
                    t.line = d.line
                    t.properties.update({k: da[n] for k, n in (("Database type", "DATABASETYPE"), ("Owner", "OWNERNAME")) if da.get(n)})
                m.dependencies.append(Dependency(t.kind, ref, t.name))
            elif t.kind == "mapplet":
                d = self._find("MAPPLET", ref, folder)
                for inner in d.find("TRANSFORMATION") if d else []:
                    kind = inner.attrs().get("TYPE", "")
                    if kind in ("Input Transformation", "Output Transformation"):
                        # Seen from outside, what a mapplet's Input transformation puts out is an input.
                        for p in (_port(f) for f in inner.find("TRANSFORMFIELD")):
                            p.is_input, p.is_output, p.expression, p.group = kind.startswith("Input"), kind.startswith("Output"), "", inner.attrs().get("NAME", "")
                            t.ports.append(p)
                m.dependencies.append(Dependency("mapplet", ref, t.name))
            else:
                d = local.get(ref)
                if d is None:
                    d = self._find("TRANSFORMATION", ref, folder)
                    m.dependencies.append(Dependency("reusable", ref, t.name))
                if d is not None:
                    if t.kind == "custom":
                        t.kind = TEMPLATE.get(d.attrs().get("TEMPLATENAME", "").lower(), "custom")
                        t.native_type = d.attrs().get("TEMPLATENAME") or native
                    t.line = d.line
                    _fill(t, d)
                    left_out.update(c.tag for c in d.children if c.tag not in _READ or c.tag == "SOURCEFIELD")
            t.defined = d is not None
            _apply(t, inst)
            left_out.update(c.tag for c in inst.children if c.tag not in _READ)
            if t.kind == "lookup" and (table := next((v for k, v in t.properties.items() if k.lower() == "lookup table name"), "")):
                m.dependencies.append(Dependency("lookup_object", table, t.name))

        for c in el.find("CONNECTOR"):
            a = c.attrs()
            m.links.append(Link(a.get("FROMINSTANCE", ""), a.get("FROMFIELD", ""), a.get("TOINSTANCE", ""), a.get("TOFIELD", ""), c.line))

        params: dict[str, Parameter] = {}
        for a in (v.attrs() for v in el.find("MAPPINGVARIABLE")):
            params[a.get("NAME", "").lower()] = Parameter(a.get("NAME", ""), "mapping", True, a.get("DATATYPE", ""), a.get("DEFAULTVALUE", "") != "")
        self._sessions(m, folder_el)
        for t in m.transformations:
            for where, text in [(f"{t.name}.{p.name}", p.expression) for p in t.ports] + [(t.name, r.text) for r in t.rules] + \
                    [(t.name, v) for v in t.properties.values()]:
                self._use(params, where, text)
        for k, v in m.settings.items():
            self._use(params, k, v)
        m.parameters = sorted(params.values(), key=lambda p: (p.kind, p.name))
        m.dependencies = [Dependency(*k) for k in dict.fromkeys((d.kind, d.name, d.via) for d in m.dependencies) if k[1]]
        m.not_modelled = dict(sorted(left_out.items()))
        return m

    @staticmethod
    def _use(params: dict[str, Parameter], where: str, text: str) -> None:
        for n in parameters(text):
            p = params.setdefault(n.lower(), Parameter(n, "mapping" if n.startswith("$$") else "service" if n.startswith("$PM") else "session"))
            if where not in p.used_in:
                p.used_in.append(where)

    def _sessions(self, m: Mapping, folder: Element) -> None:
        """Sessions that run the mapping: their settings, connections, parameter file and workflow."""
        found = [(s, "") for s in folder.find("SESSION")]
        for wf in folder.find("WORKFLOW"):
            wname = wf.attrs().get("NAME", "")
            tasks = {t.attrs().get("TASKNAME", "") for t in wf.find("TASKINSTANCE")}
            found += [(s, wname) for s in wf.find("SESSION")]
            m.dependencies += [Dependency("workflow", wname, s.attrs().get("NAME", "")) for s in folder.find("SESSION")
                               if s.attrs().get("MAPPINGNAME") == m.name and s.attrs().get("NAME") in tasks]
        for s, workflow in found:
            a = s.attrs()
            if a.get("MAPPINGNAME") != m.name:
                continue
            session = a.get("NAME", "")
            m.dependencies.append(Dependency("session", session, workflow))
            if workflow:
                m.dependencies.append(Dependency("workflow", workflow, session))
            for k, v in _properties(s, "ATTRIBUTE").items():
                m.settings[f"{session}: {k}"] = v
                if k.lower() == "parameter filename":
                    m.dependencies.append(Dependency("parameter_file", v, session))
            # Settings of one source, target or transformation, such as the reject file directory.
            for part in s.find("SESSIONEXTENSION") + s.find("SESSTRANSFORMATIONINST"):
                for k, v in _properties(part, "ATTRIBUTE").items():
                    m.settings[f"{session} / {part.attrs().get('SINSTANCENAME', '')}: {k}"] = v
            for c in (c.attrs() for c in s.iter() if c.tag == "CONNECTIONREFERENCE"):
                m.dependencies.append(Dependency("connection", c.get("CONNECTIONNAME") or c.get("VARIABLE", ""), session))
