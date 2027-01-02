"""A platform-neutral view of one mapping: its sources, targets, transformations, their fields
(datatype, precision, scale) and the links between fields. Stored on the incident as JSON."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

STRING_TYPES = {"string", "nstring", "text", "ntext", "char", "nchar", "varchar", "varchar2", "nvarchar",
                "nvarchar2", "nvarchar(max)", "varchar(max)", "clob", "nclob", "long", "character varying"}
NUMERIC_TYPES = {"decimal", "number", "numeric", "number(p,s)", "money", "smallmoney"}
INTEGER_TYPES = {"integer", "int", "small integer", "smallint", "bigint", "tinyint"}
FLOAT_TYPES = {"double", "real", "float", "binary_double", "binary_float", "double precision"}
DATE_TYPES = {"date/time", "date", "datetime", "datetime2", "timestamp", "smalldatetime", "time",
              "timestamp with time zone", "timestamp with local time zone", "timestamp(6)", "timestamp(9)"}


def type_family(datatype: str) -> str:
    """string | decimal | integer | float | datetime | binary | other, from any Informatica
    transformation or native database datatype name."""
    d = (datatype or "").strip().lower()
    base = d.split("(", 1)[0].strip()
    if d in STRING_TYPES or base in STRING_TYPES:
        return "string"
    if d in INTEGER_TYPES or base in INTEGER_TYPES:
        return "integer"
    if d in NUMERIC_TYPES or base in NUMERIC_TYPES:
        return "decimal"
    if d in FLOAT_TYPES or base in FLOAT_TYPES:
        return "float"
    if d in DATE_TYPES or base in DATE_TYPES or base.startswith("timestamp"):
        return "datetime"
    if "binary" in base or base in {"raw", "blob", "varbinary", "image", "bytea", "long raw"}:
        return "binary"
    return "other"


@dataclass
class FieldDef:
    name: str
    datatype: str
    precision: int = 0
    scale: int = 0
    nullable: bool = True
    port_type: str = ""  # INPUT, OUTPUT, INPUT/OUTPUT, VARIABLE, LOOKUP... (transformations only)
    expression: str = ""

    @property
    def family(self) -> str:
        return type_family(self.datatype)

    @property
    def base_type(self) -> str:
        """The datatype name without PowerCenter's "(p,s)" placeholder: "number(p,s)" -> "number"."""
        return self.datatype.replace("(p,s)", "").replace("(P,S)", "").strip()

    def describe(self) -> str:
        if self.family in ("string", "binary"):
            return f"{self.base_type}({self.precision})" if self.precision else self.base_type
        if self.family == "decimal":
            return f"{self.base_type}({self.precision},{self.scale})" if self.precision else self.base_type
        return self.base_type


@dataclass
class InstanceDef:
    name: str  # instance name inside the mapping
    kind: str  # source | target | transformation | mapplet
    type: str  # e.g. "Source Definition", "Expression", "Lookup Procedure", "Custom Transformation"
    definition: str = ""  # name of the reusable source/target/transformation it points to
    database_type: str = ""  # Oracle, Microsoft SQL Server, Flat File... (sources and targets)
    fields: list[FieldDef] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)

    def field(self, name: str) -> FieldDef | None:
        low = name.lower()
        return next((f for f in self.fields if f.name.lower() == low), None)


@dataclass
class ConnectorDef:
    from_instance: str
    from_field: str
    to_instance: str
    to_field: str


@dataclass
class MappingDefinition:
    name: str
    platform: str = "powercenter"
    folder: str = ""
    repository: str = ""
    instances: list[InstanceDef] = field(default_factory=list)
    connectors: list[ConnectorDef] = field(default_factory=list)
    # Session / workflow facts found in the same export (e.g. "Enable high precision": "YES").
    session_attributes: dict[str, str] = field(default_factory=dict)
    # Other mappings found in the export, so the UI can say which one was chosen.
    other_mappings: list[str] = field(default_factory=list)
    # Workflow-level objects in the export (tasks, variables) used by migration checks.
    workflow_objects: list[dict[str, str]] = field(default_factory=list)
    # Facts about the export file itself (size, unusual characters, target load order groups).
    export_facts: dict[str, str] = field(default_factory=dict)

    def instance(self, name: str) -> InstanceDef | None:
        low = name.lower()
        return next((i for i in self.instances if i.name.lower() == low), None)

    def targets(self) -> list[InstanceDef]:
        return [i for i in self.instances if i.kind == "target"]

    def find_target(self, table: str) -> InstanceDef | None:
        """A target instance by table name, ignoring any schema prefix and letter case."""
        t = table.split(".")[-1].strip('"').lower()
        for i in self.targets():
            if t in (i.name.lower(), i.definition.lower()):
                return i
        return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MappingDefinition:
        insts = [
            InstanceDef(**{**i, "fields": [FieldDef(**f) for f in i.get("fields", [])]}) for i in d.get("instances", [])
        ]
        return cls(
            name=d["name"], platform=d.get("platform", "powercenter"), folder=d.get("folder", ""), repository=d.get("repository", ""),
            instances=insts,
            connectors=[ConnectorDef(**c) for c in d.get("connectors", [])],
            session_attributes=d.get("session_attributes", {}), other_mappings=d.get("other_mappings", []),
            workflow_objects=d.get("workflow_objects", []), export_facts=d.get("export_facts", {}),
        )
