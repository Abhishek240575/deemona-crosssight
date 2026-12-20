"""PowerCenter to IDMC migration checks on the sample mapping export, and on the sample log of
the migrated mapping failing in IDMC."""

from pathlib import Path

import pytest

from app.analysis import analyzer
from app.analysis.analyzer import validate_evidence
from app.analysis.schema import MigrationChange
from app.mapping.definition import FieldDef, InstanceDef, MappingDefinition
from app.mapping.migration import migration_findings
from app.mapping.powercenter_xml import parse_export
from app.services.incidents import triage

from .feedback_helpers import tablespace_like

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
EXPORT = (SAMPLES / "mappings/m_LOAD_DIM_CUSTOMER.xml").read_bytes()
IDMC_LOG = (SAMPLES / "iics/06_migrated_mapping_operand_not_number.log").read_text()


def by_item(found):
    return {(f.area, f.item): f for f in found}


def test_sample_export_migration_findings():
    found = migration_findings(parse_export(EXPORT, "m_LOAD_DIM_CUSTOMER"))
    items = by_item(found)

    xml = items[("transformation", "XML Parser")]
    assert xml.severity == "blocker" and "Hierarchy Parser" in xml.replacement and xml.reference

    dt = items[("datatype", "UPDATED_AT")]
    assert dt.severity == "blocker" and dt.powercenter == "SQL Server datetime2" and dt.basis == "informatica_docs"

    assert items[("parameter", "$Start.StartTime")].severity == "blocker"
    assert items[("function", "nested functions in an Assignment task")].severity == "blocker"
    assert items[("parameter", "v_AUDIT: $PMSessionRunMode")].severity == "change"
    assert items[("workflow", "Timer")].idmc == "becomes a Wait step"
    assert items[("precision", "Enable high precision")].severity == "check"
    assert ("transformation", "Source Qualifier with SQL override") in items

    # Converted one-to-one, so not flagged.
    assert not any(f.object in ("TC_COMMIT_EVERY_REGION", "SEQ_CUSTOMER_KEY", "EXP_CLEAN_CUSTOMER") and f.area == "transformation"
                   for f in found)
    # nvarchar / nstring are IDMC transformation datatypes too: no datatype finding for CUSTOMER_NAME.
    assert ("datatype", "CUSTOMER_NAME") not in items
    # Blockers first, numbered in order.
    sev = [f.severity for f in found]
    assert sev == sorted(sev, key=["blocker", "change", "check", "info"].index)
    assert [f.id for f in found] == [f"M{n}" for n in range(1, len(found) + 1)]
    assert all(f.basis in ("informatica_docs", "general_knowledge") and f.reference for f in found)


def test_other_incompatibilities():
    md = MappingDefinition(name="m", instances=[
        InstanceDef("SRC", "source", "Source Definition", "SRC", "Informix", [FieldDef("A", "integer", 10)]),
        InstanceDef("TGT", "target", "Target Definition", "TGT", "Oracle", [FieldDef("AMT", "number(p,s)", 38, 0)]),
        InstanceDef("MPLT", "mapplet", "Mapplet", "mplt_x", fields=[FieldDef("AMOUNT", "decimal", 18, 2)]),
        InstanceDef("EXP", "transformation", "Expression", fields=[FieldDef("X", "string", 10, expression="LOOKUP(A, B, C, D) || :SP.GET_RATE(A)")]),
        InstanceDef("LKP", "transformation", "Lookup Procedure", attributes={"Source Type": "Flat File"}),
        InstanceDef("CT", "transformation", "Custom Transformation"),
    ], workflow_objects=[{"kind": "task", "type": "Event-Wait", "name": "ew_FILE"}],
        export_facts={"unit_separator": "yes", "target_load_order_groups": "2", "duplicate_session_names": "s_X (wf_A, wf_B)"})
    items = by_item(migration_findings(md))
    assert items[("connection", "Informix")].severity == "blocker"
    assert "precision 28" in items[("precision", "AMT")].idmc
    assert "string" in items[("datatype", "Mapplet Input/Output fields")].idmc
    assert "AMOUNT decimal(18,2)" in items[("datatype", "Mapplet Input/Output fields")].replacement
    assert ("function", "X: LOOKUP()") in items and ("function", "X: :SP.GET_RATE") in items
    assert items[("transformation", "Flat file Lookup")].severity == "blocker"
    assert items[("transformation", "Custom Transformation")].severity == "blocker"
    assert items[("workflow", "Event-Wait")].basis == "general_knowledge"
    assert ("export", "ASCII 31 (unit separator)") in items
    assert ("workflow", "Target load order") in items
    assert ("workflow", "duplicate session names") in items


def test_idmc_log_of_migrated_mapping():
    t = triage(IDMC_LOG, None)
    found = migration_findings(parse_export(EXPORT, "m_LOAD_DIM_CUSTOMER"), t.evidence, "iics")
    first = found[0]
    assert (first.id, first.basis, first.area, first.evidence_ids) == ("M1", "log", "precision", ["E5"])
    assert "operand cannot be converted to a number" in first.quote
    assert "High Precision" in first.replacement
    # The same log on a PowerCenter run is not a migration signal.
    assert all(f.basis != "log" for f in migration_findings(None, t.evidence, "powercenter"))


def test_unsupported_migration_citations_are_relabelled():
    r = tablespace_like()
    r.migration.applies = True
    r.migration.changes = [MigrationChange.model_validate({
        "object": "X", "item": "Y", "powercenter": "a", "idmc": "b", "change": "c", "basis": "informatica_docs",
        "evidence_ids": [], "finding_ids": ["M9"],
    })]
    warnings = validate_evidence(r, {"E8"}, migration_ids={"M1"})
    assert r.migration.changes[0].finding_ids == [] and r.migration.changes[0].basis == "general_knowledge"
    assert any("M9" in w for w in warnings)


@pytest.fixture
def captured(monkeypatch):
    calls = []

    def call(system, user):
        calls.append(user)
        return tablespace_like(), "claude-opus-5-5", 10, 10

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return calls


def test_api_and_prompt_for_migrated_mapping(client, captured):
    iid = client.post("/api/incidents/upload", files={"file": ("r.log", IDMC_LOG.encode())}, data={"analyze": "false"}).json()["id"]
    d = client.get(f"/api/incidents/{iid}/mapping-design").json()
    assert [f["basis"] for f in d["migration"]] == ["log"]
    d = client.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("m.xml", EXPORT)}).json()
    assert any(f["item"] == "XML Parser" for f in d["migration"])
    client.post(f"/api/incidents/{iid}/analyze")
    prompt = captured[-1]
    assert "<migration_findings>" in prompt and '"item": "XML Parser"' in prompt
