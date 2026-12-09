# Deploying CrossSight on Render

`render.yaml` at the repository root is a Render Blueprint. It creates three resources:

| Resource | Type | Plan in `render.yaml` |
|---|---|---|
| `crosssight-db` | Render Postgres 16 | `free` |
| `crosssight-api` | Python web service (FastAPI) | `free` |
| `crosssight-web` | Node web service (Next.js) | `free` |

The Blueprint is set up as a **free trial**: Render charges $0 for these three resources. You only
pay for Claude API usage (Claude Opus 5.5 is $4 per million input tokens and $20 per million output
tokens; one analysis is typically a few US cents to about $0.20).

### Free-tier limits (from render.com/docs/free, December 2026)

- **The database expires 30 days after it is created.** Render then gives a 14-day grace period to
  upgrade it to a paid plan; after that the database and every incident in it are deleted.
- **Free databases have no backups** and a fixed 1 GB of storage. One free database per workspace.
- **The website and the API sleep after 15 minutes without requests.** The next visit shows a
  loading page for about a minute while they wake (the website and the API each wake on their own,
  so the first page load after a quiet spell can take a little longer).
- **750 free instance hours per workspace per month**, shared by both services. Sleeping time does
  not count, so normal trial use stays well inside it; if they run out, free services are suspended
  until the next month.
- An analysis runs for a minute or two inside the API while the incident page is open and polling,
  which keeps the API awake. If you close the page straight after uploading, the analysis normally
  still finishes, but a service that falls asleep mid-analysis would leave the incident on
  "analysing"; use *Re-run analysis* if that happens.

Do not keep incidents you need on the free database.

### Moving to paid plans later

Change the three `plan: free` lines in `render.yaml` to the paid plans noted next to them
(`0.1c-256mb` for the database, about $6/month plus $0.30/GB storage; `0.5c-512mb` for each
service, $7/month each; roughly $20/month in total), or change each resource's instance type in
the Render Dashboard. Upgrade the database **before** the 30-day expiry (or within the 14-day grace
period) to keep its data.

## Steps

1. **Merge the code into `main`** (or pick the branch in step 4).
2. **Sign in to Render** at https://dashboard.render.com with GitHub, and allow Render to access
   the `deemona-crosssight` repository (Render asks the first time; you can also do it under
   Account Settings > GitHub).
3. **Get a Claude API key** from https://console.anthropic.com (Settings > API keys).
4. In the Render Dashboard choose **New > Blueprint**, select `deemona-crosssight` and the branch.
   Render reads `render.yaml` and lists the database and the two services.
5. Render asks for **`ANTHROPIC_API_KEY`**: paste the key. It is stored as a secret in Render, not in
   the repository.
6. Click **Apply** (or **Deploy Blueprint**). The first deploy takes a few minutes. The database comes
   up first, then the API (which creates its tables and the `pg_trgm` extension on start), then the UI.
7. Open **crosssight-web** in the Dashboard and click its `https://crosssight-web-....onrender.com`
   address. Upload a log on *Investigate a log* to check that everything works end to end.

The services find each other automatically: the UI is built with the API's public address, and the
API allows requests from the UI's address.

## IICS connectors

For each IICS org you want to pull failed jobs from:

1. In the Dashboard open **crosssight-api > Environment**, add a variable such as
   `IICS_PROD_PASSWORD` with the IICS password, and save (the service restarts).
2. In CrossSight open **IICS connectors**, add a connector with your POD login URL
   (for example `https://dm-us.informaticacloud.com`), the username, and the variable name
   `IICS_PROD_PASSWORD`. Click **Test login**.

The IICS user only needs to read the activity log and session logs.

## Before real use

- Move off the free plans (see above).
- **There is no login yet.** Anyone with the `onrender.com` address can open the app. Until
  authentication is added, keep the address private, or protect it (for example Cloudflare Access
  in front of a custom domain).
- Logs can contain host names, user names and data values. They are stored in the Render database,
  and the selected evidence is sent to the Claude API.
- Turn on database backups that match your needs (the paid Postgres plans include point-in-time
  recovery; see Render's Postgres docs).

## Changing things later

- Pushing to the deployed branch redeploys both services automatically.
- `ANTHROPIC_API_KEY` and IICS passwords are edited under each service's **Environment** tab.
- If you rename a service in the Dashboard, the services' addresses change. Redeploy `crosssight-web`
  so it is rebuilt with the API's new address.
