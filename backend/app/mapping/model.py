"""CrossSight Canonical Mapping Model: one mapping, independent of the platform it came from.

Adapters (app/mapping/adapters/) fill it from a native export. It holds only what the export says.
Secrets are not kept: adapters replace them with `HIDDEN`, and parameter values are left out."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

HIDDEN = "[REDACTED]"

KINDS = ("source", "target", "source_qualifier", "expression", "filter", "lookup", "joiner", "router", "aggregator", "sorter",
         "rank", "union", "sequence", "normalizer", "update_strategy", "transaction_control", "stored_procedure", "java", "sql",
         "hierarchy_parser", "hierarchy_builder", "custom", "mapplet", "other")
# What happens inside these is not in the mapping, so an output may depend on any input.
OPAQUE_KINDS = frozenset({"stored_procedure", "java", "sql", "hierarchy_parser", "hierarchy_builder", "custom", "mapplet", "other"})


@dataclass
class Port:
    name: str
    is_input: bool = False
    is_output: bool = False
    is_variable: bool = False
    datatype: str = ""
    precision: int = 0
    scale: int = 0
    nullable: bool = True
    default: str = ""
    expression: str = ""
    group: str = ""
    role: str = ""  # native direction or use, e.g. "INPUT/OUTPUT/MASTER", "GROUPBY"
    fed_by: list[str] = field(default_factory=list)  # input ports the export itself names as the origin
    line: int = 0


@dataclass
class Rule:
    """A condition or query that decides which rows or values pass: the business logic outside ports."""

    kind: str  # filter | join | lookup | router_group | update_strategy | source_filter | sql
    text: str
    group: str = ""  # the router group, or the property the text was read from
    line: int = 0


@dataclass
class Transformation:
    name: str
    kind: str
    native_type: str
    definition: str = ""  # the object this is an instance of
    defined: bool = True  # False: the export refers to it but does not contain it
    ports: list[Port] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)
    line: int = 0

    def by_name(self) -> dict[str, Port]:
        """Ports by lower-case name. Build it once when looking up many."""
        return {p.name.lower(): p for p in reversed(self.ports)}

    def port(self, name: str) -> Port | None:
        low = name.lower()
        return next((p for p in self.ports if p.name.lower() == low), None)


@dataclass
class Link:
    from_transformation: str
    from_port: str
    to_transformation: str
    to_port: str
    line: int = 0


@dataclass
class Parameter:
    name: str
    kind: str  # mapping | session | service
    declared: bool = False
    datatype: str = ""
    has_default: bool = False  # the value itself is not kept
    used_in: list[str] = field(default_factory=list)


@dataclass
class Dependency:
    kind: str  # source | target | lookup_object | reusable | mapplet | session | workflow | connection | parameter_file
    name: str
    via: str = ""  # the transformation, session or workflow that brings it in


@dataclass
class Mapping:
    name: str
    platform: str
    folder: str = ""
    repository: str = ""
    transformations: list[Transformation] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    parameters: list[Parameter] = field(default_factory=list)
    dependencies: list[Dependency] = field(default_factory=list)
    settings: dict[str, str] = field(default_factory=dict)  # execution settings of its sessions
    not_modelled: dict[str, int] = field(default_factory=dict)  # parts of the export left out of this model

    def transformation(self, name: str) -> Transformation | None:
        return next((t for t in self.transformations if t.name == name), None)


@dataclass
class Finding:
    """One result of a structural check."""

    code: str
    severity: str  # error | warning | info
    message: str
    transformation: str = ""
    port: str = ""
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)
