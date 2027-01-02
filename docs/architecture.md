# Technical architecture

CrossSight is one API process, one website and one PostgreSQL database. There is no queue service, object store or vector database.

```mermaid
flowchart LR
  user[Browser] --> web[Website, Next.js]
  user --> api[API, FastAPI]
  etl[ETL servers] -- log push, token --> api
  api -- jobs, records, encrypted files --> db[(PostgreSQL)]
  api -- redacted requests --> claude[Claude API]
  api -- failed jobs, logs --> iics[Informatica IICS]
  api -- notifications --> hooks[Webhooks, e-mail]
  person[Engineer] -- imports the approved file by hand --> pc[PowerCenter]
  pc -- export and session log, uploaded --> api
```

The browser calls the API directly. The website holds no data and no secrets.

## Parts of the backend

| Folder in `backend/app` | Does | Calls Claude |
|---|---|---|
| `parsing/` | Recognises log layouts, numbers each record as evidence, extracts facts and codes, picks the primary error and a category | No |
| `analysis/` | Prompts, answer schemas, citation checks, rules for known failures | Yes |
| `mapping/lossless.py`, `adapters/` | Reads a PowerCenter export by position, edits it in place, proves that an unchanged write is identical | No |
| `mapping/model.py`, `graph.py` | The CrossSight Canonical Mapping Model and its graph | No |
| `mapping/expression*.py` | Informatica expression parser and function checks | No |
| `mapping/repair/` | Decides whether and where to repair, puts lost pieces back, verifies every proposal | No |
| `mapping/validation/` | The validation levels, regression cases, import and run evidence | No |
| `mapping/performance.py` | Design findings | No |
| `services/` | What a request does: incidents, repairs, deployments, SLAs, remediation, ingestion, jobs | Through `analysis/` |
| `security/` | Sign-in, roles, audit, encryption, redaction, request limit | No |
| `connectors/` | IICS REST client: sign-in, activity log, session log, task start | No |
| `api/` | Routes: read the request, check the permission, call a service | No |

## What Claude may do, and what code decides

Claude explains failures, suggests causes and proposes expression or property changes in a fixed schema. It has no tool that runs
SQL, a shell command or an API call. Code then decides:

1. A cited evidence id must exist in the log, or the citation is removed.
2. A proposed change must be inside the transformations the repair was opened for, start from the exact current value, remove a fault,
   and add none. A change that no fault needs is refused. When an engineer or a log described the problem, it is marked for the
   reviewer instead, because the fault may be one that the checks can't see.
3. Everything outside the listed changes must be identical, compared by reading the written file again.
4. Only stored results count as validation, and only an export from PowerCenter counts as a successful deployment.

## One incident, end to end

1. A log arrives by upload, paste, push or polling. It is parsed and stored, and a background job is queued.
2. The job sends redacted evidence to Claude and stores the checked answer. An interrupted job is picked up again after its lease ends.
3. If the mapping is at fault, an engineer opens a repair on a stored export. Rules run first, and Claude only if something is left.
4. The proposed file becomes a new version. The original can't be changed or deleted.
5. Validation levels run, the import and test run are evidenced by uploads, and a second person approves the exact SHA-256.
6. An engineer imports the file by hand and uploads an export from production. CrossSight compares it with the approved file.

## Data

Migrations `0001` to `0022` are additive and run when the API starts.

| Group | Tables | Protection |
|---|---|---|
| Tenants and people | `tenants`, `users`, `tenant_sso`, `registration_requests`, `password_reset_tokens` | Secrets encrypted or hashed |
| Incidents | `incidents`, `log_events`, `analyses`, `analysis_feedback` | By tenant |
| Mapping files | `mapping_files`, `mapping_assets`, `mapping_versions` | Encrypted content, SHA-256, no changes or deletes (trigger) |
| Mapping index | `mapping_transformations`, `mapping_ports`, `mapping_links`, `mapping_parameters`, `mapping_dependencies` | Parameter values are not stored |
| Repairs and validation | `mapping_repair_*`, `mapping_validation_results`, `mapping_test_runs`, `mapping_regression_cases` | Results can't be changed (trigger) |
| Deployment | `deployment_jobs`, `deployment_approvals`, `deployment_audit` | Order of states, approvals and the second person enforced by triggers |
| Other | `audit_logs`, `ai_usage_events`, `background_jobs`, `ingestion_*`, `remediation_*`, `pipeline_slas`, `assistant_*`, `connectors` | The audit log takes no changes or deletes |

## Decisions worth knowing

- **Original files are edited in place.** The export is never regenerated from the model, so nothing the model doesn't understand can be lost.
- **Work happens inside the API process.** A worker reads jobs from PostgreSQL. That is enough for one instance. More instances work
  for jobs, because jobs are leased, but each instance counts requests for the rate limit by itself.
- **No connection to PowerCenter.** It has no REST API for imports, so a person imports, and an export proves the result.
- **IDMC has its own place.** An adapter for IDMC mappings would go next to `adapters/powercenter.py` and feed the same model. It is
  not built, because Informatica doesn't publish the format inside its exports. See [master-spec-plan.md](master-spec-plan.md).
