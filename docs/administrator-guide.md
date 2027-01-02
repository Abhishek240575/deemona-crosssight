# Administrator guide

For the person who installs and runs CrossSight, and for tenant administrators.

## Install

| Where | Guide |
|---|---|
| Render and Neon | [deploy-render.md](deploy-render.md), then [neon-database.md](neon-database.md) |
| One machine, with Docker | "With Docker Compose" in the [README](../README.md#with-docker-compose) |
| For development | [developer-guide.md](developer-guide.md) |

Needed: PostgreSQL 14 or newer with `pg_trgm`, a Claude API key, and HTTPS in front of both services. The two keys below must each be
long random values (at least 32 characters).

| Setting | Why it matters |
|---|---|
| `CROSSSIGHT_ENCRYPTION_KEY` | Encrypts stored passwords and mapping files. **Keep a copy outside the server. Without it, stored mapping originals and backups are lost.** |
| `CROSSSIGHT_SECRET_KEY` | Signs sessions. Changing it signs everyone out. |
| `CROSSSIGHT_DATABASE_URL` | The database |
| `ANTHROPIC_API_KEY` | Without it, logs are parsed and stored but not analysed |
| `CROSSSIGHT_BOOTSTRAP_ADMIN_EMAIL`, `..._PASSWORD` | The first Super Administrator. Remove both after the first sign-in |
| `CROSSSIGHT_CORS_ORIGINS`, `CROSSSIGHT_FRONTEND_URL` | The website's address |

Every other setting has a default and a comment in `backend/app/config.py`.

## First day

1. Sign in, create the customer's tenant under **Administration**, pick it in the top bar and add its Tenant Administrator.
2. Connect [single sign-on](deploy-render.md#single-sign-on-with-okta-or-microsoft-entra-id-per-customer), or add users by hand.
3. Give at least two people a role that can approve. Production deployments need someone other than the person who asked, and high-risk
   ones need two approvers.
4. Create an ingestion token for the ETL servers ([etl-senders.md](etl-senders.md)), or an IICS connector.
5. Set up PowerCenter folder permissions so that only the release person can import into production. CrossSight can't stop an import
   that someone does outside it.

## Limits on cost and load

| Setting | Default | Limits |
|---|---|---|
| `CROSSSIGHT_MANUAL_ANALYSIS_MONTHLY_TOKENS` | 2,000,000 per tenant | Analyses and repairs that people start |
| `CROSSSIGHT_AUTO_ANALYSIS_MONTHLY_TOKENS` | 1,000,000 per tenant | Analyses of pushed and polled logs |
| `CROSSSIGHT_ASSISTANT_MONTHLY_TOKENS` | 500,000 per tenant | The assistant. Can be set per tenant on the AI usage page |
| `CROSSSIGHT_API_RATE_PER_MINUTE` | 300 | Requests of one person, or of one address without a sign-in |
| `CROSSSIGHT_INGEST_RATE_PER_MINUTE` | 30 | Logs pushed with one token |
| `CROSSSIGHT_MAPPING_STORAGE_MB_PER_TENANT` | 100 | Stored mapping files |

Budgets start again on the 1st of the month (UTC). **Administration > AI usage and cost** shows what was used.

## Backups

Back up two things, and keep them apart: the **database** and the **encryption key**.

```bash
pg_dump --format=custom --no-owner --file=crosssight-$(date +%F).dump "$DATABASE_URL"
```

Use the direct connection string. The dump holds customer logs, so store it encrypted. Try a restore into an empty database before the
pilot and after every larger change:

```bash
pg_restore --dbname="$EMPTY_DATABASE_URL" --no-owner --no-acl --single-transaction crosssight-2027-01-02.dump
```

Then start an API against the copy with the same encryption key, open a mapping version and download its original. That step proves that
both parts of the backup fit together.

## Update, and go back

1. Take a backup.
2. Deploy the new code. Migrations run when the API starts. Check `/api/health` and the API log.
3. To go back, deploy the previous commit. Migrations so far only add tables and columns, so leave the database as it is. Release notes say
   so if that ever changes.
4. **Don't run `alembic downgrade` to go back.** It drops the tables of that migration with everything in them: mapping originals
   (`0018`), validation evidence (`0021`), approvals and deployment history (`0022`). Use it only on an empty or copied database.

## Put a PowerCenter mapping back

Nothing is rolled back automatically.

1. Open the deployment and choose **Rollback plan**. It names the backup, its SHA-256 and the folder.
2. Ask for a rollback. It is a deployment of its own and needs its own approval.
3. Start it with a fresh export of production, import the backup by hand, and upload an export made afterwards.

If CrossSight is unavailable, use the export you took before the import. Keep that file until the deployment has been accepted.

## Regular checks

| When | What |
|---|---|
| Daily | **Ingestion** for failed jobs, **Deployments** for any that were started and never confirmed |
| Weekly | AI usage, refused actions in the audit log, database size |
| Monthly | A restore test, users who left, expiry of SSO client secrets, tokens that are no longer used |

## When something is wrong

| Sign | Look at |
|---|---|
| Nobody can sign in | API log: is the first administrator missing? Has `CROSSSIGHT_SECRET_KEY` changed? |
| "Cannot be decrypted" | The encryption key was replaced. Put the old one back as `new-key,old-key` |
| An analysis stays queued | API log for the worker, then the month's token budget |
| HTTP 429 | The message says whether it is the request limit or a token budget |
| A change approval disappeared | The file or a later validation changed. Validate again and ask for a new approval |
| The first page takes a minute | The free Render plan was asleep |
