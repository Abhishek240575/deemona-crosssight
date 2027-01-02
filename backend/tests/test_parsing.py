from pathlib import Path

import pytest

from app.parsing.base import Platform, Severity
from app.parsing.parser import extract_external_codes, parse_log
from app.parsing.triage import (
    fingerprint,
    normalize_message,
    preliminary_category,
    select_evidence,
    select_primary_error,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_powercenter_session_log_layout_and_facts():
    parsed = parse_log(load("pc_session_unique_constraint.log"))
    assert parsed.platform is Platform.POWERCENTER
    assert parsed.format == "pc_session"
    assert parsed.unparsed_lines == 0
    assert parsed.facts["session"] == "s_m_LOAD_DIM_CUSTOMER"
    assert parsed.facts["workflow"] == "wf_DAILY_CUSTOMER_LOAD"
    assert parsed.facts["folder"] == "DW_CUSTOMER"
    assert parsed.facts["repository"] == "REP_DW_PROD"
    assert parsed.facts["run_id"] == "48213"
    assert parsed.facts["mapping"] == "m_LOAD_DIM_CUSTOMER"
    assert parsed.facts["run_status"] == "failed"


def test_continuation_lines_attach_to_record_with_line_range():
    parsed = parse_log(load("pc_session_unique_constraint.log"))
    wrt = next(e for e in parsed.events if e.code == "WRT_8229")
    assert wrt.line_start == 11
    assert wrt.line_end == 16
    assert "ORA-00001" in wrt.message
    assert wrt.external_codes == ["ORA-00001"]
    assert wrt.severity is Severity.ERROR


def test_primary_error_prefers_specific_database_error_over_summaries():
    parsed = parse_log(load("pc_session_unique_constraint.log"))
    primary = select_primary_error(parsed)
    assert primary is not None and primary.code == "WRT_8229"
    assert preliminary_category(parsed, primary) == "database_constraint"


def test_workflow_log_layout():
    parsed = parse_log(load("pc_workflow.log"))
    assert parsed.format == "pc_workflow"
    assert parsed.facts["workflow"] == "wf_DAILY_CUSTOMER_LOAD"
    assert parsed.facts["folder"] == "DW_CUSTOMER"
    assert parsed.facts["run_status"] == "failed"
    assert len(parsed.problems) == 3


def test_iics_log_detection_and_primary_error():
    parsed = parse_log(load("iics_connection_error.log"))
    assert parsed.platform is Platform.IICS
    assert parsed.format == "iics_session"
    assert parsed.facts["secure_agent"] == "sa-prod-ap-02"
    primary = select_primary_error(parsed)
    assert primary is not None and primary.code == "CMN_1022"
    assert primary.line_start == 5 and primary.line_end == 12
    assert "SQLSTATE-HYT00" in primary.external_codes
    assert preliminary_category(parsed, primary) == "database_connectivity"


def test_log_viewer_export_layout():
    parsed = parse_log(load("pc_export.log"))
    assert parsed.format == "pc_export"
    primary = select_primary_error(parsed)
    assert primary is not None and primary.external_codes == ["ORA-00942"]
    assert preliminary_category(parsed, primary) == "schema_mismatch"


def test_evidence_ids_are_sequential_and_unique():
    parsed = parse_log(load("pc_session_unique_constraint.log"))
    ids = [e.evidence_id for e in parsed.events]
    assert ids == [f"E{i}" for i in range(1, len(ids) + 1)]


def test_fingerprint_stable_across_runs_but_sensitive_to_object():
    run1 = load("pc_session_unique_constraint.log")
    run2 = run1.replace("02:15:01", "03:47:19").replace("48213", "48299")
    other_table = run1.replace("PK_DIM_CUSTOMER", "PK_DIM_PRODUCT")
    fps = []
    for text in (run1, run2, other_table):
        parsed = parse_log(text)
        fps.append(fingerprint(parsed.platform.value, select_primary_error(parsed)))
    assert fps[0].key == fps[1].key
    assert fps[0].key != fps[2].key


def test_normalize_strips_volatile_values():
    a = normalize_message("Row [1234] rejected at 2024-03-15 02:15:01 value 'ABC' file /data/in/cust_20240315.csv")
    b = normalize_message("Row [99] rejected at 2024-04-01 11:00:00 value 'XYZ' file /data/in/cust_20240401.csv")
    assert a == b


def test_external_codes():
    text = "ORA-12541: TNS:no listener; Msg 2627, Level 14; SQL0803N; SQLSTATE=23505; java.sql.SQLException"
    assert extract_external_codes(text) == [
        "ORA-12541", "MSSQL-2627", "DB2-SQL0803N", "SQLSTATE-23505", "java.sql.SQLException",
    ]


def test_evidence_selection_respects_limit_and_keeps_primary():
    lines = [f"2024-03-15 02:14:{i % 60:02d} : INFO : (1 | M) : (IS | X) : n : TM_6000 : info {i}" for i in range(500)]
    lines += [f"2024-03-15 02:15:{i % 60:02d} : ERROR : (1 | W) : (IS | X) : n : WRT_8000 : failure {i}" for i in range(400)]
    parsed = parse_log("\n".join(lines))
    primary = select_primary_error(parsed)
    chosen = select_evidence(parsed, primary, context=3, limit=50)
    assert len(chosen) <= 51
    assert primary in chosen


def test_unrecognised_text_falls_back_to_plain_lines():
    parsed = parse_log("Mapping task failed\nFATAL ERROR : An unexpected condition occurred\nsome context\n")
    assert parsed.format == "plain_text"
    assert [e.severity for e in parsed.events] == [Severity.ERROR, Severity.ERROR, Severity.INFO]
    assert parsed.events[1].line_start == 2


def test_settings_normalise_hosting_urls(monkeypatch):
    from app.config import Settings

    s = Settings(database_url="postgresql://u:p@h:5432/db", cors_origins="crosssight-web.onrender.com, http://localhost:3000")
    assert s.database_url == "postgresql+psycopg://u:p@h:5432/db"
    assert s.cors_origins == "https://crosssight-web.onrender.com,http://localhost:3000"
    assert Settings(database_url="postgres://u@h/db").database_url == "postgresql+psycopg://u@h/db"


def test_idmc_agent_layout_skips_comments_and_reads_facts():
    parsed = parse_log(load("idmc_agent_connect_timeout.log"))
    assert parsed.format == "generic_ts_level"
    assert parsed.platform is Platform.IICS
    assert parsed.comment_lines == 2
    assert all(not e.message.startswith("#") for e in parsed.events)
    assert parsed.events[0].line_start == 3
    f = parsed.facts
    assert f["task"] == "MT_LOAD_CUSTOMER_DIM"
    assert f["mapping"] == "m_LOAD_CUSTOMER_DIM"
    assert f["runtime_environment"] == "IDMC_RUNTIME_PROD_01"
    assert f["secure_agent"] == "IDMC_SECURE_AGENT_01"
    assert f["run_id"] == "88213"
    assert (f["rows_read"], f["rows_written"], f["rows_rejected"]) == ("0", "0", "0")
    assert f["run_status"] == "failed"
    primary = select_primary_error(parsed)
    assert primary.external_codes == ["ORA-12170"] and primary.line_start == 9
    assert primary.thread == "OracleConnector"
    assert preliminary_category(parsed, primary) == "database_connectivity"


def test_comment_lines_ignored_in_plain_text_fallback():
    parsed = parse_log("# ERROR this is only a comment\nJob failed: ORA-12541\n")
    assert len(parsed.events) == 1 and parsed.events[0].line_start == 2


# --- what exactly failed ---------------------------------------------------------------------------

TE_7002 = ("2026-12-20 02:15:01.512 <TASK_1-TRANSF_1_1_1> SEVERE: [TE_7002] Transformation stopped due to a fatal error in the "
           "mapping. The expression [TO_DATE(REPLACE($$LastRun, '[', ''), 'YYYY-MM-DD')] contains the following errors [<<Expression Error>> "
           "[TO_DATE]: invalid string for converting to Date] in transformation [exp_src] port [NewSourcePullUTCDate].")


@pytest.mark.parametrize("line, expected", [
    (TE_7002.replace("'['", "'x'"), {"failed_transformation": "exp_src", "failed_port": "NewSourcePullUTCDate",
                                      "failed_expression": "TO_DATE(REPLACE($$LastRun, 'x', ''), 'YYYY-MM-DD')"}),
    ("2026-12-20 02:15:01 <T-WRITER_1_*_1> SEVERE: [WRT_8004] Writer initialization failed [Error opening session bad file "
     "[DBConnection_Target_output1.bad]]. Writer terminating.", {"reject_file": "DBConnection_Target_output1.bad"}),
    ("2026-12-20 02:15:01 <T-MAPPING> SEVERE: [VAR_27085] Parameter file [/infa/params/sap_hr_parameters.prm] not found.",
     {"parameter_file": "/infa/params/sap_hr_parameters.prm"}),
    ("2026-12-20 02:15:01 <T-MAPPING> INFO: Using parameter file [/infa/a.prm] in transformation [exp_ok].", {}),
])
def test_failure_facts(line, expected):
    facts = parse_log(line).facts
    keys = {"failed_transformation", "failed_port", "failed_expression", "parameter_file", "reject_file"}
    assert {k: v for k, v in facts.items() if k in keys} == expected


def test_cut_off_expression_is_not_reported():
    line = "2026-12-20 02:15:01 <T-X> SEVERE: [TE_7002] The expression [ROUND(A * 1.1, 2"
    assert "failed_expression" not in parse_log(line).facts


def test_error_wins_over_an_earlier_warning():
    text = ("2026-12-20 02:15:00 <T-X> WARNING: [TE_7007] Evaluation error in transformation [exp_a], row [1].\n"
            "2026-12-20 02:15:01 <T-X> SEVERE: [TE_7002] Fatal error in transformation [exp_b].\n")
    assert parse_log(text).facts["failed_transformation"] == "exp_b"
