# The CrossSight database on Neon

CrossSight stores everything in one PostgreSQL database. `render.yaml` runs the API and website on
Render and expects the database on [Neon](https://neon.com). One setting connects them:
**`CROSSSIGHT_DATABASE_URL`** on `crosssight-api`.

- **New installation:** do [Create the Neon database](#1-create-the-neon-database), then follow
  [deploy-render.md](deploy-render.md).
- **Existing installation with data on Render Postgres:** follow all the steps below. Allow about
  30 minutes, with CrossSight offline for part of it.

## 1. Create the Neon database

1. Sign in at https://console.neon.tech and create a project:
   - **Postgres version: 16**, the same as the Render database.
   - **Region: AWS US West (Oregon)**, next to Render's default region. If your Render services run
     elsewhere, pick the closest one. The region cannot be changed later.
2. Create a database named `crosssight` in the project (or use the default one).
3. In the compute settings, set the **maximum size to 0.25 CU**. That makes the free allowance last
   longest (see [Free plan limits](#free-plan-limits)).
4. Click **Connect**, choose the database, turn **Connection pooling off**, and copy the connection
   string. It looks like this:

   ```
   postgresql://USER:PASSWORD@ep-example-123456.us-west-2.aws.neon.tech/crosssight?sslmode=require&channel_binding=require
   ```

This string contains the password. Paste it only into Render and your own terminal, never into the
repository.

## 2. Merge the Neon change before switching

The older `render.yaml` sets `CROSSSIGHT_DATABASE_URL` to the Render database on every Blueprint sync,
which would undo the switch. So the version that expects Neon must be on the deployed branch first.

Merging it should not move or delete anything. Render's documentation says that a database removed from
the file is not deleted, and that existing variable values are kept. After the merge, wait for the deploy to
finish and check that CrossSight still opens with your existing incidents. If the API reports a
database error, set `CROSSSIGHT_DATABASE_URL` to the Render database's **Internal Database URL**.

## 3. Copy the data

You need the PostgreSQL 16 (or newer) command-line tools: `pg_dump`, `pg_restore` and `psql`. With
Docker you can get a shell that has them:

```bash
docker run --rm -it -v "${PWD}:/work" -w /work postgres:16 bash
```

1. In the Render Dashboard open **crosssight-api > Settings** and **suspend** the service, so nothing is
   written during the copy. ETL servers cannot deliver logs while it is suspended.
2. In the same terminal, set both addresses. Keep the single quotes. The Render one is the
   **External Database URL** on the `crosssight-db` page; the Neon one is from step 1.

   ```bash
   export OLD_DB='postgresql://...render.com/crosssight'
   export NEW_DB='postgresql://...neon.tech/crosssight?sslmode=require&channel_binding=require'
   ```

3. Copy:

   ```bash
   pg_dump "$OLD_DB" --format=custom --no-owner --no-acl --file=crosssight.dump
   pg_restore --dbname="$NEW_DB" --no-owner --no-acl --single-transaction crosssight.dump
   ```

   This only reads the Render database. The restore is all or nothing: if it reports an error, Neon is
   left as it was. "Already exists" means the Neon database is not empty; create a fresh one and
   use its connection string.

4. Compare the row counts. No output from `diff` means they match.

   ```bash
   cat > counts.sql <<'SQL'
   SELECT table_name,
          (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM public.%I', table_name),
                                               false, true, '')))[1]::text AS rows
   FROM information_schema.tables
   WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
   ORDER BY table_name;
   SQL
   psql "$OLD_DB" -f counts.sql > old.txt
   psql "$NEW_DB" -f counts.sql > new.txt
   diff old.txt new.txt && cat new.txt
   ```

`crosssight.dump` holds all your incidents and accounts. Keep it somewhere private as a backup.

## 4. Switch the API to Neon

1. **crosssight-api > Environment**: set `CROSSSIGHT_DATABASE_URL` to the Neon connection string.
   Change nothing else. In particular keep `CROSSSIGHT_ENCRYPTION_KEY` and `CROSSSIGHT_SECRET_KEY`:
   stored connector passwords can only be read with the same encryption key.
2. Save, and **resume** the service. If Render does not let you save while the service is suspended,
   resume it first and save straight after.
3. Sign in, check that your incidents are there, and upload a test log. In the Neon console, the
   new incident should appear in the `incidents` table.

**Going back:** set `CROSSSIGHT_DATABASE_URL` to the Render database's Internal Database URL. Anything
recorded after the switch stays on Neon only.

Once you are happy with Neon, delete `crosssight-db` in the Render Dashboard. If you leave it, the free
database expires 30 days after it was created and Render deletes it after a 14-day grace period.

## Free plan limits

From [neon.com/docs/introduction/plans](https://neon.com/docs/introduction/plans), December 2026:

| | Neon Free |
|---|---|
| Expiry | None stated |
| Storage | 1 GB per project; writes that need more space fail |
| Compute | 100 CU-hours per project per month, then the database is **suspended until the next month** |
| Data transfer | 5 GB per month, then suspended in the same way |
| Undo window | Restore to any point in the last 6 hours, plus 1 manual snapshot |
| Sleep | After 5 minutes without activity; it wakes on the next query |

**Compute is the limit to watch.** The API checks for waiting work every 15 seconds, so the database
stays awake whenever the API is awake. At 0.25 CU, 100 CU-hours is about 400 hours a month. That is
plenty while the free API sleeps between uses, but **an API that is awake around the clock (a paid Render
instance or an uptime monitor) needs about 180 CU-hours and would run out after about 17 days**. In that
case use Neon's Launch plan: at $0.106 per CU-hour that is about $19 a month, plus $0.35 per GB of
storage.

Six hours of history is not a backup. Run the `pg_dump` command from step 3 against Neon now and then
and keep the file.

## How CrossSight connects

- **Pooled or direct.** The direct string (no `-pooler` in the host name) is recommended: there is one
  API process and it keeps its own small pool. The pooled string also works. CrossSight then turns off
  prepared statements, which are unsafe across pooled connections, and runs schema migrations over the
  direct address, which it derives by removing `-pooler`.
- **Encryption.** Neon only accepts TLS. If `sslmode` is missing from a Neon address, CrossSight adds
  `sslmode=require`.
- **Extensions.** CrossSight needs `pg_trgm`, which Neon supports. The first migration creates it. It does
  not use `pgvector`.
- **Migrations** run when the API starts, as before.
