# Known limitations register

As of phase 9 of the [plan](master-spec-plan.md). "Blocks" says what can't honestly start before the item is solved.

## Not proven

Everything has been tested with synthetic files only.

| # | Limitation | Blocks | Solved by |
|---|---|---|---|
| P1 | Claude's answers were scripted in tests. The quality of real analyses and repairs hasn't been measured | Any claim about accuracy | 30 or more real logs with known causes, scored like [the benchmark](benchmark-results.md) |
| P2 | No real PowerCenter export has been read. Exports of other versions may hold elements the reader refuses or lists as unknown | PowerCenter pilot | 3 to 5 real exports |
| P3 | No repaired file has been imported into PowerCenter | PowerCenter pilot | One import and run in a test repository |
| P4 | A real re-export may differ from the proposed file in harmless ways, and the import check would refuse it | PowerCenter pilot | Comparing P3's export and adjusting the check |
| P5 | IICS sign-in, polling and task start ran only against simulated answers | Automatic import from IICS | A non-production organisation |
| P6 | Okta, Entra ID, Slack, Teams and the Resend e-mail service have not been tried for real | Each one's use | One set-up of each |
| P7 | Speed, load and many users at once were not measured | Any performance promise | A load test on the chosen hosting |

## Not built

| # | Limitation | Instead |
|---|---|---|
| B1 | **IDMC mappings:** retrieval, reading, repair, validation, import. Informatica doesn't publish the format inside its exports, and no organisation was available | Log analysis and design advice work for IDMC. Mapping repair is PowerCenter only |
| B2 | Automatic import into PowerCenter | A person imports, and an export proves it |
| B3 | PDF reports and screenshots as logs | Paste the text. Binary PowerCenter logs need a text export |
| B4 | Malware scanning | Type, size and archive limits. Files are never run or written to disk |
| B5 | Comparing source with target rows | The row counts that the log reports |
| B6 | Deleting stored mapping files, or a tenant with all its data. Triggers refuse it, and there is no automatic retention | A tenant can be suspended. Removal needs work in the database. **Settle this before storing personal data** |
| B7 | Automated frontend tests | Screens were checked by hand in a browser |
| B8 | Databricks, Snowflake, Airflow, Talend | Adapters can be added one at a time |

## Limits by design

| # | Limitation | What to do |
|---|---|---|
| D1 | SQL overrides, source filters, reusable objects, mapplets, sources and targets are not repaired. Exports with a CRC value and SAP, PeopleSoft and Siebel mappings are refused | Change those in the Designer |
| D2 | Checks don't cover SQL, `TO_CHAR` formats, unknown functions or the real database tables | They are reported as not checked |
| D3 | A lost port or link that left no trace in the mapping can't be noticed | Compare with an earlier version |
| D4 | A change that answers a described problem but that no check needs is pointed out, not refused | The reviewer reads it |
| D5 | The proposed file can be downloaded for tests, so someone could import it into production outside CrossSight | PowerCenter folder permissions |
| D6 | A tenant with one user can't deploy to production | Add a Change Approver |
| D7 | Dependency reports know only what is stored in CrossSight, and match tables by name | Upload the neighbouring mappings |
| D8 | Redaction can't recognise a password written in free text without a label | Don't log passwords |
| D9 | Incident logs are not encrypted by CrossSight itself, only by the database host. Mapping files and passwords are | Choose hosting with encryption at rest |
| D10 | Tenant separation rests on the application's queries and, for mappings, foreign keys. PostgreSQL row-level security is not used | The route test, and no direct database access for others |
| D11 | The request limit counts inside one process, and by address only from a header when nobody is signed in | A limit at the proxy when more instances run |
| D12 | `/docs` and `/openapi.json` are open. They show routes, not data | Block both at the proxy if that is unwanted |

## Operation

| # | Limitation | What to do |
|---|---|---|
| O1 | Free hosting sleeps, has 512 MB of memory and no backup beyond 6 hours | Paid plans and a daily dump before a pilot |
| O2 | Losing `CROSSSIGHT_ENCRYPTION_KEY` makes stored mappings and backups unreadable | Keep a copy elsewhere |
| O3 | No monitoring or alerts about CrossSight itself | Point an uptime check at `/api/health`. It keeps a free database awake, see [neon-database.md](neon-database.md#free-plan-limits) |
