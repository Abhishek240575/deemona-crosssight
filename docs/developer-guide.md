# Developer guide

Set-up is in the [README](../README.md#locally), and the structure in [architecture.md](architecture.md).

## Tests

```bash
cd backend
TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:5432/crosssight_test pytest -q
cd ../frontend && npm ci && npm run build
```

The database must be a scratch one, because tests empty it. Without `TEST_DATABASE_URL`, tests that need it are skipped. CI runs both
commands on PostgreSQL 16. There are no automated frontend tests, so check changed screens in a browser.

Three documents are checked against the code:

| Document | Write it again with |
|---|---|
| [api.md](api.md) | `API_DOCS_WRITE=1 pytest tests/test_api_docs.py` |
| [benchmark-results.md](benchmark-results.md) | `BENCHMARK_WRITE=1 pytest tests/test_benchmark.py`. Read what changed, and never edit a label to make a score rise |
| [samples/README.md](../samples/README.md) | By hand. `tests/test_samples.py` checks the same facts |

## Rules when adding something

**A route**
- Use `require(Perm....)` and filter every query by `ctx.tenant_id`.
- Add the route's record to `world` in `tests/test_tenant_separation.py`. The test goes through all routes and fails when a new one answers
  for another tenant's record.
- Write security-relevant actions to the audit log.

**A Claude request**
- Use `analysis/client.py`, which removes credentials and records the cost. Don't create an Anthropic client elsewhere.
- Put anything from a customer through `analysis/untrusted.py` and inside a named block. Say in the system prompt that the block is data.
- Define an answer schema, and check in code whatever the answer claims. Add a case to `tests/test_prompt_injection.py`.

**A migration**
- Only add. Give new tables `tenant_id`, and where two tenant tables refer to each other, a foreign key that includes it.
- Records that serve as evidence get a trigger that refuses changes and deletes.
- Add new tables to the `TRUNCATE` list in `tests/conftest.py`.

**A mapping rule or function**
- Cite the Informatica page, or mark the rule as general knowledge. What can't be checked is reported as not checked, never as passed.

**A platform adapter**
- Read the native file into `mapping/model.py`, keep positions, and prove that an unchanged write gives the identical file.
- Start from real exports. The specification rules out invented formats.

## Wording in the product

Say "confirmed", "verified", "validated" and "succeeded" only where a stored record proves it. No percentages for confidence, and no
performance gain without a measurement.
