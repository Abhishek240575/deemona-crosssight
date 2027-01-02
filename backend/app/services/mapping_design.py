"""Mapping design for an incident: the uploaded mapping definition plus deterministic findings
from the log and the definition (app/mapping/design.py)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import object_session

from ..mapping.definition import MappingDefinition
from ..mapping.design import DesignFinding, EvidenceLike, design_findings, relevant_fields, target_table
from ..mapping.migration import MigrationFinding, migration_findings
from ..models import Incident, MappingVersion


def definition_of(incident: Incident) -> MappingDefinition | None:
    return MappingDefinition.from_dict(incident.mapping_definition) if incident.mapping_definition else None


def findings_for(incident: Incident, events: Sequence[EvidenceLike]) -> list[DesignFinding]:
    return design_findings(events, definition_of(incident))


def migration_for(incident: Incident, events: Sequence[EvidenceLike]) -> list[MigrationFinding]:
    return migration_findings(definition_of(incident), events, incident.platform)


def prompt_definition(incident: Incident, events: Sequence[EvidenceLike], findings: Sequence[DesignFinding]) -> dict[str, Any] | None:
    md = definition_of(incident)
    if md is None:
        return None
    return {
        "mapping": md.name,
        "folder": md.folder,
        "platform": md.platform,
        "session_attributes": {k: v for k, v in md.session_attributes.items() if k.lower() in (
            "enable high precision", "session_name", "treat source rows as", "commit interval")},
        "links_into_targets": [
            f"{c.from_instance}.{c.from_field} -> {c.to_instance}.{c.to_field}"
            for c in md.connectors if (md.instance(c.to_instance) or None) and md.instance(c.to_instance).kind == "target"
        ][:150],
        "fields": relevant_fields(md, findings, target_table(events)),
    }


def summary(incident: Incident) -> dict[str, Any] | None:
    md = definition_of(incident)
    if md is None:
        return None
    db = object_session(incident)
    version = db.get(MappingVersion, incident.mapping_version_id) if db is not None and incident.mapping_version_id else None
    return {
        "mapping_id": version.asset_id if version else None,
        "version_id": version.id if version else None,
        "version_no": version.version_no if version else None,
        "name": md.name,
        "folder": md.folder,
        "platform": md.platform,
        "filename": incident.mapping_definition_filename,
        "instances": len(md.instances),
        "fields": sum(len(i.fields) for i in md.instances),
        "links": len(md.connectors),
        "other_mappings": md.other_mappings,
        "high_precision": next((v for k, v in md.session_attributes.items() if k.lower() == "enable high precision"), None),
    }
