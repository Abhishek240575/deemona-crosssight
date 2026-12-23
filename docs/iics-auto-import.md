# Investigate failed IICS runs automatically

CrossSight checks an IICS / IDMC org's activity log for failed runs and investigates each new one
automatically. Nothing is installed in IICS and no taskflow changes are needed: it uses the IICS
connector you already set up on the Integrations page.

## Switch it on

1. Integrations > your IICS connector > **Automatic import** > choose how often to check (5 to 1440
   minutes, default 10) > **Switch on**. Needs a role that may manage connectors.
2. From then on, every run that **fails after it was switched on** is imported, and its investigation
   starts on its own. Earlier failures are not imported automatically; use *Load failed jobs* and
   *Import* for those.
3. **Check now** polls straight away instead of waiting for the next check. The card shows when it last
   checked, how many new failures it found, and the last error (for example a wrong password).

## How it works

* Uses only the documented IICS Platform REST API v2 calls the connector already uses: log in, read the
  activity log (newest `CROSSSIGHT_IICS_POLL_ROWS` = 200 entries), read the session log of each new
  failed run, log out. Activity log states 2 (warnings/errors) and 3 (failed) count as failures.
* If a run has no session log, the activity log's error message is used as the evidence.
* Each run is imported once (key `iics:<connector>:<activity log id>`); runs already imported by hand
  are skipped.
* The investigation follows the same rules as pushed logs (see [ingestion-api.md](ingestion-api.md)):
  no Claude call when the log shows no error, the same error within 24 hours is linked to the earlier
  incident instead of being analysed again, and the tenant's monthly automatic-analysis budget applies.
  Imported runs appear in the ingestion list with the connector as their source.
* Each import is in the audit log (`ingest.iics_imported`, actor `connector:<name>`), as are switching
  automatic import on or off and *Check now*.

## Limits

* IICS sends no documented notification that CrossSight could receive when a job fails, so CrossSight
  polls. A failure shows up in CrossSight within one check interval.
* Each check reads the newest 200 activity log entries. If more than 200 runs (failed or not) finish
  between two checks, the older failures are not imported automatically; shorten the interval for very
  busy orgs, or import those by hand.
* Each check signs in to IICS once with the connector's user. Use a dedicated IICS user with read access
  to the activity log.
* On Render's free plan the API sleeps after 15 minutes without requests, and nothing is checked while
  it sleeps. For automatic import to run around the clock, the API must stay awake (a paid instance, or
  an uptime monitor calling `/api/health`). That also keeps the database awake, which is more than Neon's
  free plan allows in a month; see [neon-database.md](neon-database.md#free-plan-limits).
* Not tested against a real IICS org: the tests answer the IICS calls with a stand-in that follows
  Informatica's API reference.
