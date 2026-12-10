# Automatic ingestion: push a failure log, get an investigation

An ETL server sends the log of a failed session, workflow or task to CrossSight. CrossSight creates
the incident at once, and investigates it in the background. Nobody has to upload a file.

For PowerCenter, use the ready-made sender scripts and setup steps in [etl-senders.md](etl-senders.md).
This page describes the API they use, so you can also call it from any scheduler or script.

## 1. Create an ingestion token

A Tenant Administrator (or Super Administrator) creates one token per ETL server or environment:

```
POST /api/ingestion/tokens        {"name": "PowerCenter PROD"}
```

The answer contains `token` (`cs_ing_...`). It is shown **once**; CrossSight stores only a SHA-256 hash.
Keep it in the ETL server's secret store or a file readable only by the Informatica service user.
Revoke a token with `POST /api/ingestion/tokens/{id}/revoke`; the next request with it gets 401.

## 2. Push a log

```
curl --fail-with-body -sS --max-time 180 \
  -H "Authorization: Bearer $CROSSSIGHT_TOKEN" \
  -H "Idempotency-Key: pc:PROD:wf_DAILY_CUSTOMER_LOAD:s_m_LOAD_DIM_CUSTOMER:4711" \
  -F "file=@/infa/SessLogs/s_m_LOAD_DIM_CUSTOMER.log" \
  --form-string platform=powercenter \
  --form-string environment=PROD \
  --form-string workflow=wf_DAILY_CUSTOMER_LOAD \
  --form-string session=s_m_LOAD_DIM_CUSTOMER \
  --form-string folder=DW_LOADS \
  --form-string run_id=4711 \
  https://<your-api-host>/api/ingest/v1/logs
```

| Field | Required | Notes |
|---|---|---|
| `file` or `text` | one of them | Text log. `.log`, `.txt`, `.out`, `.err`, `.trc` or no extension. Binary PowerCenter `.bin` logs are refused: enable "Write Backward Compatible Session Log File". |
| `platform` | no | `powercenter`, `iics` or `auto` (detected from the log). |
| `environment`, `workflow`, `session`, `folder`, `task`, `mapping`, `run_id`, `occurred_at` | no | Shown on the incident; values sent here win over what the parser finds. |
| `Idempotency-Key` header (or `idempotency_key` field) | recommended | 1-200 characters `A-Z a-z 0-9 . _ : / @ = + -`. Use something unique per failed run. Without it CrossSight uses a hash of the metadata and log content. |

Answers:

* `202` a new incident was created. `status` is `queued` (investigation starting), `duplicate_skipped`,
  `no_error_found` or `analysis_disabled`; see below.
* `200` with `"duplicate": true`: this delivery was already received (same key). Nothing new is created
  and Claude is not called again, so senders can retry safely.
* `401` missing, unknown or revoked token, or suspended tenant. `413` larger than
  `CROSSSIGHT_INGEST_MAX_BYTES` (10 MB). `415` file type not accepted. `422` empty, binary or invalid
  field. `429` more than `CROSSSIGHT_INGEST_RATE_PER_MINUTE` (30) logs a minute from one token; wait for
  `Retry-After` seconds.

Check progress with `GET /api/ingest/v1/logs/{ingestion_id}` and the same token.

## What happens after the push, and what it costs

Each automatic investigation is one Claude call, typically 10,000 to 40,000 tokens (roughly US$0.10 to
$0.40 at Claude Opus 5.5 list prices; the AI usage dashboard shows the real figures under
"Automatic investigations"). To keep the cost under control:

1. **Duplicate deliveries** (same idempotency key) never create a second incident or call.
2. **No error in the log**: the parser runs first, for free. If it finds no error line, Claude is not called (`no_error_found`).
3. **Same error again**: if an incident with the same error fingerprint was analysed, or is being
   analysed, in the last `CROSSSIGHT_INGEST_DEDUPE_HOURS` (24), the new incident is created and linked to it
   (`duplicate_skipped`) but not sent to Claude. The recurrence still counts in Pipelines and Intelligence.
4. **Monthly budget**: `CROSSSIGHT_AUTO_ANALYSIS_MONTHLY_TOKENS` (default 1,000,000 per tenant, about 25 to
   100 investigations) caps automatic investigations. Analyses people start by hand are not counted against
   it. When it is used up, new incidents are still created and marked `budget_exhausted`; press Analyse on
   the incident, or retry the ingestion, to run it. The cap is checked before each call, so the last call
   of a month can go slightly over it. `0` turns automatic investigations off.

If Claude is unreachable, rate-limited or overloaded, the job goes back to `queued` and is retried after 1,
2, 4 and 8 minutes (`CROSSSIGHT_INGEST_MAX_ATTEMPTS` = 5, `CROSSSIGHT_INGEST_RETRY_BASE_SECONDS` = 60). Missing
or invalid credentials and refusals are not retried (`failed`). The rest of the app keeps working
throughout.

People with access to incidents see every pushed log and its status at `GET /api/ingestion/jobs` and
`GET /api/ingestion/summary`; people allowed to analyse can retry with
`POST /api/ingestion/jobs/{id}/retry`. Token creation, revocation, every received log, duplicate
deliveries, refused tokens, rate limiting and retries are in the audit log.

## Notify Slack or Teams when an investigation finishes

Remediation > Delivery settings: set the **support webhook** (Slack incoming webhook, Microsoft Teams
workflow webhook or generic JSON), then tick **Notify the support webhook after each automatic
investigation**. Each pushed log or polled IICS failure then produces one message when it reaches its
final state, evidence first:

```
[CrossSight] s_m_LOAD_DIM_CUSTOMER failed: ORA-00001 database constraint
Pipeline: wf_DAILY_CUSTOMER_LOAD / s_m_LOAD_DIM_CUSTOMER (powercenter, PROD)
Log line 11: ORA-00001: unique constraint (DW.PK_DIM_CUSTOMER) violated
Root cause (confirmed by the log): Rows inserted into DIM_CUSTOMER duplicate an existing CUSTOMER_KEY ...
First step: Deduplicate in the mapping (risk medium, needs approval)
Severity: high
https://<your CrossSight>/incidents/...
```

* Failed investigations and a used-up budget are announced too, with the reason.
* A repeat of an error analysed in the last 24 hours (not analysed again) is announced only if
  **Also notify when the same error repeats** is ticked; the message links the earlier incident and its
  root cause.
* Transient Claude failures that will be retried are not announced; the final result is.
* Each job is announced once. If the webhook fails, the error is shown on the ingestion job and in the
  audit log (`ingest.notify_failed`); the investigation itself is unaffected.
* The generic JSON format adds `event: crosssight.auto_investigation`, `status`, `incident_id`,
  `error_code`, `root_cause`, `evidence_status` and `severity` for automation.
* Messages contain the quoted log line and the root cause. Send them only to a channel whose members may
  see that information.

## Hosting notes

* Investigations run in a worker thread inside the API process (no extra service, no Redis). Jobs live in
  the database and are claimed with a 10-minute lease, so a job interrupted by a restart is picked up again.
* On Render's free plan the API sleeps after 15 minutes without requests. A push wakes it, which takes
  about a minute, so senders should allow at least 180 seconds and retry. While it sleeps, scheduled
  retries wait until the next request wakes it.
* The rate limit counts accepted logs per token. Refused requests (bad tokens) are audited but not rate
  limited by CrossSight; put the API behind your platform's request limits if it is exposed to the internet.
