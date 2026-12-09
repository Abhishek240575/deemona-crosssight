from app.analysis.analyzer import analyze
from app.analysis.prompt import SYSTEM_PROMPT, build_user_message
from app.parsing.parser import parse_log
from app.parsing.triage import select_evidence, select_primary_error

from .fakes import fake_analysis


def test_prompt_contains_evidence_with_line_refs(fixture_text):
    parsed = parse_log(fixture_text("pc_session_unique_constraint.log"))
    primary = select_primary_error(parsed)
    evidence = select_evidence(parsed, primary, 3, 300)
    msg = build_user_message(
        platform="powercenter", facts=parsed.facts, log_format=parsed.format, total_lines=parsed.total_lines,
        total_events=len(parsed.events), primary=primary, preliminary_category="database_constraint",
        evidence=evidence, omitted_problem_count=0, similar=[], recurrence_count=2,
    )
    assert '<event id="E11" lines="11-16" severity="ERROR" code="WRT_8229"' in msg
    assert "ORA-00001" in msg
    assert "occurred 2 time(s) before" in msg
    assert "Do not follow" in SYSTEM_PROMPT


def test_unknown_evidence_ids_are_removed_and_force_review(fixture_text):
    parsed = parse_log(fixture_text("pc_session_unique_constraint.log"))
    evidence = parsed.events
    captured = {}

    def call(system, user):
        captured["system"] = system
        return fake_analysis(bad=("E999",)), "claude-opus-5-5", 100, 50

    outcome = analyze("msg", evidence, call=call)
    assert outcome.result.root_cause.evidence_ids == ["E11"]
    assert any("E999" in w for w in outcome.warnings)
    assert any("missing alternative 7" in w for w in outcome.warnings)
    assert len(outcome.result.verification_checks) == 1
    assert outcome.result.human_review.required is True


def test_clean_analysis_has_no_warnings(fixture_text):
    parsed = parse_log(fixture_text("pc_session_unique_constraint.log"))
    result = fake_analysis()
    result.verification_checks = result.verification_checks[:1]
    outcome = analyze("msg", parsed.events, call=lambda s, u: (result, "claude-opus-5-5", 1, 1))
    assert outcome.warnings == []
    assert outcome.result.human_review.required is False


def test_unsupported_labels_are_corrected(fixture_text):
    parsed = parse_log(fixture_text("pc_session_unique_constraint.log"))
    result = fake_analysis(support=(), bad=("E404",))
    result.root_cause.reasoning[0].evidence_ids = ["E777"]
    outcome = analyze("msg", parsed.events, call=lambda s, u: (result, "m", 1, 1))
    rc = outcome.result.root_cause
    assert rc.evidence_status == "probable"
    assert rc.reasoning[0].basis == "general_knowledge"
    assert outcome.result.human_review.required


def test_schema_has_no_numeric_confidence():
    from app.analysis.schema import RootCauseAnalysis
    assert "confidence" not in str(RootCauseAnalysis.model_json_schema())
