# Deploying CrossSight on Render

`render.yaml` at the repository root is a Render Blueprint. It creates three resources:

| Resource | Type | Default plan | Approx. cost |
|---|---|---|---|
| `crosssight-db` | Render Postgres 16 | `0.1c-256mb` | $6/month + $0.30 per GB of storage |
| `crosssight-api` | Python web service (FastAPI) | `0.5c-512mb` | $7/month |
| `crosssight-web` | Node web service (Next.js) | `0.5c-512mb` | $7/month |

That is roughly **$20–21 a month** on Render's free Hobby workspace, plus Claude API usage
(Claude Opus 5.5 is $4 per million input tokens and $20 per million output tokens; one analysis
usually uses tens of thousands of tokens, so a few US cents to about $0.20 each).
Prices from render.com/pricing as of December 2026; check before you deploy.

To try it for free, change the `plan` values to `free`. Free web services sleep after a period
without traffic (the first request then takes up to a minute, and an analysis running at that moment
can be lost), and free Postgres databases are time-limited, so do not keep real incidents on them.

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
