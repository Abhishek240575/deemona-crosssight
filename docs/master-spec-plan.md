# Master spec v2.0: architecture assessment and implementation plan

Covers steps 1 to 5 of the master specification (inspect, gap analysis, reusable modules, database changes,
plan). Nothing in this document has been built yet. Assessed at commit `db7374c` on 2 January 2027.

## 1. Summary

- **Product 1 (incident investigator) largely exists. Product 2 (mapping repair) is mostly new. Product 3
  (reliability) is partly there.** The app can be extended in place; nothing needs rebuilding.
- **Informatica's documented APIs allow most of the repair loop.** They cover finding, exporting and importing
  mappings, including packages that were changed after export. There is no documented API that validates a whole
  mapping, and we found no published description of the file format inside an exported mapping.
- **So the repair engine should edit the original export in place**, changing only the affected values. It should
  never generate a mapping file from nothing. This also satisfies the spec's ban on invented structures.
- **The plan is 126 developer days, about ₹4.41 lakh** at the ₹3,500 per day used in the project's earlier plan. That
  is inside the ₹4.5 lakh target, and about 25 weeks for one developer, slightly over the spec's 20 to 24 weeks.
- **The largest risk is access.** Without a non-production IDMC organisation and a few real mapping exports, the
  IDMC parts can be built only against simulated responses and cannot be called working.

## 2. Where the spec and the application differ

| The spec assumes | What exists | Proposal |
|---|---|---|
| Existing n8n workflows | None in the repository. The earlier n8n version was deliberately not carried over. | Leave n8n out. Background jobs already run inside the API. |
| Existing object storage | None. Logs are stored in PostgreSQL. | Store mapping artifacts in PostgreSQL, encrypted and size-limited. Revisit if storage limits are reached. |
| Tailwind CSS | One plain stylesheet (`frontend/app/globals.css`) | Keep it. Adding Tailwind would restyle the app for no functional gain. |
| pgvector "where useful" | `pg_trgm` text similarity | Keep `pg_trgm`. Nothing in the plan needs vectors. |
| Routes under `/api/v1/` | Routes under `/api/`, plus `/api/ingest/v1/` | Put new endpoints under `/api/v1/` and add v1 aliases for the incident routes. Old routes keep working. |
| Roles: Administrator, ETL Developer, ETL Lead, Approver, Auditor | Five other roles, used by SSO group mapping | Keep the existing roles and add one, Approver (section 7). |
| Existing IDMC connectivity | Login, activity log, session log and task start only, tested against simulated responses | Extend the connector with the documented version 3 endpoints. |
| Confidence value on each root cause | Evidence status in words (confirmed, probable, possible, insufficient) | Keep words. Percentages were ruled out earlier in the project. |

## 3. Current state

**Backend:** FastAPI, SQLAlchemy and PostgreSQL, one deployable service, 15 Alembic migrations applied at start-up.
**Frontend:** Next.js 16 and React 19, 14 sidebar sections. **Hosting:** Render free plan, with Neon as the
documented database. **Tests:** all 292 backend tests pass at this commit on PostgreSQL 16. There are no frontend
tests; CI only checks that the frontend builds.

### Gap by engine

| Spec engine | Today | Missing |
|---|---|---|
| 1. Log intelligence | Text logs for PowerCenter and IDMC, evidence with exact line ranges, error codes, run facts, row counts, automatic push and polling | CSV, JSON, XML, PDF, screenshots and ZIP as distinct inputs; failed transformation, port, expression, parameter file and reject file as fields; secret redaction |
| 2. Root cause analysis | Evidence-first analysis, citation checks, alternatives, feedback and re-investigation | Repair requirement, tracked validation steps. **Being built in the separate evidence-based RCA work; not planned here.** |
| 3. Mapping intelligence | PowerCenter XML parsing (fields, expressions, links, sessions) | IDMC retrieval and parsing; Router groups, default values and mapping variables; versions; the original file is not kept |
| 4. Mapping repair | Design advice (datatype, precision, length) and PowerCenter to IDMC migration checks | Repairs as concrete changes, expression parser, before-and-after comparison |
| 5. Validation | Checks on the log and definition only | All five validation levels as recorded results |
| 6. Performance | None | All |
| 7. Dependencies and impact | SLA and business impact per pipeline | Asset dependencies |
| 8. Remediation and deployment | Propose, approve, execute, verify, audit; second person required for production retries | Mapping deployment, approval tied to a file hash, rollback plan |

### Benchmark incidents today

One synthetic log line was written for each of the four benchmark errors and run through the current parser, without
calling Claude. These are not real customer logs.

| Case | Error code found | Category | Not extracted |
|---|---|---|---|
| CS-001, CS-002 | `WRT_8004` | `unknown` | Reject-file path |
| CS-003 | `CMN_1053` (the code used in the synthetic line) | Configuration or parameter | Parameter file name |
| CS-004 | `TE_7002` | Configuration or parameter, because the line contains `$$` | Port, transformation, expression |

### Problems found while inspecting

1. **An interrupted manual analysis stays stuck.** Manual analyses run in the web process. If it restarts, the incident
   stays "analyzing", and the re-run endpoint refuses it with a 409. Nothing resets it. Automatic analyses recover
   because they use the leased job queue.
2. **Logs go to Claude without removing secrets.** A password in a log line would be sent.
3. **Manual analyses have no monthly limit.** The assistant and automatic analyses do.
4. **Tenant separation depends on each query filtering correctly.** There is no second check in the database.
5. **Mapping uploads belong to one incident and the file is discarded**, so there is no original to repair or restore.
6. **Housekeeping:** 40 stale generated files under `backend/build/` are in Git, and parts of the README still
   describe SSO, roles and the AI Assistant as not built.

## 4. What Informatica documents

Read from the public documentation, not tested against a live organisation.

| Need | Documented | Consequence |
|---|---|---|
| Find assets and dependencies | Yes: [`GET /public/core/v3/objects`](https://onlinehelp.informatica.com/IICS/prod/admin/en/tt-cloud-rest-api/Objects.html) and `/objects/<id>/references` (`uses`, `usedBy`) | Supports search and impact analysis. |
| Export a mapping | Yes: [`POST /public/core/v3/export`](https://onlinehelp.informatica.com/IICS/prod/admin/en/tt-cloud-rest-api/Exporting_objects.html), then download the ZIP | Source of the original artifact. |
| Read a mapping's ports and expressions | The [mapping resource](https://onlinehelp.informatica.com/IICS/prod/CDI/en/tt-cloud-rest-api/Mappings.html) is read-only and lists transformation names, types and advanced properties, with no mention of ports or expressions | Ports and expressions must come from the export. |
| Format inside the export | The documentation says each asset is [its own ZIP with metadata and a JSON file](https://docs.informatica.com/ipaas/application-integration/current-version/asset-management/asset-migration/asset-export/export-files.html). We found no published schema | Needs real exports to learn from. Unknown structures must stop the repair. |
| Import a changed mapping | Yes: [`POST /public/core/v3/import/package`](https://onlinehelp.informatica.com/IICS/prod/admin/en/tt-cloud-rest-api/Importing_objects.html), with `relaxChecksum` for modified packages | Deployment is possible. Whether an edited mapping opens and runs must be proved in a test organisation. |
| Validate an expression | Yes: [`POST /saas/api/v2/expression/validate`](https://onlinehelp.informatica.com/IICS/prod/CDI/en/tt-cloud-rest-api/Validating_expressions.html), against one connection object | Useful but narrow. Its handling of mid-mapping ports and parameters is undocumented. |
| Validate a whole mapping | Not in the [Data Integration resource list](https://onlinehelp.informatica.com/IICS/prod/CDI/en/tt-cloud-rest-api/Data_Integration_resource_quick_reference.html). Mappings return a `valid` field | Platform validation means importing into non-production, then reading the import result and `valid`. |

PowerCenter has no REST API for importing. The plan produces a corrected XML file that an engineer imports with
Informatica's own tools.

## 5. Modules to reuse

| Existing module | Use in the upgrade |
|---|---|
| `mapping/definition.py`, `mapping/powercenter_xml.py` | Starting point for the canonical model and the PowerCenter adapter |
| `mapping/design.py`, `mapping/migration.py` | Metadata validation rules and repair suggestions |
| `connectors/iics.py`, encrypted connector credentials | Base of the IDMC adapter |
| `services/remediation.py` | Pattern for approval, second-person rule, execution trail and verification |
| `services/ingestion.py` worker | Background jobs with leases and retries. Generalise it rather than add a queue service |
| `security/` (permissions, audit, encryption, SSO) | Unchanged, with new permissions added |
| `analysis/` Claude client, citation checks, usage ledger | Shared by every repair task, each with its own prompt and recorded purpose |
| `services/sla.py`, `services/patterns.py` | Business impact and recurring failures for Product 3 |

## 6. Target design

```
log -> analysis (repair requirement) -> original mapping version (kept unchanged, SHA-256)
    -> canonical model and graph -> proposed changes (Claude suggests, Python checks)
    -> in-place edit of the original file -> proposed version (new SHA-256)
    -> validation V1 to V3 -> import to non-production: V4, V5
    -> human approval of that exact hash -> deployment -> export again and compare -> audit
```

- **Canonical model** (`app/mapping/model.py`): platform-neutral objects for the 14 types in the spec. Each keeps its native
  identifier and its location in the original file. Anything the parser does not recognise is kept and reported.
- **Adapters** (`app/mapping/adapters/idmc/`, `powercenter/`): each has its own parser, in-place editor and rules. The
  IDMC files follow the responsibilities listed in the spec, merged where a file would hold only a few lines.
- **Repair as a list of changes:** for example "transformation X, port Y, expression from A to B". Claude returns changes in
  that form only. Python rejects unknown objects, a wrong "before" value, or edits outside the affected area.
- **Preservation check:** parsing and writing with no changes must return an identical file. After a repair, the differences
  must equal the approved list exactly. If either check fails, no artifact is offered.
- **Honest validation states:** each level records `passed`, `failed`, `not_run` or `not_available`. V4 and V5
  cannot pass without a stored platform response.
- **Logical agents** are prompts and schemas over the one Claude client, not separate deployments. Redaction runs before every call.

## 7. Database changes

All changes add to the schema. Existing tables and records stay. Migration `0016` belongs to the RCA work, so this plan
starts at `0017`, and numbers may shift with merge order.

| Migration | Tables | Notes |
|---|---|---|
| 0017 | `background_jobs`; role and permission support | Recoverable jobs for manual analyses and repairs. Not in the spec's list |
| 0018 | `mapping_assets`, `mapping_versions` | Versions hold the encrypted original, proposed or re-exported file with its SHA-256. A trigger blocks changes, as on the audit log |
| 0019 | `mapping_transformations`, `mapping_ports`, `mapping_links`, `mapping_parameters`, `mapping_dependencies` | Searchable copy of each version's model. Parameter names are stored, and values only if authorised |
| 0020 | `mapping_repair_jobs`, `mapping_repair_changes` | Links to incident and analysis; records model, prompt version, evidence references |
| 0021 | `mapping_validation_results`, `mapping_test_runs`, `mapping_regression_cases` | One row per validation level and run, with the platform response |
| 0022 | `deployment_approvals`, `deployment_jobs`, `deployment_audit` | Approval stores version, SHA-256, environment, reviewer, time and comments. `deployment_audit` is append-only |

- Every new table carries `tenant_id`. Composite foreign keys stop a row pointing at another tenant's data.
- Mapping definitions already uploaded to incidents stay readable. Their original files were not kept, so they must be
  uploaded again before a repair.
- Deleting an incident does not delete mapping versions, approvals or deployments.

**Roles.** Tenant Administrator acts as Administrator, Data Engineering Analyst as ETL Lead, ETL Operations
Operator as ETL Developer, and Read-only Auditor as Auditor. A new Approver role can approve deployments. The author
of a repair can never approve it for production, and high-risk production changes need two approvers.

## 8. Phased plan

The phases follow the spec's roadmap. Each ends with a working application, passing tests, and a report of files, migrations,
API and screen changes, results and limitations. Days are planning estimates for one developer, not measurements.

| Phase | Delivers | Migrations | Done when | Days | Cost (₹) |
|---|---|---|---|---:|---:|
| 1. Foundation | Fixes for problems 1, 2, 3 and 6; recoverable jobs; new permissions; ZIP, CSV, JSON and XML log inputs; mapping fields from logs | 0017 | An interrupted analysis recovers; planted secrets never reach a Claude request | 10 | 35,000 |
| 2. IDMC retrieval and storage | Version 3 login, search, dependencies, export; package inspection; original files kept and hashed | 0018 | A mapping can be fetched or uploaded and returned byte for byte | 16 | 56,000 |
| 3. Canonical model and graph | Model, both parsers, graph checks, Mapping Intelligence screen | 0019 | Unchanged write gives an identical file on every fixture | 18 | 63,000 |
| 4. Expression and configuration repair | Informatica expression parser and function catalogue, repair decision rules, change lists, Repair Centre screen | 0020 | All ten synthetic faults give a correct or safely refused repair | 22 | 77,000 |
| 5. Complete reconstruction | Multi-component repairs, in-place writers, versioned repair package | none | Differences equal the approved list; missing metadata stops the repair | 14 | 49,000 |
| 6. Validation and regression | V1 to V5, regression cases, report, Validation Centre screen | 0021 | No level can show "passed" without a stored result | 16 | 56,000 |
| 7. Approval and deployment | Approval, import, verification, restoration plan, Approval and Deployment screens | 0022 | Changing one byte cancels the approval; unapproved deployment is impossible in tests | 16 | 56,000 |
| 8. Performance and impact | Rule-based design findings, dependency reports | none | Every report lists what it could not see | 6 | 21,000 |
| 9. Security and pilot | Tenant-separation and prompt-injection tests, guides, limitations register, readiness assessment | none | Full benchmark run and published with actual scores | 8 | 28,000 |
| **Total** | | | | **126** | **4,41,000** |

The RCA work supplies the repair requirement that phase 4 reads. Phases 1 to 3 do not wait for it, but must merge after
it or adapt to its changes.

### Budget limits

₹59,000 remains below the ₹5 lakh ceiling. It has to cover contingency and running costs such as Claude usage and hosting, which
are not in the table. To stay inside it, these items are reduced or postponed:

| Item | In this plan | Later |
|---|---|---|
| PDF and screenshot logs | Not included | Transcription marked as unverified, with human confirmation |
| Malware scanning | File type, size, archive depth and expansion limits | A scanning service, which needs paid hosting |
| Source-to-target reconciliation | Row counts reported by the run | Direct comparison of customer data, which needs database access |
| PowerCenter deployment | Corrected XML for manual import | Automated import through customer-hosted tools |
| Performance benchmarks | Findings without claimed gains | Measured comparisons in a customer environment |
| Databricks, Snowflake, Airflow, Talend | Adapter interface only | One adapter at a time |

## 9. Risks

| Risk | Handling |
|---|---|
| The IDMC export format is undocumented and may change | Learn from real exports, check the format on every read, refuse unknown structures |
| An edited package may be rejected or behave differently in IDMC | Prove one small edit end to end in non-production during phase 2, before building phases 4 to 7 |
| Free hosting sleeps when idle and has limited memory and storage | Jobs resume after a restart; cap artifact size; review hosting before a pilot |
| Accuracy targets need real, labelled logs | Report scores per dataset, and keep synthetic and customer results separate |
| The expression parser cannot cover every function at first | Unknown functions are reported as "not checked", never as valid |

## 10. What is needed from the project owner

1. Approval of this plan, or changes to it.
2. Access to a **non-production IDMC organisation**, with a user allowed to export, import and run mappings. Credentials are
   entered in the app's Integrations screen, never in chat or Git.
3. **Three to five mapping exports** without sensitive content: one simple, one with a Lookup and Joiner, one with a Router.

If item 2 or 3 is not available, work can start with phase 1 and the PowerCenter side of phases 2 and 3, using exported XML.
The IDMC parts would then stay marked as unproven.
