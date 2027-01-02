"""The synthetic sample logs in /samples double as parser fixtures: each must parse in its
real layout, with the expected primary error and preliminary category."""

from pathlib import Path

import pytest

from app.parsing.base import Platform
from app.parsing.parser import parse_log
from app.parsing.triage import preliminary_category, select_primary_error

SAMPLES = Path(__file__).resolve().parents[2] / "samples"

CASES = [
    ("benchmark/CS-001_wrt_8004_reject_file.log", Platform.IICS, "key_value", 18, "WRT_8004", [],
     "configuration_or_parameter", {"task": "mt_Load_Target_Output", "run_id": "90011", "run_status": "failed", "rows_written": "0"}),
    ("benchmark/CS-002_wrt_8004_reject_file.log", Platform.IICS, "key_value", 18, "WRT_8004", [],
     "configuration_or_parameter", {"task": "mt_Load_Asf_Curr_History", "run_id": "90012"}),
    ("benchmark/CS-003_parameter_file_missing.log", Platform.IICS, "iics_session", 4, "VAR_27085", [],
     "configuration_or_parameter", {"session": "mt_SAP_HR_Employee"}),
    ("benchmark/CS-004_te_7002_date_conversion.log", Platform.IICS, "iics_session", 4, "TE_7002", [],
     "transformation_logic", {"session": "mt_Source_Pull_Window"}),
    # file, platform, layout, primary line, primary code, external codes, category, facts subset
    ("iics/01_mapping_task_parameter_file_missing.log", Platform.IICS, "iics_session", 8, "VAR_27085", [],
     "configuration_or_parameter", {"session": "mt_Load_Orders_Daily", "runtime_environment": "RE_PROD_EAST", "run_status": "failed"}),
    ("iics/02_taskflow_subtask_failed.log", Platform.IICS, "generic_ts_level", 7, "WRT_8229", ["SQLSTATE-42S02"],
     "schema_mismatch", {"task": "tf_Daily_Sales_Refresh", "run_id": "99231045", "run_status": "failed"}),
    ("iics/03_salesforce_authentication_failure.log", Platform.IICS, "iics_session", 6, "SFDC_31102", [],
     "authentication", {"session": "mt_SFDC_Accounts_To_DW", "secure_agent": "sa-prod-east-02"}),
    ("iics/04_rest_api_unavailable.log", Platform.IICS, "generic_ts_level", 9, None, ["HTTP-503"],
     "agent_or_service_unavailable", {"task": "mt_Pull_FX_Rates", "rows_read": "0"}),
    ("iics/05_data_quality_rejected_rows.log", Platform.IICS, "iics_session", 8, "WRT_8229", ["ORA-01722"],
     "source_data_quality", {"rows_read": "5120", "rows_written": "4300", "rows_rejected": "100"}),
    ("iics/06_migrated_mapping_operand_not_number.log", Platform.IICS, "iics_session", 6, "TE_7002", [],
     "transformation_logic", {"session": "mt_LOAD_DIM_CUSTOMER", "mapping": "m_LOAD_DIM_CUSTOMER", "rows_written": "0"}),
    ("powercenter/01_session_db_connection_no_listener.log", Platform.POWERCENTER, "pc_session", 8, "RR_4036", ["ORA-12541"],
     "database_connectivity", {"folder": "DW_FINANCE", "workflow": "wf_NIGHTLY_GL", "session": "s_m_LOAD_FACT_GL"}),
    ("powercenter/02_session_source_file_missing.log", Platform.POWERCENTER, "pc_session", 7, "FR_3000", [],
     "file_not_found", {"folder": "DW_PROCUREMENT", "mapping": "m_STG_VENDOR_FEED"}),
    ("powercenter/03_session_target_tablespace_full.log", Platform.POWERCENTER, "pc_session", 9, "WRT_8229", ["ORA-01653"],
     "resource_exhaustion", {"rows_written": "1240000", "rows_rejected": "10000"}),
    ("powercenter/04_session_value_too_large_for_column.log", Platform.POWERCENTER, "pc_session", 8, "WRT_8229", ["ORA-12899"],
     "schema_mismatch", {"folder": "DW_CUSTOMER", "mapping": "m_LOAD_DIM_CUSTOMER", "session": "s_m_LOAD_DIM_CUSTOMER"}),
]


@pytest.mark.parametrize("name,platform,layout,line,code,ext,category,facts", CASES, ids=[c[0] for c in CASES])
def test_sample(name, platform, layout, line, code, ext, category, facts):
    text = (SAMPLES / name).read_text()
    assert text.startswith("# SYNTHETIC SAMPLE"), "samples must be labelled as synthetic"
    parsed = parse_log(text)
    assert parsed.platform is platform
    assert parsed.format == layout
    assert parsed.unparsed_lines == 0 and parsed.comment_lines == 1
    primary = select_primary_error(parsed)
    assert (primary.line_start, primary.code, primary.external_codes) == (line, code, ext)
    assert preliminary_category(parsed, primary) == category
    for k, v in facts.items():
        assert parsed.facts.get(k) == v, k


def test_every_sample_is_covered():
    on_disk = {str(p.relative_to(SAMPLES)) for p in SAMPLES.glob("*/*.log") if p.parent.name != "held_out"}  # held_out/ is scored in test_benchmark.py
    assert on_disk == {c[0] for c in CASES}
