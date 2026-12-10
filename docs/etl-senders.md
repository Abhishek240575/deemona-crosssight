# Send PowerCenter failure logs to CrossSight automatically

When a session fails, PowerCenter runs a small script that sends the session log to CrossSight.
CrossSight creates the incident and investigates it without anyone uploading a file. The API behind
this is described in [ingestion-api.md](ingestion-api.md).

IICS / IDMC is covered separately: CrossSight will poll the IICS activity log for failed runs through
the existing IICS connector, so nothing has to be installed on the IICS side (next change).

## The two sender scripts

Both are in [`senders/`](../senders) and do the same core job. Copy one of them to every machine that
runs a PowerCenter Integration Service process (for example `/opt/crosssight/`).

| | `crosssight_push.py` | `crosssight_push.sh` |
|---|---|---|
| Needs | Python 3.6+ (standard library only) | POSIX `sh` and curl 7.55+ |
| Linux / UNIX | yes | yes |
| Windows | yes | no |
| Waits for the log to stop growing | yes | yes |
| Uses `<log>.bin` and converts it with `infacmd isp ConvertLogFile` | yes | yes |
| Sends head + tail of logs over 9 MB | yes | yes |
| Retries (timeouts, 429, 5xx; a sleeping free-plan server needs ~1 minute) | yes | yes (curl `--retry`) |
| Keeps undelivered logs and resends them later (`--resend-spool`) | yes | no |
| Same run sent twice creates one incident (idempotency key) | yes | yes |

Both exit 0 even when CrossSight cannot be reached, so a CrossSight outage never changes the status of
your ETL run. Add `--strict` when testing to see failures as a non-zero exit code. Messages go to
standard error, which PowerCenter writes to the session or workflow log.

## One-time setup

1. **Create an ingestion token.** In CrossSight a Tenant Administrator creates a token named after the
   server or environment, for example "PowerCenter PROD". Copy the token; it is shown once.
2. **Store the token on the Informatica server**, readable only by the OS user that runs the
   Integration Service:
   ```sh
   sudo install -d -m 700 -o infa /opt/crosssight
   sudo install -m 600 -o infa /dev/null /opt/crosssight/token
   sudo -u infa sh -c 'cat > /opt/crosssight/token'   # paste the token, then Ctrl-D
   sudo install -m 755 senders/crosssight_push.py senders/crosssight_push.sh /opt/crosssight/
   ```
   Do not put the token in a workflow, a parameter file in version control, or the command line.
3. **Tell the scripts where CrossSight is.** In Informatica Administrator > the Integration Service >
   Processes > Environment Variables, add
   `CROSSSIGHT_URL=https://<your CrossSight API host>` and
   `CROSSSIGHT_TOKEN_FILE=/opt/crosssight/token`, then restart the service. (Or pass `--url` and
   `--token-file` in each command.)
4. **Write text session logs**, so no conversion is needed: on each session (or in the default session
   config object) enable *Config Object > Write Backward Compatible Session Log File*. Without it the
   session log is binary (`<session>.log.bin`); the scripts then convert it with
   `$INFA_HOME/isp/bin/infacmd.sh isp ConvertLogFile` when `INFA_HOME` is set, and otherwise skip it
   with a message.
5. **Test from the server** with a sample log:
   ```sh
   sudo -u infa /opt/crosssight/crosssight_push.py --strict --log samples/powercenter/01_session_db_connection_no_listener.log \
       --platform powercenter --environment TEST --workflow wf_TEST --session s_TEST --run-id test-1
   ```
   It prints `delivered: Waiting for analysis; incident https://...`. Running it again prints
   `delivered (already received)` and creates nothing new.

## Hook it into workflows

### Option A (recommended): a Command task that runs when the session fails

The session has finished, so the log is complete.

1. In Workflow Manager, add a **Command task** after the session, for example `cmd_CROSSSIGHT_s_m_LOAD_DIM_CUSTOMER`.
2. Link the session to it and set the **link condition** to
   `$s_m_LOAD_DIM_CUSTOMER.Status = FAILED`.
3. Command (one line; type the session name, the rest is filled in by PowerCenter):
   ```
   /opt/crosssight/crosssight_push.py --log $PMSessionLogDir/s_m_LOAD_DIM_CUSTOMER.log --platform powercenter --environment PROD --folder DW_LOADS --workflow $PMWorkflowName --session s_m_LOAD_DIM_CUSTOMER --run-id $PMWorkflowRunId
   ```
   `$PMSessionLogDir` is a service process variable. `$PMWorkflowName` and `$PMWorkflowRunId` are
   built-in workflow variables; if your PowerCenter version leaves them unexpanded in Command tasks,
   type the workflow name and leave out `--run-id` (CrossSight then recognises repeats by log content).
4. If the session has its own *Session Log File Name*, use that name instead of `<session>.log`.
5. Keep the workflow's failure behaviour as it is: if the session should fail the parent workflow, it
   still does; the Command task only sends the log.

For several sessions, repeat the Command task per session, or put one Command task behind a Decision
task that checks each session's status.

### Option B: the session's post-session failure command

No workflow change, but PowerCenter may still be writing the session log when the command starts.
Run the script in the background so the session does not wait for it; the script waits up to
`--settle-seconds` (30) for the log to stop growing before sending.

Session > Components > **Post-Session Failure Command** (UNIX):
```
nohup /opt/crosssight/crosssight_push.py --log $PMSessionLogDir/$PMSessionName.log --platform powercenter --environment PROD --folder $PMFolderName --workflow $PMWorkflowName --session $PMSessionName --run-id $PMWorkflowRunId --settle-seconds 60 >/dev/null 2>&1 &
```
`$PMSessionName`, `$PMFolderName`, `$PMWorkflowName` and `$PMWorkflowRunId` are built-in session
parameters. Messages are not visible in the session log in this mode, because the script runs after
it; use Option A when you want them there.

### Windows Integration Service

Use the Python script and Windows paths, for example in a Command task:
```
python D:\crosssight\crosssight_push.py --log $PMSessionLogDir\s_m_LOAD_DIM_CUSTOMER.log --platform powercenter --environment PROD --workflow $PMWorkflowName --session s_m_LOAD_DIM_CUSTOMER --run-id $PMWorkflowRunId
```
and set `CROSSSIGHT_TOKEN_FILE` to a file only the service account can read.

## Logs that could not be delivered

If every attempt fails (CrossSight down, network blocked), the Python script saves the request in
`$TMPDIR/crosssight-spool` (or `CROSSSIGHT_SPOOL_DIR`, directory mode 700; the token is not saved).
Send them later, for example every 15 minutes from the Informatica user's crontab:
```
*/15 * * * * CROSSSIGHT_URL=https://... CROSSSIGHT_TOKEN_FILE=/opt/crosssight/token /opt/crosssight/crosssight_push.py --resend-spool
```
Answers that can never succeed (revoked token, rejected log) are reported and dropped, not retried.

## Network and security

* The server needs outbound HTTPS (443) to the CrossSight API host. Plain `http://` is refused unless
  `--allow-http` is given (for local testing only).
* The token travels only in the `Authorization` header (the shell script passes it to curl through a
  temporary header file with mode 600, so it is not visible in `ps`). Revoke a token in CrossSight
  if a server is decommissioned or the token may have leaked; create a new one and replace the file.
* The log is sent as it is. Session logs can contain table, file and host names and the text of
  failing rows. Make sure sending them to CrossSight is allowed by your data policies.

## What was and was not tested

* Tested automatically (`backend/tests/test_senders.py`): both scripts against a running CrossSight API:
  first delivery and repeat (one incident), head + tail trimming, `.bin` fallback with a stand-in
  `infacmd`, binary log without `infacmd`, revoked/invalid token, server unreachable then resend.
* **Not tested on a real PowerCenter installation**: the Command task and post-session command setup,
  expansion of `$PMWorkflowName` / `$PMWorkflowRunId` / `$PMSessionLogDir` in those commands, real
  binary logs and the real `infacmd isp ConvertLogFile`, and Windows. Try it on a test workflow first;
  the steps above follow Informatica's PowerCenter 10.5 documentation.
