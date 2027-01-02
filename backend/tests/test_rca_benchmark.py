"""CROSSSIGHT_IDMC_RCA_REPAIR_BENCHMARK_001: the four initial incidents, CS-001 to CS-004.

The logs in samples/benchmark are synthetic. Two things are measured for each incident: what
CrossSight says on its own, without Claude, and that an analysis which claims too much is cut back
to what the log supports. They do not measure the quality of a real Claude answer."""

from pathlib import Path

import pytest

from app.analysis import analyzer
from app.analysis.analyzer import analyze
from app.analysis.schema import RootCauseAnalysis
from app.analysis.signatures import extracted_entities, match_signatures
from app.parsing.parser import parse_log
from app.parsing.triage import fingerprint, preliminary_category, select_primary_error

BENCH = Path(__file__).resolve().parents[2] / "samples" / "benchmark"
CS1, CS2, CS3, CS4 = (next(BENCH.glob(f"CS-00{n}_*")).read_text() for n in (1, 2, 3, 4))


def analysis(primary: dict, statement: str, status: str = "confirmed", **over) -> RootCauseAnalysis:
    ids = primary["evidence_ids"]
    return RootCauseAnalysis.model_validate({
        "summary": "s", "severity": "high", "severity_rationale": "r", "category": "configuration_or_parameter",
        "primary_error": primary, "consequences": [],
        "root_cause": {"statement": statement, "evidence_status": status, "evidence_ids": ids,
                       "reasoning": [{"statement": "x", "basis": "log", "evidence_ids": ids}]},
        "alternatives": [], "verification_checks": [], "remediation": [], "prevention": [], "missing_information": [],
        "similar_incident_notes": "", "human_review": {"required": False, "reasons": []}, **over})


def run(log: str, result: RootCauseAnalysis):
    p = parse_log(log)
    return analyze("m", p.events, call=lambda s, u: (result, "m", 1, 1), signatures=match_signatures(p.events),
                   preliminary_category=preliminary_category(p, select_primary_error(p)))


# --- CS-001 and CS-002 ---------------------------------------------------------------------------

def test_cs001_evidence_and_gaps_without_claude():
    p = parse_log(CS1)
    (s,) = match_signatures(p.events)
    said = " ".join(o["statement"] for o in s.observations)
    assert "writer failed to initialise" in said  # writer initialisation failure
    assert "reject file could not be opened: DBConnection_Target_output1.bad" in said
    assert "error number in the message is 2" in said
    assert any("full path" in g and "DBConnection_Target_output1.bad" in g for g in s.not_established)  # incomplete path
    assert s.max_status == "possible"  # root cause stays unconfirmed
    assert any("session log" in c.check for c in s.checks)
    assert s.repair == "runtime_configuration_correction"  # no mapping change
    ids = {e.evidence_id for e in p.events if e.kind != "note"}
    assert all(o["evidence_ids"] and set(o["evidence_ids"]) <= ids for o in s.observations)  # traceability


def test_cs001_comments_in_the_file_are_not_evidence():
    p = parse_log(CS1)
    assert p.facts["source_type"] == "screenshot_transcription"
    assert p.facts["unverified_fields"] == "SECURE_AGENT" and "secure_agent" not in p.facts
    notes = [e for e in p.events if e.kind == "note"]
    assert any("lacks write permission" in e.message for e in notes)
    lacks = next(e.evidence_id for e in notes if "lacks" in e.message)
    primary = select_primary_error(p).evidence_id
    out = run(CS1, analysis({"code": "WRT_8004", "message": "WRT_8004 Writer initialization failed", "evidence_ids": [primary]},
                            "The Secure Agent account has no permission on the directory.", category="permission",
                            observations=[{"statement": "The agent lacks write permission.", "evidence_ids": [lacks]}]))
    r = out.result
    assert r.observations == []  # it rested on a comment
    assert r.category != "permission" and r.root_cause.evidence_status == "possible"
    assert r.human_review.required


def test_cs001_overclaiming_analysis_is_cut_back():
    primary = select_primary_error(parse_log(CS1)).evidence_id
    out = run(CS1, analysis(
        {"code": "WRT_8004", "message": "WRT_8004 Writer initialization failed", "evidence_ids": [primary]},
        "The directory /opt/infa/badfiles/out does not exist.",
        observations=[{"statement": "The directory is probably missing.", "evidence_ids": [primary]},
                      {"statement": "The reject file could not be opened.", "evidence_ids": [primary]}],
        mapping_repair={"type": "mapping_reconstruction", "rationale": "Rebuild it", "evidence_ids": [primary]}))
    r = out.result
    assert r.root_cause.evidence_status == "possible"
    assert [o.statement for o in r.observations] == ["The reject file could not be opened."]
    assert any(s.statement == "The directory is probably missing." and s.basis == "general_knowledge" for s in r.root_cause.reasoning)
    assert r.mapping_repair.type == "runtime_configuration_correction"
    assert any("/opt/infa/badfiles/out" in w and "not in the log" in w for w in out.warnings)


def test_cs002_same_category_own_path_and_not_the_same_failure():
    p1, p2 = parse_log(CS1), parse_log(CS2)
    assert preliminary_category(p1, select_primary_error(p1)) == preliminary_category(p2, select_primary_error(p2))
    assert extracted_entities(p2.events)["files"] == ["asf_curr_history_stg1.bad"]
    f1, f2 = (fingerprint("iics", select_primary_error(p)) for p in (p1, p2))
    assert f1.key != f2.key


def test_cs001_cs002_are_correlated_without_sharing_a_cause(client):
    a, b = (client.post("/api/incidents/paste", json={"text": t, "analyze": False}).json()["id"] for t in (CS1, CS2))
    r = client.post(f"/api/incidents/{a}/resolution", json={
        "confirmed_root_cause": "The reject directory was deleted in a clean-up.", "cause_verified": True, "cause_match": "correct",
        "applied_solution": "Created the directory again.", "solution_match": "as_recommended", "outcome": "worked",
        "outcome_evidence": "Rerun finished."})
    assert r.status_code == 201, r.text
    view = client.get(f"/api/incidents/{b}/rca").json()
    (rel,) = view["related"]
    assert rel["incident_id"] == a and not rel["exact_match"] and "may be different" in rel["note"]
    assert rel["confirmed_root_cause"].startswith("The reject directory was deleted")
    assert view["inference"]["state"] == "possible"  # A's verified cause says nothing about B
    assert view["validation"]["required"] and view["fix"]["state"] == "recommended"


# --- CS-003 --------------------------------------------------------------------------------------

def test_cs003_missing_dependency_repair_and_checklist():
    (s,) = match_signatures(parse_log(CS3).events)
    assert s.key == "parameter_file_missing" and "sap_hr_parameters.prm was not found" in s.observations[0]["statement"]
    assert s.repair == "parameter_correction" and s.recommendations and len(s.checklist) >= 4
    assert any("$$HR_EXTRACT_DATE" in m and "does not supply or guess" in m for m in s.missing)
    assert any("Why the file was not there" in g for g in s.not_established)


def test_cs003_invented_parameter_value_is_flagged():
    fix = {"step": "Create the file with $$HR_EXTRACT_DATE=2026-12-27 and rerun.", "risk": "medium", "requires_approval": True}
    out = run(CS3, analysis({"code": "VAR_27085", "message": "Parameter file [sap_hr_parameters.prm] not found", "evidence_ids": ["E3"]},
                            "sap_hr_parameters.prm was not found.", remediation=[fix]))
    assert any("2026-12-27" in w and "does not show" in w for w in out.warnings) and out.result.human_review.required
    assert out.result.root_cause.evidence_status == "confirmed"  # the log does say the file was not found
    fix["step"] = "Set $$HR_EXTRACT_DATE=<approved value> in the file."
    ok = run(CS3, analysis({"code": "VAR_27085", "message": "Parameter file [sap_hr_parameters.prm] not found", "evidence_ids": ["E3"]},
                           "sap_hr_parameters.prm was not found.", remediation=[fix]))
    assert ok.warnings == []


# --- CS-004 --------------------------------------------------------------------------------------

EXPR = "TO_DATE($$NewSourcePullUTCDate, 'YYYY-MM-DD HH24:MI:SS')"


def test_cs004_conversion_expression_and_value_request():
    p = parse_log(CS4)
    (s,) = match_signatures(p.events)
    assert s.key == "expression_conversion" and "converted to a date" in s.observations[0]["statement"]
    assert extracted_entities(p.events)["expressions"] == [EXPR]
    assert "The value $$NewSourcePullUTCDate had in this run." in s.missing
    assert s.hold_fix_until_validated and "TO_DATE" not in " ".join(s.recommendations)


def test_cs004_expression_fix_waits_for_the_value():
    out = run(CS4, analysis({"code": "TE_7002", "message": "Transformation stopped due to a fatal error in the mapping", "evidence_ids": ["E3"]},
                            "The date string does not match the format.", category="transformation_logic",
                            remediation=[{"step": "Change it to TO_DATE(SUBSTR($$NewSourcePullUTCDate,1,10),'YYYY-MM-DD').",
                                          "risk": "low", "requires_approval": True}]))
    assert out.result.remediation[0].after_validation
    assert out.result.root_cause.evidence_status == "probable"


def test_cs004_fix_on_hold_until_the_value_is_recorded(client):
    iid = client.post("/api/incidents/paste", json={"text": CS4, "analyze": False}).json()["id"]
    assert client.get(f"/api/incidents/{iid}/rca").json()["fix"]["on_hold"]
    r = client.post(f"/api/incidents/{iid}/validations", json={"check_key": "expression.effective_value", "outcome": "confirmed",
                                                                "finding": "2026-12-27T23:59:59Z"})
    assert r.status_code == 201 and not r.json()["fix"]["on_hold"]
    assert r.json()["inference"]["state"] == "probable"  # collecting a value confirms nothing by itself


# --- all four ------------------------------------------------------------------------------------

@pytest.mark.parametrize("log", [CS1, CS2, CS3, CS4])
def test_prompt_carries_the_rules(client, monkeypatch, log):
    seen = []

    def call(system, user):
        seen.append(user)
        raise analyzer.AnalysisError("stop")

    monkeypatch.setattr(analyzer, "_claude_call", call)
    client.post("/api/incidents/paste", json={"text": log})
    assert "<deterministic_findings>" in seen[0] and "max_evidence_status" in seen[0]
    if log in (CS1, CS2):
        assert 'kind="note"' in seen[0] and 'kind="transcribed"' in seen[0]
