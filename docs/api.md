# API reference

The API is JSON over HTTPS. A running API also serves its full request and response schemas at `/docs` (interactive) and
`/openapi.json`. Pushing logs from an ETL server is described in [ingestion-api.md](ingestion-api.md).

## Conventions

- **Sign in** with `POST /api/auth/login` and send the returned token as `Authorization: Bearer <token>`. It lasts 8 hours unless
  `CROSSSIGHT_ACCESS_TOKEN_MINUTES` says otherwise. The ingestion endpoints take an ingestion token (`cs_ing_...`) instead.
- **Tenant.** Every request works in the user's own tenant. Only a Super Administrator can choose another one, with `X-Tenant-Id`.
  A record of another tenant answers 404, as if it did not exist.
- **Permissions** are in the "Needs" column. Which role has which one is in `backend/app/security/rbac.py` and, in words, in
  [deploy-render.md](deploy-render.md#roles). Some routes check more once they know the record, for example that the approver is
  not the person who asked.
- **Errors** are `{"detail": "..."}` with a sentence meant for the user.

| Status | Meaning |
|---|---|
| 401 | Not signed in, or the session ended |
| 403 | The role doesn't allow it. Recorded in the audit log |
| 404 | No such record in this tenant |
| 409 | The record is in a state that doesn't allow it, such as starting a deployment that isn't approved |
| 413, 422 | The file is too large, or the input can't be used |
| 429 | Too many requests, or a monthly token budget is used up |

- **Limits.** `CROSSSIGHT_API_RATE_PER_MINUTE` (300) per person, or per address without a sign-in. Ingestion tokens have
  `CROSSSIGHT_INGEST_RATE_PER_MINUTE` (30).
- **Long work.** Analyses and repairs run in the background. The request answers at once, and the record's status shows progress.
- **Repeats.** A log pushed again with the same idempotency key, and a mapping export with the same content, are not stored twice.

## Differences from the specification

The specification lists `/api/v1/incidents/...`, `/api/v1/audit` and `/api/v1/incidents/{id}/evidence`. Those functions exist under the
older paths, which existing clients use: `/api/incidents/...`, `/api/audit-logs`, and `/api/incidents/{id}` with `/rca` and `/log`.
Everything about mappings, repairs, validation and deployments is under `/api/v1/` as specified.

## Routes

<!-- routes: written by backend/tests/test_api_docs.py -->

### Administration

| Method | Path | Needs | Notes |
|---|---|---|---|
| DELETE | `/api/admin/sso` | `sso:manage` |  |
| GET | `/api/admin/sso` | `sso:manage` |  |
| PUT | `/api/admin/sso` | `sso:manage` |  |
| POST | `/api/admin/sso/test` | `sso:manage` | Checks the issuer's discovery document and that the stored secret can be decrypted. It cannot check the client secret itself; only a real sign-in does. |
| GET | `/api/admin/tenants` | `tenants:manage` |  |
| POST | `/api/admin/tenants` | `tenants:manage` |  |
| PATCH | `/api/admin/tenants/{tenant_id}` | `tenants:manage` |  |
| GET | `/api/admin/users` | `users:read` |  |
| POST | `/api/admin/users` | `users:manage` |  |
| PATCH | `/api/admin/users/{user_id}` | `users:manage` |  |
| POST | `/api/admin/users/{user_id}/password` | `users:manage` |  |

### Assistant

| Method | Path | Needs | Notes |
|---|---|---|---|
| POST | `/api/assistant/ask` | `assistant:use` | One Claude call per question. Refused with 429 once the tenant's monthly token limit is used. |
| GET | `/api/assistant/conversations` | `assistant:use` | The caller's conversations; with incident_id, only their Incident Copilot conversations about it. |
| DELETE | `/api/assistant/conversations/{conversation_id}` | `assistant:use` |  |
| GET | `/api/assistant/conversations/{conversation_id}` | `assistant:use` |  |
| GET | `/api/assistant/copilot/suggestions` | `assistant:use` |  |
| GET | `/api/assistant/limits` | `tenants:manage` |  |
| PUT | `/api/assistant/limits/{tenant_id}` | `tenants:manage` |  |
| GET | `/api/assistant/usage` | `assistant:use` |  |

### Audit

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/audit-logs` | `audit:read` |  |

### Auth

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/auth/config` | nothing |  |
| POST | `/api/auth/login` | nothing |  |
| POST | `/api/auth/logout` | signed in | Tokens are stateless; the browser discards its copy. Recorded for the audit trail. |
| POST | `/api/auth/logout-everywhere` | signed in |  |
| GET | `/api/auth/me` | signed in |  |
| GET | `/api/auth/oidc/callback` | nothing |  |
| GET | `/api/auth/oidc/login` | nothing |  |
| POST | `/api/auth/password` | signed in |  |

### Connectors

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/connectors` | `connectors:read` |  |
| POST | `/api/connectors` | `connectors:manage` |  |
| DELETE | `/api/connectors/{connector_id}` | `connectors:manage` |  |
| GET | `/api/connectors/{connector_id}/activity` | `connectors:use` |  |
| PUT | `/api/connectors/{connector_id}/auto-import` | `connectors:manage` | Switch automatic import of failed runs on or off. Only runs that end after it is switched on are imported; each one is investigated automatically, within the tenant's monthly budget. |
| PUT | `/api/connectors/{connector_id}/credential` | `connectors:manage` | Store (or replace) the connector's password, encrypted. Takes precedence over secret_env. |
| POST | `/api/connectors/{connector_id}/import` | `incidents:create` |  |
| POST | `/api/connectors/{connector_id}/poll` | `connectors:use` | Poll now instead of waiting for the next scheduled poll. |
| POST | `/api/connectors/{connector_id}/test` | `connectors:use` |  |

### Dashboard

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/dashboard/ai-usage` | `usage:read` |  |
| GET | `/api/dashboard/executive` | `incidents:read` | Role views for the CIO, the Data Platform Head and the Operations Head. AI cost is included only for roles allowed to see AI usage. |
| GET | `/api/dashboard/overview` | `incidents:read` |  |

### Deployments

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/v1/deployments` | `mappings:read` |  |
| POST | `/api/v1/deployments` | `mappings:deploy` | Ask for approval. Nothing can be started before the approvals are there. |
| GET | `/api/v1/deployments/{deployment_id}` | `mappings:read` |  |
| POST | `/api/v1/deployments/{deployment_id}/cancel` | `mappings:deploy` |  |
| POST | `/api/v1/deployments/{deployment_id}/fail` | `mappings:deploy` |  |
| GET | `/api/v1/deployments/{deployment_id}/file` | `mappings:deploy` | The approved file, once the deployment was started, or the backup or the export made afterwards. |
| POST | `/api/v1/deployments/{deployment_id}/result` | `mappings:deploy` | An export made after the import confirms the deployment; then the log of a run can be added. |
| GET | `/api/v1/deployments/{deployment_id}/rollback-plan` | `mappings:read` |  |
| POST | `/api/v1/deployments/{deployment_id}/start` | `mappings:deploy` | Release the approved file. Production needs a fresh export of what it holds now: the backup. |
| POST | `/api/v1/repairs/{repair_id}/approve` | `mappings:approve` | Approve exactly one file for exactly one environment. |
| POST | `/api/v1/repairs/{repair_id}/reject` | `mappings:approve` |  |

### Health

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/health` | nothing |  |

### Incidents

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/incidents` | `incidents:read` |  |
| POST | `/api/incidents/paste` | `incidents:create` |  |
| POST | `/api/incidents/upload` | `incidents:create` |  |
| DELETE | `/api/incidents/{incident_id}` | `incidents:delete` |  |
| GET | `/api/incidents/{incident_id}` | `incidents:read` |  |
| GET | `/api/incidents/{incident_id}/analyses` | `incidents:read` |  |
| POST | `/api/incidents/{incident_id}/analyses/{analysis_id}/feedback` | `incidents:resolve` | Record whether an analysis' root cause and fix held up. A rejection (wrong, partly right, not helpful) can start a new investigation that is given every rejected attempt and the engineer's reasons; each attempt stays in the incident's history. |
| POST | `/api/incidents/{incident_id}/analyze` | `incidents:analyze` |  |
| GET | `/api/incidents/{incident_id}/log` | `incidents:read` |  |
| DELETE | `/api/incidents/{incident_id}/mapping-definition` | `incidents:create` |  |
| POST | `/api/incidents/{incident_id}/mapping-definition` | `incidents:create` | Attach a PowerCenter mapping export (XML). The mapping named by `mapping`, else the incident's mapping from the log, else the first mapping in the file is used. The file is also kept as a mapping version; when that is not possible the checks still run and `not_stored` says why. |
| GET | `/api/incidents/{incident_id}/mapping-design` | `incidents:read` | Deterministic datatype / precision / length findings from the log and, when uploaded, the mapping definition. No Claude call. |
| GET | `/api/incidents/{incident_id}/original` | `incidents:read` | The uploaded CSV, JSON or XML file exactly as received (text logs are stored unconverted). |
| GET | `/api/incidents/{incident_id}/rca` | `incidents:read` | Evidence, inference and validation kept apart (app/services/rca.py). No Claude call; for failures CrossSight has a rule for, it also works before or without an investigation. |
| POST | `/api/incidents/{incident_id}/resolution` | `incidents:resolve` | Record the actual cause and fix next to what CrossSight suggested. Resolves the incident unless the fix did not work, in which case the incident stays (or goes back to) open. |
| POST | `/api/incidents/{incident_id}/resolve` | `incidents:resolve` |  |
| POST | `/api/incidents/{incident_id}/validations` | `incidents:resolve` | Record what an engineer found when running one of the checks listed in the RCA. |

### Ingestion

| Method | Path | Needs | Notes |
|---|---|---|---|
| POST | `/api/ingest/v1/logs` | ingestion token |  |
| GET | `/api/ingest/v1/logs/{job_id}` | ingestion token |  |
| GET | `/api/ingestion/jobs` | `incidents:read` |  |
| POST | `/api/ingestion/jobs/{job_id}/retry` | `incidents:analyze` |  |
| GET | `/api/ingestion/summary` | `incidents:read` |  |
| GET | `/api/ingestion/tokens` | `ingestion:manage` |  |
| POST | `/api/ingestion/tokens` | `ingestion:manage` |  |
| POST | `/api/ingestion/tokens/{token_id}/revoke` | `ingestion:manage` |  |

### Insights

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/intelligence` | `incidents:read` |  |
| GET | `/api/intelligence/patterns` | `incidents:read` | Error codes that occurred in two or more incidents in the period. |
| GET | `/api/intelligence/patterns/detail` | `incidents:read` | Frequency trend, affected jobs, affected systems and recurring owner of one error code. |
| GET | `/api/investigations` | `incidents:read` |  |
| GET | `/api/knowledge-base` | `incidents:read` | How this tenant's incidents were really resolved, next to what CrossSight had suggested. |
| GET | `/api/pipelines` | `incidents:read` |  |
| GET | `/api/pipelines/detail` | `incidents:read` |  |

### Mapping reports

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/v1/mappings/versions/{version_id}/impact` | `mappings:read` | What this mapping, or one transformation in it, depends on and what depends on it. |
| GET | `/api/v1/mappings/versions/{version_id}/performance` | `mappings:read` | Findings from the design, and thread figures from the newest incident log of this mapping that has them. |
| POST | `/api/v1/mappings/versions/{version_id}/performance` | `mappings:read` | The same report with the thread figures of a session log. The log is not stored. |

### Mappings

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/v1/mappings` | `mappings:read` | `latest` is the newest uploaded version; proposed repairs are listed on the mapping itself. `uses`: only mappings whose latest version depends on that table, session, mapplet, connection... |
| POST | `/api/v1/mappings` | `mappings:upload` | Store a PowerCenter export (XML). Every mapping in it gets a version. A plain function, so reading a large file does not hold up other requests. |
| POST | `/api/v1/mappings/import` | `mappings:upload` | Store a PowerCenter export (XML). Every mapping in it gets a version. A plain function, so reading a large file does not hold up other requests. |
| GET | `/api/v1/mappings/versions/{version_id}/lineage` | `mappings:read` | Where a port's value comes from, and where it goes. |
| GET | `/api/v1/mappings/versions/{version_id}/model` | `mappings:read` | What is in the mapping, and what its structural checks found. |
| GET | `/api/v1/mappings/versions/{version_id}/original` | `mappings:read` | The export exactly as uploaded. Its SHA-256 is checked before anything is sent. |
| GET | `/api/v1/mappings/{asset_id}` | `mappings:read` |  |
| GET | `/api/v1/mappings/{asset_id}/versions` | `mappings:read` |  |

### Password reset

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/admin/email-status` | `users:manage` |  |
| POST | `/api/admin/email-test` | `tenants:manage` | Sends a test message to the signed-in Super Administrator's own address. |
| POST | `/api/auth/password-reset/confirm` | nothing |  |
| POST | `/api/auth/password-reset/request` | nothing |  |

### Registration

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/admin/registrations` | `tenants:manage` |  |
| POST | `/api/admin/registrations/{reg_id}/approve` | `tenants:manage` |  |
| POST | `/api/admin/registrations/{reg_id}/reject` | `tenants:manage` |  |
| POST | `/api/auth/register` | nothing |  |

### Remediation

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/remediation/actions` | `incidents:read` |  |
| POST | `/api/remediation/actions` | `remediation:propose` |  |
| POST | `/api/remediation/actions/{action_id}/approve` | `remediation:approve` |  |
| POST | `/api/remediation/actions/{action_id}/cancel` | `remediation:propose` |  |
| POST | `/api/remediation/actions/{action_id}/reject` | `remediation:approve` |  |
| POST | `/api/remediation/actions/{action_id}/rerun` | `remediation:approve` |  |
| POST | `/api/remediation/actions/{action_id}/verify` | `remediation:propose` |  |
| GET | `/api/remediation/incidents/{incident_id}/recommendations` | `incidents:read` |  |
| GET | `/api/remediation/settings` | `remediation:settings` |  |
| PUT | `/api/remediation/settings` | `remediation:settings` |  |
| POST | `/api/remediation/settings/test` | `remediation:settings` |  |

### Repairs

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/v1/repairs` | `mappings:read` |  |
| POST | `/api/v1/repairs` | `mappings:repair` | Start a repair. Answers 200 with the earlier repair when the same question was asked before. |
| POST | `/api/v1/repairs/recommendation` | `mappings:read` | Which kind of repair fits, where, and what has to be known first. Stores nothing and costs nothing. |
| GET | `/api/v1/repairs/{repair_id}` | `mappings:read` |  |
| GET | `/api/v1/repairs/{repair_id}/changes` | `mappings:read` |  |
| GET | `/api/v1/repairs/{repair_id}/package` | `mappings:read` | A ZIP with the original, the proposed file, the changes, the checks and a SHA-256 for each file. |

### Reports

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/reports` | `incidents:read` |  |
| GET | `/api/reports/{report_type}` | `incidents:read` |  |

### Sla

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/sla/incidents/{incident_id}` | `incidents:read` |  |
| POST | `/api/sla/incidents/{incident_id}/explain` | `incidents:analyze` | One Claude call, on request. Recorded in the AI usage ledger with purpose impact_explanation. |
| PUT | `/api/sla/incidents/{incident_id}/timeline` | `incidents:resolve` |  |
| GET | `/api/sla/policies` | `incidents:read` |  |
| POST | `/api/sla/policies` | `sla:manage` |  |
| DELETE | `/api/sla/policies/{policy_id}` | `sla:manage` |  |
| PUT | `/api/sla/policies/{policy_id}` | `sla:manage` |  |
| GET | `/api/sla/summary` | `incidents:read` |  |

### Validation

| Method | Path | Needs | Notes |
|---|---|---|---|
| GET | `/api/v1/mappings/{asset_id}/regression-cases` | `mappings:read` |  |
| POST | `/api/v1/mappings/{asset_id}/regression-cases` | `mappings:repair` |  |
| DELETE | `/api/v1/mappings/{asset_id}/regression-cases/{case_id}` | `mappings:repair` | Stop using a case. It is kept, because earlier results were made with it. |
| POST | `/api/v1/repairs/{repair_id}/test` | `mappings:repair` | Add what PowerCenter gave back: an export made after the import, or the session log of a test run. |
| POST | `/api/v1/repairs/{repair_id}/validate` | `mappings:repair` | Run structure, expressions, metadata and regression again. No Claude call. |
| GET | `/api/v1/repairs/{repair_id}/validation` | `mappings:read` |  |
| GET | `/api/v1/validations` | `mappings:read` | Proposed repairs with the newest stored result of each level. |

<!-- end of routes -->
