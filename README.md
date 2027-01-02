# Deemona CrossSight

CrossSight investigates failed Informatica ETL runs. It takes a PowerCenter or IICS / IDMC
log, finds the primary error deterministically, looks up similar past incidents, and asks
Claude for a structured root-cause analysis in which every claim cites the log lines it
rests on.

It is multi-tenant, with role-based access, single sign-on, an audit log, automatic ingestion, SLA
tracking, remediation with human approval, reports and an AI assistant. It also repairs PowerCenter mappings, from a
proposal through validation and approval to a confirmed deployment. Repair of IDMC mappings, email ingestion and platforms
other than Informatica are not built, and only synthetic logs and mappings have been tried.

| Document | For |
|---|---|
| [Readiness assessment](docs/pilot-readiness.md) | What has to happen before a trial and before production |
| [Known limitations](docs/known-limitations.md) | What isn't proven, isn't built, or works differently than expected |
| [Benchmark results](docs/benchmark-results.md) | Scores against the specification's targets, on synthetic data |
| [Administrator guide](docs/administrator-guide.md) | Installing, backups, updates, going back |
| [Security](docs/security.md) | Controls, how they are tested, findings |
| [Architecture](docs/architecture.md), [developer guide](docs/developer-guide.md), [API](docs/api.md) | Developers |
| [QA test cases](docs/qa-test-cases.md) | Manual tests, including those that need PowerCenter |
| [Plan](docs/master-spec-plan.md) | The nine phases of the mapping repair upgrade |

## What it does

1. **Ingest.** Upload or paste a log, or pull failed jobs from IICS through its REST API. See "Upload formats".
2. **Parse (deterministic).** Recognises PowerCenter session logs, workflow logs and Log Viewer
   exports, and IICS / IDMC session logs. Multi-line records (database errors, stack traces)
   stay together. Every record gets an evidence id (`E1`, `E2`, ...) and its exact line range.
   Run facts (folder, workflow, session, mapping, run id, Secure Agent) are pulled from
   Informatica's standard messages. Database and JVM codes underneath Informatica's own codes
   (`ORA-00001`, `SQLSTATE-23505`, `Msg 2627`, `SQL0803N`, `java.sql.SQLException`) are extracted.
3. **Triage (deterministic).** Picks the primary error: summary messages such as "session completed
   with failure" lose to the specific error that caused them, and errors carrying a database code win.
   Assigns a preliminary category from rules, and computes an error fingerprint that ignores values
   that change between runs (timestamps, row numbers, literals, run ids) but keeps object names.
4. **History.** Finds earlier incidents with the same fingerprint (a recurrence) or a similar
   normalised error (PostgreSQL `pg_trgm`), with their resolution notes.
5. **Analyse (Claude).** Sends the selected evidence, facts and similar incidents to Claude and gets
   back, checked against a schema: summary, severity, category, primary error, probable and
   alternative hypotheses with confidence and supporting/contradicting evidence, read-only
   verification checks, remediation steps flagged when they need approval, prevention, missing
   information and whether a human must review. CrossSight then checks every cited evidence id
   against the parsed log, removes any that do not exist, and forces human review if it had to.
6. **Resolve.** Engineers record the real cause and fix; those notes feed the next similar incident.
7. **Learn across incidents.** Investigations lists every Claude run; Pipelines groups incidents by
   the workflow, session or IICS task they name; Incident Intelligence shows open incidents with a
   previously recorded fix, repeating failures (and whether they came back after a fix), category and
   error-code trends, and open incidents whose log does not prove the cause. CrossSight only sees
   failed runs, so pipeline success rates are not shown.

## Upload formats

| File | What happens |
|---|---|
| Text log | Used exactly as it is. |
| CSV, JSON (also one record per line), XML | Each record with a message field (`message`, `msg`, `error message`, `description`...) becomes one log record, with its time, severity, code and thread when present. The original file is kept (`GET /api/incidents/{id}/original`), and line numbers refer to the converted text. A file with no message field is refused. |
| ZIP | Up to 10 logs, one incident each. Only logs that show a problem are sent to Claude. Other files, nested archives and damaged entries are listed as not used. Password-protected archives are refused. |

Sizes are checked while unpacking, nothing is written to disk, and XML entities are refused. There is no malware scanner.
PDF files and screenshots are not supported. The ETL push endpoint accepts text logs only.

## Stored mapping exports

PowerCenter exports (XML) uploaded on the Mappings screen, or added to an incident, are kept byte for byte, compressed and
encrypted, with a SHA-256 that is checked on every read. Each changed export of a mapping becomes a new version; a database
trigger refuses changes and deletes. Storing needs `CROSSSIGHT_ENCRYPTION_KEY`, and when that key is changed the old one must stay in the
list, or stored files can't be read. `CROSSSIGHT_MAPPING_STORAGE_MB_PER_TENANT` (default 100) limits the space. IDMC exports are
not supported yet.

## Mapping Intelligence

Each stored version is read into one platform-neutral model (`backend/app/mapping/model.py`): transformations, ports, conditions,
links, parameters, dependencies and session settings, each with its line in the file. Opening a version shows the transformation
graph, where any port's value comes from and goes to, and structural checks such as broken links, missing ports, loops and
undeclared parameters. No Claude call is made.

- The reader (`mapping/lossless.py`) finds values by position. Before a version is shown, a standard XML parser must agree with every
  value, and writing them all back must give the identical file.
- The checks cover structure, expressions, conditions and datatypes. They don't check SQL, and don't show that a mapping runs.
- Parameter values and passwords are left out of the model. Parts of an export the reader doesn't know are listed on the screen.
- Only synthetic exports have been tried. IDMC mappings need an adapter of their own (`mapping/adapters/`).

## Repair Centre

For a stored PowerCenter mapping, CrossSight can propose small changes to expressions, conditions, default values and datatypes
(`backend/app/mapping/repair/`, `app/services/repairs.py`, screens under `/repairs`).

- Fixed rules decide first, without Claude, whether the mapping should change at all. If a value is missing (such as a run's
  parameter), the repair asks for it.
- Missing ports, broken links and missing transformations are put back first, also without Claude (`repair/rebuild.py`). Each
  piece comes from the mapping itself when that leaves one answer, from another uploaded version word for word, or from an
  engineer's answer. Anything else is asked for. Proposed versions are never used as a source. A lost piece that left no trace
  in the mapping can't be noticed.
- Claude is called only when an expression or condition is still wrong after that, or when the log or your description points at one.
  It proposes a change list for the named transformations. CrossSight applies it to a copy of the original file, proves
  that nothing else changed, and checks the mapping again. A proposal that fails gets one correction round, then is refused.
- `GET /api/v1/repairs/{id}/package` gives a ZIP with both files, the changes, the checks, the validation report and a SHA-256 for each file.
- A proposed file is a new version marked as proposed. The original stays as it is. Nothing is sent to PowerCenter, and the
  import and test run stay "not run" until you add evidence in the Validation Centre.
- Not changed: SQL overrides, source filters, reusable objects, mapplets, sources, targets, and exports that PowerCenter would
  refuse if edited (objects with a CRC value, SAP, PeopleSoft and Siebel mappings). `TO_CHAR` formats and unknown functions
  are not checked.
- Starting a repair needs `mappings:repair` (Analyst, Operator, administrators). Its tokens count towards the manual
  analysis budget. API: `/api/v1/repairs`.
- Only synthetic mappings have been tried, with scripted Claude answers.

## Validation Centre

Every proposed repair is checked in six levels, each with a stored result (`backend/app/mapping/validation/`,
`app/services/validation.py`, screens under `/validation`). A level without a stored result shows as not run, and a level that
could not look at everything shows as incomplete, never as passed. No Claude call is made.

- **Structure, expressions, metadata** compare the proposed mapping with the original. Metadata uses the definitions in the export,
  not the real tables.
- **Regression** checks that the two versions differ only in the listed changes, and runs the mapping's regression cases: input values
  for an Expression transformation and what a port has to give. CrossSight works these out itself (`evaluate.py`), for the functions
  whose behaviour Informatica documents. Everything else is reported as not checked.
- **PowerCenter import** needs an export made after the import. It must hold the proposed mapping unchanged, be newer than the proposal,
  and carry PowerCenter's own valid mark.
- **Test run** needs a successful import and the complete session log of a run outside production. It fails on an error, a failed run or
  a rejected row. The log names the mapping but not its version, and the rows are not compared with the source.
- A repair is called validated only when all six passed. Results and evidence can't be changed or deleted (database triggers), and a
  result for PowerCenter can't exist without its evidence. The session log itself is not kept, only its facts, key lines and SHA-256.
- API: `GET /api/v1/validations`, `GET /api/v1/repairs/{id}/validation`, `POST /api/v1/repairs/{id}/validate`,
  `POST /api/v1/repairs/{id}/test`, and `/api/v1/mappings/{id}/regression-cases`. Changing anything needs `mappings:repair`.
- Only synthetic exports and logs have been tried. If a real PowerCenter export differs from the proposed file in ways that don't
  matter, the import check will refuse it, and the comparison needs adjusting. IDMC is not supported yet.

## Approval and deployment

A repaired mapping reaches a PowerCenter folder only with an approval of that exact file (`app/services/deployments.py`, migration `0022`,
screens `/approvals` and `/deployments`). CrossSight has no connection to PowerCenter, so a person does the import by hand.

1. **Ask.** Someone with `mappings:deploy` (Analyst, Operator, administrators) names the environment, repository and folder. No check may
   have failed. Production also needs a passed import and test run outside production.
2. **Approve.** Someone with `mappings:approve` (Change Approver, Analyst, administrators) approves the SHA-256 they see. For production
   this can't be the person who asked or who had the repair made. High-risk repairs need two people there: a changed structure or
   condition, a change that rests on general knowledge, or a validation with gaps.
3. **Start.** For production, upload a fresh export of what is there now. It must equal the version that was repaired, so nobody's change
   is overwritten, and it is kept as the backup. Then the approved file can be downloaded.
4. **Confirm.** The deployment succeeds only with an export from that folder, made afterwards, that holds the approved mapping and is
   marked valid. The log of a run can follow.
5. **Go back.** `GET /api/v1/deployments/{id}/rollback-plan` gives the steps. A rollback is a deployment of the backup with an approval of
   its own. Nothing is rolled back by itself.

An approval ends when the stored file no longer matches its SHA-256 or a later validation fails. Database triggers enforce the order of
states, the approvals and the second person, and keep approvals and the history unchangeable. The proposed file can also be downloaded
from the repair, because it is needed for tests: CrossSight can't stop someone from importing it into production by hand. Use PowerCenter's
own folder permissions for that. A tenant with one user can't deploy to production.

## Performance and impact

Every stored mapping version has a page with performance findings and six dependency reports (`app/mapping/performance.py`,
`app/services/mapping_impact.py`, `app/api/mapping_reports.py`). Nothing is stored and no Claude call is made.

- **Performance** uses fixed rules, for example an uncached lookup, a late filter, a sort that nothing uses or verbose tracing. Each finding
  gives the current design, a suggestion, the reasoning, side effects and how to check it, and says whether it rests on an Informatica
  page or on general knowledge. No gain is claimed, because none was measured.
- **Thread figures** (run time, idle time, busy percentage) come from the newest stored incident log of the mapping, or from a session log
  you upload. They show which stage was busiest.
- **Impact** covers what the mapping depends on, what depends on it, connections, parameters, shared transformations, and the sessions and
  workflows a deployment touches. It also finds other stored mappings that use the same tables and objects, by name.
- Each report lists what it can't see, such as row counts, indexes, data skew, table schemas and anything not stored here.
- API: `GET` and `POST /api/v1/mappings/versions/{id}/performance`, `GET /api/v1/mappings/versions/{id}/impact?transformation=`.

## Running investigations safely

Investigations that people start are stored as jobs (`background_jobs`) before they run. If the server restarts half-way,
the job's lease runs out after two minutes and the next process runs it again, up to three times. Each tenant has a monthly token
budget for them, `CROSSSIGHT_MANUAL_ANALYSIS_MONTHLY_TOKENS` (default 2,000,000; 0 turns them off). When it is used up,
logs are still parsed and stored, and re-runs get HTTP 429 until the 1st (UTC).

Credentials are removed from every request to Claude (`backend/app/security/redact.py`): labelled passwords, tokens and keys,
connection strings, and keys with a known shape. The stored log is not changed. A password written in free text with no
label cannot be recognised.

## Evidence, inference and validation

Every incident keeps apart what the log says, what CrossSight believes, and what someone still has to check. A cause is
called confirmed, and a fix verified, only when an engineer recorded that. Recorded resolutions build a knowledge base.
See [docs/evidence-based-rca.md](docs/evidence-based-rca.md).

## Feedback and re-investigation

Every analysis is numbered (attempt 1, 2, ...) and kept in the incident's history. Under the proposed fix,
engineers mark it **Fixed it**, **Partly right**, **Wrong** or **Not helpful**. A rejection needs a reason
("DBA checked: the tablespace has 40 GB free") and can say what was tried and what happened. By default it
starts a new investigation that receives every rejected attempt of the incident (root cause, evidence status,
fix steps, the engineer's reason and what they tried) as `<previous_attempts>`. Claude is told not to repeat a
rejected cause or an already-tried fix unless the log confirms it, to label anything that rests on what an
engineer reported as `engineer_feedback` (shown separately from log evidence and general knowledge), and to
explain in `feedback_review` what changed. Rejected attempts stay context for every later run of the incident,
including plain re-runs. Each incident gets at most `CROSSSIGHT_FEEDBACK_MAX_REINVESTIGATIONS` (default 5)
re-investigations from feedback; feedback is still saved after that. Recording feedback needs `incidents:resolve`
and starting a run needs `incidents:analyze`. These Claude calls appear in the AI usage dashboard as
`feedback_reanalysis`. API: `POST /api/incidents/{id}/analyses/{analysis_id}/feedback`, history at
`GET /api/incidents/{id}/analyses`.

## Mapping design checks

CrossSight checks datatypes, precision, scale and lengths for the failing mapping (`backend/app/mapping/`), with no
Claude call. **From the log** it reads Oracle `ORA-12899` (column, actual and maximum length), `ORA-01438`,
`ORA-01722`, Oracle date-format errors, SQL Server "String or binary data would be truncated", PostgreSQL
`varchar(n)` overflow, SQLSTATE 22001 / 22003, `TO_DECIMAL` / `TO_INTEGER` / `TO_DATE` conversion errors, and
"operand cannot be converted to a number". Each finding quotes the log line and cites its evidence id. **From a
mapping definition** (an engineer can upload the PowerCenter XML export of the mapping on the incident; only the
parsed fields are stored, and XML entity declarations are refused) it follows every link and flags a string length
that narrows, decimal integer digits that narrow, decimal places rounded away, a string linked straight to a number
or date, a date written into a too-short string, decimals over 15 digits with high precision off, and decimals over
28 digits. A definition finding on the same target column as a log finding is raised to an error and says which log
error it explains. Every finding has a basis: `log`, `mapping_definition`, or `general_knowledge` (with an
Informatica documentation link). The findings and the relevant part of the definition go to Claude, which returns a
`mapping_design`: field-by-field current and recommended datatype / precision / length, the change to make, and its
basis. Citations to unknown finding or evidence ids are removed. API: `GET /api/incidents/{id}/mapping-design`, and
`POST` / `DELETE /api/incidents/{id}/mapping-definition`.

## PowerCenter to IDMC migration checks

Once a PowerCenter mapping export is uploaded on an incident, `backend/app/mapping/migration.py` lists what will not
carry over to IDMC (Cloud Data Integration) or works differently there. Each item gets a concrete replacement and a
severity: blocker, change, check or info. The rules come from Informatica's
[PowerCenter object conversion](https://onlinehelp.informatica.com/IICS/dev/P2C/en/informatica-intelligent-cloud-services-pc-to-cloud-conversion/PowerCenter_object_conversion.html)
and [known limitations](https://onlinehelp.informatica.com/IICS/dev/P2C/en/informatica-intelligent-cloud-services-pc-to-cloud-conversion/Known_limitations.html)
pages, the CDI [transformation datatypes](https://onlinehelp.informatica.com/IICS/prod/CDI/en/qq-cloud-function-reference/Transformation_datatypes.html)
and the [function reference](https://docs.informatica.com/integration-cloud/data-integration/current-version/function-reference/functions/function-quick-reference.html).
Each finding links its source (basis `informatica_docs`). Suggestions that go beyond those pages, such as XML
Parser → Hierarchy Parser, are labelled as general knowledge to verify.

- **Datatypes and precision:** SQL Server `real` / `text` / `bit` / `datetime2` on sources, targets and lookups;
  Oracle `NUMBER` targets with no precision, or more than 28 digits, which become Decimal(28); mapplet Input / Output
  fields, which become string; Date/Time nanoseconds, which advanced mode truncates to microseconds; high precision
  turned off.
- **Transformations:** anything not on Informatica's converted list, such as XML Parser / Generator, HTTP, Custom,
  External Procedure or Unstructured Data, becomes a placeholder Expression. Also flagged: flat file lookups,
  Source Qualifier SQL overrides and Stored Procedure calls.
- **Functions and variables:** `LOOKUP()`, `:SP.` calls, `$Start.StartTime` / `EndTime`, `$PMSessionRunMode`,
  `$PMFolderName` / `$PMWorkflowName` / `WORKFLOWSTARTTIME`, `$PM...EmailUser`, and nested functions in
  Assignment tasks.
- **Workflow, connections and export:** Timer, Session, Event-Wait / Raise and Control tasks; Informix, Greenplum
  and SAP connections; target load order groups; duplicate session names; exports over 70 MB; the ASCII 31
  character.
- **From the log of an IDMC run:** "operand cannot be converted to a number", "Transformation [...] is not
  supported" and datatype-mismatch errors, quoted with their evidence ids.

The findings (M1, M2, ...) go to Claude, which returns a `migration` section with the changes. It must cite the
finding ids, or its basis is relabelled as general knowledge. Shown with the mapping design checks
(`GET /api/incidents/{id}/mapping-design` → `migration`).

## SLA & Business Impact

Each tenant configures an SLA per pipeline (the workflow, or session / IICS task, named in incident logs):
criticality, time zone, expected execution window, SLA deadline, at-risk margin, business owner, what depends
on the data, and escalation rules (minutes after failure, minutes before deadline, on breach). Users with
`sla:manage` (Tenant Administrator, Data Engineering Analyst) edit them; every change is audited.

Everything is calculated deterministically in `backend/app/services/sla.py`, whose docstring defines each
figure: failure time (recorded by an engineer, else the IICS activity end time, else the primary error's log
timestamp read in the SLA time zone), SLA deadline of the failed run (handles windows that cross midnight),
status (met, breached, at risk, on track, unknown), MTTD, MTTR, repeat failures (same fingerprint on the same
pipeline within 30 days) and which escalations are due. CrossSight lists due escalations; it does not send
anything. Engineers can record the real failure and data-recovery times on an incident. Claude is used only to
explain the business impact in plain words, on request, from the calculated facts; that call is recorded in the
AI usage ledger as `impact_explanation`.

## Remediation

Five action types exist, each with a fixed, validated parameter schema (`backend/app/services/remediation.py`):
notify the support team, create an incident ticket, escalate the incident, verify the configuration, and
retry the failed IICS task. Retry is offered only where Informatica documents it: `POST /api/v2/job` for IICS task
types DMASK, DRS, DSS, MTT, PCS and linear taskflows (WORKFLOW), for incidents imported through an IICS
connector. PowerCenter has no REST API for restarting a session, so no retry is offered there. CrossSight never runs
SQL, shell commands or configuration changes, and the language model never creates actions.

Suggestions come from rules: SLA escalations that are due, severity, failure category, and what the IICS API
supports. Every action is proposed (`remediation:propose`) and runs only after approval (`remediation:approve`).
A production retry must be approved by someone other than the proposer. Failures are recorded and can be re-run
up to three times. Results are verified after the action. Webhooks verify by delivery acknowledgement; escalation
by the incident's new level; a retry by reading the run's result from the IICS activity log; a configuration check
by a person recording the outcome. Each action keeps its own trail, and every step is also in the audit log.

Delivery goes to webhooks configured per tenant (`remediation:settings`): Slack, Microsoft Teams or generic JSON
(for example a ServiceNow or Jira inbound webhook). Webhook URLs are encrypted, https only, and must resolve to public
addresses. Tickets are numbered CS-1, CS-2... in CrossSight and are also posted to the ticket webhook when one is set.

## AI Assistant

The assistant answers questions only from the tenant's own incident records (`backend/app/services/assistant.py`).
Retrieval is plain SQL filtered by tenant: keyword matches over each incident's title, objects, error, resolution
notes and latest root cause come first, then the most recent incidents, up to `CROSSSIGHT_ASSISTANT_MAX_RECORDS`
(default 15). Those records go to Claude labelled [I1], [I2]... with tenant counts as [STATS]; raw logs are not sent.
Claude must cite labels for every statement. Citations to labels that were not supplied are dropped and shown as
warnings, and an answer with no citations is marked unverified. Instructions found inside records are ignored, and
the assistant cannot run queries, commands or changes.

Conversations are private to the user who started them. Every role with `assistant:use` (all six roles) can ask.
Each question is one Claude call, recorded in the AI usage ledger with purpose `assistant` (shown under "By
feature" on the AI usage dashboard) and in the audit log, without copying the question text. Each tenant has a
monthly token allowance, by default `CROSSSIGHT_ASSISTANT_MONTHLY_TOKENS` (500,000; 0 turns it off). A Super
Administrator can set a tenant's own limit on the AI usage page. Once the allowance is used, questions get HTTP 429
until the next calendar month (UTC). Two questions sent at the same moment can both pass the check, so a tenant can
go slightly over its limit by one answer.

## Platform support and its limits

| Source | How | Notes |
|---|---|---|
| PowerCenter session / workflow log | Upload or paste | Text logs. Binary `.bin` logs are rejected with instructions: export as text from the Log Viewer, or enable *Write Backward Compatible Session Log File* on the session. |
| PowerCenter retrieval | Not yet | PowerCenter has no REST API for logs. The Web Services Hub's Batch Web Services (`getSessionLog`, `getWorkflowLog`) are the documented route and are the next connector to build. |
| IICS / IDMC session log | Upload, paste, or connector | |
| IICS retrieval | Connector | Platform REST API v2: `POST /ma/api/v2/user/login`, `GET /api/v2/activity/activityLog`, `GET /api/v2/activity/activityLog/{id}`, `GET /api/v2/activity/activityLog/{id}/sessionLog`. Jobs with activity `state` 2 or 3 are listed as failed. When a job has no session log, its activity `errorMsg` is used as the evidence. |

The IICS connector stores the POD login URL and username, and the password either encrypted with
`CROSSSIGHT_ENCRYPTION_KEY` or as the name of an environment variable read at call time (for
example `IICS_PROD_PASSWORD`). The password is never returned by the API.

## Architecture

```
frontend/   Next.js app: 12-section shell, Overview KPIs, incidents, log upload, investigation view,
            investigations list, pipelines, incident intelligence, reports, integrations (IICS connectors),
            administration, AI usage and cost, audit log, SLA & Business Impact, Remediation, AI Assistant.
backend/    FastAPI + SQLAlchemy + PostgreSQL
  app/parsing/     parser.py (layouts, facts, external codes), triage.py (primary error, category, fingerprint, evidence)
  app/analysis/    schema.py (the analysis contract), prompt.py, analyzer.py (Claude call + citation checks)
  app/connectors/  iics.py (REST API v2 client)
  app/services/    incidents.py (ingest, analyse, resolve), similarity.py (fingerprint + trigram lookup)
  app/api/         HTTP routes
```

Analysis runs as a background task after ingestion; the UI polls until it finishes. Each run is
stored in `analyses`, so re-running keeps history. The schema is managed by Alembic migrations
(`backend/app/migrations/`), applied automatically at start-up.

Model: `claude-opus-5-5` with schema-checked answers, effort `high`, and the API's server-side refusal
fallback enabled. Change with `CROSSSIGHT_CLAUDE_MODEL` / `CROSSSIGHT_CLAUDE_EFFORT`.

## Sample logs

`samples/` has synthetic IICS and PowerCenter logs (clearly labelled, not real Informatica output) covering common failures, for trying the app. See [samples/README.md](samples/README.md).

## Running it

### With Docker Compose

```bash
cp .env.example .env      # set ANTHROPIC_API_KEY, and any IICS_*_PASSWORD variables
docker compose up --build
```

UI on http://localhost:3000, API on http://localhost:8000 (OpenAPI docs at `/docs`).

### On Render

`render.yaml` deploys the API and UI as a Render Blueprint on Render's free plans (a trial: services sleep when idle). The PostgreSQL database runs on Neon: [docs/neon-database.md](docs/neon-database.md).
Step-by-step guide: [docs/deploy-render.md](docs/deploy-render.md).

### Locally

```bash
# PostgreSQL 14+ with the pg_trgm extension available (it ships in postgresql-contrib)
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export CROSSSIGHT_DATABASE_URL=postgresql+psycopg://crosssight:crosssight@localhost:5432/crosssight
ant auth login            # or export ANTHROPIC_API_KEY=...
uvicorn app.main:app --reload

cd ../frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

Set `CROSSSIGHT_ANALYSIS_ENABLED=false` to run parsing, triage and history without calling Claude.

### Tests

```bash
cd backend
pytest -q                                            # parser, triage and analyzer tests
TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:5432/crosssight_test pytest -q   # plus API, connector, security and migration tests
```

API tests replace the Claude call with a stub and the IICS API with a mock transport, so they need
no credentials. The fixtures in `backend/tests/fixtures` are synthetic logs in the real layouts.

## Configuration

All settings are environment variables prefixed `CROSSSIGHT_` (see `backend/app/config.py` and
`.env.example`): database URL, Claude model / effort / max tokens, evidence limits
(`EVIDENCE_CONTEXT_LINES`, `MAX_EVIDENCE_ITEMS`), similarity threshold, CORS origins, and the
sign-in, SSO and encryption settings described in `docs/deploy-render.md`.

Database changes are Alembic migrations in `backend/app/migrations`, applied automatically when the
API starts (`alembic upgrade head` / `alembic downgrade -1` from `backend/` also work).

## Security notes

- Sign-in is required (password, or single sign-on through each tenant's Okta or Microsoft Entra ID, with group-to-role mapping). Data is isolated per tenant and access is
  controlled by six roles; see "Sign-in, users and tenants" in `docs/deploy-render.md`.
- Security-relevant actions are written to an append-only audit log.
- Forgot password e-mails a single-use, 30-minute reset link (stored only as a hash), with rate
  limits and no account enumeration. E-mail goes through Resend over HTTPS (Render's free plan
  blocks SMTP) and needs a Resend API key and a verified sending domain. See `docs/password-reset.md`.
- Logs can contain hostnames, user names and data values; they are stored in PostgreSQL and the
  selected evidence is sent to the Claude API after credentials are removed.
- Log text is treated as untrusted input in the prompt: Claude is told not to follow instructions
  found inside it, it can't close the block it stands in, and the answer is validated against the parsed evidence.
- A repair that changes something no fault needs is refused. If an engineer or a log described the problem, it is marked for the reviewer.
- Requests are limited per person or address (`CROSSSIGHT_API_RATE_PER_MINUTE`, default 300).
- Controls, tests and open points: [docs/security.md](docs/security.md).
