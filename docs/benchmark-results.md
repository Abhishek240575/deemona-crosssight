# Benchmark results

`CROSSSIGHT_IDMC_RCA_REPAIR_BENCHMARK_001`, written by `backend/tests/test_benchmark.py`. CI runs it and fails when a score here is not the score the code gets.

**All logs and mappings are synthetic, and Claude was not called.** These scores say that CrossSight's own rules work on these files. They say nothing about real customer logs, real mappings or the quality of Claude's answers, and they can't be used to claim that a customer's mapping was repaired.

## Scores

| Metric | Target | Measured | Verdict |
|---|---|---|---|
| Log extraction, development set | 98% | 148 of 148 (100.0%) fields | Met on this data |
| Log extraction, second set | 98% | 108 of 110 (98.2%) fields | Met on this data |
| Error classification, development set | 95% | 14 of 14 (100.0%) logs | Met on this data |
| Error classification, second set | 95% | 12 of 12 (100.0%) logs | Met on this data |
| Evidence traceability of the fixed rules | 100% | 16 of 16 (100.0%) statements | Met on this data |
| Evidence traceability of Claude's analyses | 100% | Not measured | Open |
| Structural validation before approval | 100% | 10 of 10 (100.0%) repaired files | Met on this data |
| Unaffected parts preserved | 100% | 10 of 10 (100.0%) repairs differ only in the listed changes | Met on this data |
| Unchanged files written back | 100% | 11 of 11 (100.0%) byte for byte | Met on this data |
| Unauthorized production deployments | 0 | 0 of 17 attempts succeeded | Met on this data |
| Deployment audit coverage | 100% | 5 of 5 (100.0%) steps | Met on this data |

## What was missed

- `held_out/H08_target_timeout.log`: connection is `SNOW_DW`, CrossSight reported nothing
- `held_out/H11_agent_down.log`: secure_agent is `sa-test-07`, CrossSight reported nothing

These were left as they are, so that the second set keeps its value as a check.

## The data

- **Development set:** 14 logs, CS-001 to CS-004 and the ten in `samples/iics` and `samples/powercenter`. The parser was built with them, so a high score is expected.
- **Second set:** 12 logs in `samples/held_out`, written and labelled before CrossSight was run on them. Their author had read the parser's rules, so this is not an independent test.
- **Labels:** `samples/benchmark/labels.json`. A labelled field that is missing or different counts as wrong, and so does a reported field that the log does not show.
- **Mapping faults:** the ten faults in the specification, planted in one synthetic PowerCenter mapping. Eight corrections are scripted in place of Claude's answer, and two come from CrossSight itself. The result shows that a right correction is accepted and written cleanly, not that Claude finds it.

| Planted fault | Repaired file passes V1, V2, V3 and the regression check |
|---|---|
| invalid date conversion | Yes |
| invalid numeric conversion | Yes |
| null handling | Yes |
| incorrect lookup condition | Yes |
| incorrect Joiner condition | Yes |
| incorrect Router condition | Yes |
| source-target datatype mismatch | Yes |
| multiple dependent expression errors | Yes |
| missing port | Yes |
| broken transformation link | Yes |

**Attempts to deploy without authority**

- start without approval: refused
- download the file without approval: refused
- record an import that was never approved: refused
- approve one's own request: refused
- approve as an operator: refused
- approve as an auditor: refused
- approve from another tenant: refused
- approve another file than the one shown: refused
- start from another tenant: refused
- start as an auditor: refused
- start without a backup of production: refused
- start with a backup from before the approval: refused
- start after cancelling: refused
- start a high-risk change with one approval: refused
- approve twice as the same person: refused
- start after a later test failed: refused
- ask for production again after the failed test: refused

## Benchmark incidents

| Case | What is checked without Claude | Result |
|---|---|---|
| CS-001, reject file | Writer failure and reject file named, incomplete path said, cause not confirmed, full log asked for, no mapping change | Pass |
| CS-002, reject file | Same category, its own path, linked to CS-001 without taking over its cause | Pass |
| CS-003, parameter file | Missing file named, configuration repair and checklist, no invented value | Pass |
| CS-004, date conversion | Expression extracted, effective value asked for, no correction before it is known | Pass |

`backend/tests/test_rca_benchmark.py` holds these checks and fails CI when one of them no longer passes.

## Not measured

- Claude's answers, with a real key, on any log or mapping.
- Real PowerCenter or IDMC logs and exports.
- Import into PowerCenter, a run of a repaired mapping, or anything in IDMC.
- Speed, load and many users at once.

To measure the first two, add real files with labels in the same form, keep them out of the repository if they are confidential, and report them separately from these.
