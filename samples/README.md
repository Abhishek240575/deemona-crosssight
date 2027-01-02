# Sample logs (synthetic)

These logs are **synthetic**. They were written by hand to look like real Informatica output so
you can try CrossSight without production data. They are **not** real Informatica logs: every
name, host, user, ID and row count is made up, and message codes are used for realism, not as a
reference for what each code means. Each file starts with a `# SYNTHETIC SAMPLE` line, which
CrossSight skips.

Upload any file on **Investigate a log** (platform: *Detect automatically*).

## IICS / IDMC

| File | Failure it shows | What CrossSight should find |
|---|---|---|
| [iics/01_mapping_task_parameter_file_missing.log](iics/01_mapping_task_parameter_file_missing.log) | Mapping task can't start: its parameter file is missing on the Secure Agent, so `$$LOAD_DATE` can't be resolved. | Primary error `VAR_27085` (line 8), category configuration/parameter. |
| [iics/02_taskflow_subtask_failed.log](iics/02_taskflow_subtask_failed.log) | Taskflow `tf_Daily_Sales_Refresh`: the first data task succeeds, the second fails writing to Snowflake because the staging table doesn't exist or isn't granted, and the taskflow is suspended. | Primary error is the failed subtask (line 7, `WRT_8229`, `SQLSTATE 42S02`), not the taskflow's own "suspended" message; category schema mismatch. |
| [iics/03_salesforce_authentication_failure.log](iics/03_salesforce_authentication_failure.log) | Salesforce source login rejected (`INVALID_LOGIN`): wrong password/security token or locked user. | Primary error `SFDC_31102` (line 6), category authentication. |
| [iics/04_rest_api_unavailable.log](iics/04_rest_api_unavailable.log) | REST V2 source returns HTTP 503 three times (provider maintenance), so the task fails with 0 rows. | Primary error on line 9 with `HTTP-503`, category service unavailable; rows read 0. |
| [iics/05_data_quality_rejected_rows.log](iics/05_data_quality_rejected_rows.log) | Bad amounts in the source file: conversion warnings, Oracle `ORA-01722: invalid number` on insert, then the error threshold stops the task. | Primary error `WRT_8229` with `ORA-01722` (line 8), category source data quality; 5,120 read, 4,300 written, 100 rejected. |
| [iics/06_migrated_mapping_operand_not_number.log](iics/06_migrated_mapping_operand_not_number.log) | The `m_LOAD_DIM_CUSTOMER` mapping after migration to IDMC: an Expression calculation fails with "operand cannot be converted to a number". | Primary error `TE_7002` (line 6), category transformation logic; migration finding M1 from the log (turn on high precision). Upload `mappings/m_LOAD_DIM_CUSTOMER.xml` for the full migration list. |

## PowerCenter

| File | Failure it shows | What CrossSight should find |
|---|---|---|
| [powercenter/01_session_db_connection_no_listener.log](powercenter/01_session_db_connection_no_listener.log) | Source Oracle database unreachable: `ORA-12541: TNS:no listener`. | Primary error `RR_4036` with `ORA-12541` (line 8), category database connectivity. |
| [powercenter/02_session_source_file_missing.log](powercenter/02_session_source_file_missing.log) | Flat-file source for today hasn't arrived: `No such file or directory`. | Primary error `FR_3000` (line 7), category file not found. |
| [powercenter/03_session_target_tablespace_full.log](powercenter/03_session_target_tablespace_full.log) | Target insert fails 28 minutes in: `ORA-01653` tablespace full; targets rolled back. | Primary error `WRT_8229` with `ORA-01653` (line 9), category resource exhaustion; consequences: writer failed, rollback, session failed. |
| [powercenter/04_session_value_too_large_for_column.log](powercenter/04_session_value_too_large_for_column.log) | `ORA-12899`: a 64-character customer name into `DIM_CUSTOMER.CUSTOMER_NAME`, which holds 40. | Primary error `WRT_8229` with `ORA-12899` (line 8), category schema mismatch; mapping design finding D1 (length too small, widen to at least 64). |

## Benchmark incidents

`benchmark/` holds CS-001 to CS-004: two reject-file failures (`WRT_8004`) written as screenshot transcriptions, a missing
parameter file, and a failed date conversion (`TE_7002`). What CrossSight should and should not conclude from each is in
`backend/tests/test_rca_benchmark.py`.

## Second benchmark set

`held_out/` holds twelve more logs that were written and labelled before CrossSight was run on them. `benchmark/labels.json` has the
expected platform, line, codes, category and facts of all logs here, and [docs/benchmark-results.md](../docs/benchmark-results.md) the scores.
Don't change the parser to fit a log in this set without adding new ones, or the set stops saying anything.

## Mapping export

[mappings/m_LOAD_DIM_CUSTOMER.xml](mappings/m_LOAD_DIM_CUSTOMER.xml) is a hand-written file in the shape of a PowerCenter
export for the mapping in `powercenter/04`. Upload it on that incident under **Mapping design checks**. It shows the
`nvarchar(100)` to `varchar2(40)` link behind the ORA-12899, `decimal(19,4)` into `number(10,2)`, a string date into a
`date` column, and high precision turned off. It also contains an XML Parser, a Timer task, `$Start.StartTime` and `$PMSessionRunMode` for the PowerCenter to IDMC migration checks.

These files are also parser test fixtures (`backend/tests/test_samples.py`), so the expectations
above are checked in CI.
