"""A report is a list of sections; each section has paragraphs, key figures and tables.
Builders produce this structure from the database; renderers turn it into PDF, CSV or JSON."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Table:
    columns: list[str]
    rows: list[list[Any]]
    title: str = ""
    empty: str = "None in this period."


@dataclass
class Section:
    heading: str
    paragraphs: list[str] = field(default_factory=list)
    figures: list[tuple[str, str]] = field(default_factory=list)  # (label, value)
    tables: list[Table] = field(default_factory=list)
    notice: str = ""  # shown highlighted, e.g. "not measured yet"


@dataclass
class Report:
    type: str
    title: str
    subtitle: str
    tenant: str
    generated_at: datetime
    generated_by: str
    period: str
    sections: list[Section]
    data_notes: list[str] = field(default_factory=list)
    filename_stem: str = "report"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat()
        return d
