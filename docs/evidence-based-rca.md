# Evidence-based RCA, validation and the knowledge base

CrossSight never gives a diagnosis one confidence score. Each incident answers three questions separately.

| Part | What it holds | Who it comes from |
|---|---|---|
| Evidence | Quoted errors, observations with line references, and what the log does *not* show | The log |
| Inference | The likely cause, the assumptions behind it, and other causes the log can't rule out | CrossSight's rules and Claude |
| Validation required | Checks to run, information to get, and what engineers found | People |

Words with a fixed meaning:

- **Stated by the log**: the log itself names the cause. Nobody has checked it. (Stored as evidence status `confirmed`, the value used since the first version.)
- **Confirmed**: every check of the cause supported it, or an engineer verified it in the resolution.
- **Recommended fix** becomes **verified** only when someone records that it was applied and worked.
- **Technical severity** comes from the log. **Business impact** comes only from the pipeline's SLA; without one it is shown as not known.

## Rules

`app/analysis/signatures.py` holds rules for failures that are easy to over-read: a writer that can't open its reject
file (WRT_8004), a missing parameter file, and failed expressions (TE_7002). They work without Claude, go to Claude as
findings, and limit what its answer may claim.

`app/analysis/guards.py` corrects every Claude answer. It lowers a status the log doesn't support, moves hedged
"observations" to the assumptions, replaces misquoted errors, flags paths and parameter values that aren't in the log,
rejects a permission diagnosis without an access-denied record, and turns down mapping changes for runtime,
parameter or infrastructure failures. Corrections are listed on the incident.

## Screenshot transcriptions

A `KEY=VALUE` file typed from a screenshot is parsed as transcribed values. Comments in it, such as possible causes, are
shown but never count as evidence, and values marked unreadable are listed as unverified.

## Feedback loop

**Record the resolution** saves the suggested cause next to the actual one, the recommended fix next to the applied one,
whether it worked and how that is known, and the time taken. A fix that did not work keeps the incident open. Records are
kept per tenant, feed later investigations of similar failures, and are listed with measured accuracy under
**Incident Intelligence > Knowledge base**.

## API

| Call | Permission |
|---|---|
| `GET /api/incidents/{id}/rca` | `incidents:read` |
| `POST /api/incidents/{id}/validations` | `incidents:resolve` |
| `POST /api/incidents/{id}/resolution` | `incidents:resolve` |
| `GET /api/knowledge-base?q=&outcome=` | `incidents:read` |

`POST /api/incidents/{id}/resolve` with plain notes still works.

## Benchmark

`samples/benchmark/` and `backend/tests/test_rca_benchmark.py` cover CS-001 to CS-004. The logs are synthetic, and the
tests measure the rules and the corrections, not the quality of real Claude answers.
