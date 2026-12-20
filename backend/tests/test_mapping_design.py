"""Mapping design: PowerCenter export parsing, deterministic datatype / precision / length
findings from the sample logs and the sample export, and what reaches Claude."""

from pathlib import Path

import pytest

from app.analysis import analyzer
from app.analysis.analyzer import validate_evidence
from app.analysis.schema import FieldChange
from app.mapping.design import design_findings
from app.mapping.powercenter_xml import MappingParseError, parse_export
from app.services.incidents import triage

from .feedback_helpers import tablespace_like

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
LOG = (SAMPLES / "powercenter/04_session_value_too_large_for_column.log").read_text()
EXPORT = (SAMPLES / "mappings/m_LOAD_DIM_CUSTOMER.xml").read_bytes()


def test_parse_export():
    md = parse_export(EXPORT, "m_load_dim_customer")
    assert md.name == "m_LOAD_DIM_CUSTOMER" and md.folder == "DW_CUSTOMER"
    tgt = md.find_target("DW.DIM_CUSTOMER")
    assert tgt.database_type == "Oracle"
    assert tgt.field("CUSTOMER_NAME").describe() == "varchar2(40)"
    assert tgt.field("CREDIT_LIMIT").describe() == "number(10,2)"
    assert md.instance("CUSTOMER_SRC").field("CUSTOMER_NAME").describe() == "nvarchar(100)"
    assert md.session_attributes["Enable high precision"] == "NO"
    assert len(md.connectors) == 17
    assert md.instance("EXP_CLEAN_CUSTOMER").field("CUSTOMER_NAME").expression == "LTRIM(RTRIM(IN_CUSTOMER_NAME))"


def test_export_is_untrusted_input():
    with pytest.raises(MappingParseError, match="entities"):
        parse_export(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><POWERMART>&a;</POWERMART>')
    with pytest.raises(MappingParseError, match="POWERMART"):
        parse_export(b"<html/>")
    with pytest.raises(MappingParseError, match="no mapping"):
        parse_export(b"<POWERMART><REPOSITORY><FOLDER NAME='F'/></REPOSITORY></POWERMART>")


def test_findings_from_log_and_definition():
    t = triage(LOG, None)
    found = design_findings(t.evidence, parse_export(EXPORT, "m_LOAD_DIM_CUSTOMER"))
    by = {(f.kind, f.field): f for f in found}

    log = by[("length_too_small", "CUSTOMER_NAME")]
    assert log.id == "D1" and log.basis == "log" and log.evidence_ids == ["E7"]
    assert log.quote.startswith('ORA-12899: value too large for column "DW"."DIM_CUSTOMER"."CUSTOMER_NAME" (actual: 64, maximum: 40)')
    assert log.current == "varchar2(40)"  # filled from the definition
    assert "VARCHAR2(80)" in log.recommended

    link = by[("length_narrowing", "CUSTOMER_NAME")]
    assert link.basis == "mapping_definition" and link.severity == "error"
    assert link.current == "nstring(100) into varchar2(40)"
    assert "explains the log error in D1" in link.reason

    assert by[("precision_narrowing", "CREDIT_LIMIT")].current == "decimal(19,4) into number(10,2)"
    assert by[("implicit_conversion", "SIGNUP_DATE")].current == "string(10) into date"
    assert any(f.kind == "high_precision" and f.basis == "mapping_definition" for f in found)
    assert [f.id for f in found] == [f"D{n}" for n in range(1, len(found) + 1)]


def test_findings_from_iics_sample_without_definition():
    t = triage((SAMPLES / "iics/05_data_quality_rejected_rows.log").read_text(), None)
    found = design_findings(t.evidence, None)
    conv = found[0]
    assert (conv.kind, conv.object, conv.field) == ("invalid_number", "EXP_Clean_Invoice", "INVOICE_AMOUNT")
    assert conv.evidence_ids == ["E5", "E6"]  # both conversion warnings, one finding
    assert "IS_NUMBER" in conv.recommended
    assert any(f.kind == "invalid_number" and f.evidence_ids == ["E7"] for f in found)  # ORA-01722 on insert


def test_samples_without_datatype_errors_have_no_findings():
    for name in ("powercenter/03_session_target_tablespace_full.log", "iics/03_salesforce_authentication_failure.log"):
        t = triage((SAMPLES / name).read_text(), None)
        assert design_findings(t.evidence, None) == [], name


def test_unknown_finding_ids_and_unsupported_basis_are_corrected():
    r = tablespace_like()
    r.mapping_design.applies = True
    r.mapping_design.field_changes = [
        FieldChange.model_validate({
            "object": "DIM_CUSTOMER", "field": "CUSTOMER_NAME", "current": "varchar2(40)", "recommended": "varchar2(80)",
            "change": "widen", "basis": "mapping_definition", "evidence_ids": ["E99"], "finding_ids": ["D1", "D42"],
        })
    ]
    warnings = validate_evidence(r, {"E8"}, finding_ids=set())
    fc = r.mapping_design.field_changes[0]
    assert fc.evidence_ids == [] and fc.finding_ids == [] and fc.basis == "general_knowledge"
    assert any("D42" in w for w in warnings)


@pytest.fixture
def captured(monkeypatch):
    calls = []

    def call(system, user):
        calls.append(user)
        return tablespace_like(), "claude-opus-5-5", 10, 10

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return calls


def test_api_upload_definition_and_prompt(client, captured):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", LOG.encode())}, data={"analyze": "false"})
    iid = r.json()["id"]
    d = client.get(f"/api/incidents/{iid}/mapping-design").json()
    assert d["definition"] is None and d["findings"][0]["kind"] == "length_too_small"

    r = client.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("m.xml", EXPORT)})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["definition"]["name"] == "m_LOAD_DIM_CUSTOMER" and d["definition"]["high_precision"] == "NO"
    assert any(f["kind"] == "length_narrowing" for f in d["findings"])

    client.post(f"/api/incidents/{iid}/analyze")
    prompt = captured[-1]
    assert "<mapping_design_findings>" in prompt and '"kind": "length_too_small"' in prompt
    assert "<mapping_definition>" in prompt and "EXP_CLEAN_CUSTOMER.CUSTOMER_NAME -> DIM_CUSTOMER.CUSTOMER_NAME" in prompt

    assert client.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("x.xml", b"<nope/>")}).status_code == 422
    r = client.delete(f"/api/incidents/{iid}/mapping-definition")
    assert r.json()["definition"] is None
