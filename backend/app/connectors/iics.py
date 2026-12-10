"""IICS / IDMC retrieval through the documented Platform REST API version 2.

Endpoints used (Informatica "REST API Reference > Platform REST API version 2 resources"):
  POST {login_url}/ma/api/v2/user/login                         -> icSessionId, serverUrl
  GET  {serverUrl}/api/v2/activity/activityLog?rowLimit=&offset= -> completed job entries
  GET  {serverUrl}/api/v2/activity/activityLog/{id}              -> one entry
  GET  {serverUrl}/api/v2/activity/activityLog/{id}/sessionLog   -> the job's session log text
  POST {login_url}/ma/api/v2/user/logout
  POST {serverUrl}/api/v2/job                                   -> start a task (remediation retry, after approval)
  GET  {serverUrl}/api/v2/activity/activityLog?taskId=&runId=    -> the result of that run (post-action verification)
  GET  {serverUrl}/api/v2/activity/activityLog?taskId=&rowLimit=  -> recent runs of one task (copilot: last successful run)

Starting a job is documented for task types DMASK, DRS, DSS, MTT, PCS and WORKFLOW (linear
taskflow) only; CrossSight offers retry for exactly those and nothing else.

`login_url` is the POD login host, e.g. https://dm-us.informaticacloud.com (see
Informatica's POD table). Activity log `state`: 1 success, 2 warnings/errors, 3 failed.
The password is either stored encrypted on the connector (decrypted only for the call) or
read from the environment variable named on the connector at call time.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

FAILED_STATES = {2, 3}
RETRYABLE_TASK_TYPES = {"DMASK", "DRS", "DSS", "MTT", "PCS", "WORKFLOW"}
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class IICSError(Exception):
    pass


@dataclass
class ActivityEntry:
    id: str
    object_name: str
    task_type: str | None
    run_id: str | None
    state: int | None
    start_time_utc: str | None
    end_time_utc: str | None
    error_msg: str | None
    raw: dict[str, Any]
    object_id: str | None = None

    @property
    def failed(self) -> bool:
        return self.state in FAILED_STATES


def _entry(d: dict[str, Any]) -> ActivityEntry:
    return ActivityEntry(
        id=str(d.get("id", "")),
        object_name=d.get("objectName") or d.get("taskName") or "",
        task_type=d.get("type") or d.get("taskType"),
        run_id=str(d["runId"]) if d.get("runId") is not None else None,
        state=d.get("state"),
        start_time_utc=d.get("startTimeUtc") or d.get("startTime"),
        end_time_utc=d.get("endTimeUtc") or d.get("endTime"),
        error_msg=d.get("errorMsg"),
        raw=d,
        object_id=str(d["objectId"]) if d.get("objectId") else None,
    )


class IICSClient:
    def __init__(self, login_url: str, username: str, password: str, transport: httpx.BaseTransport | None = None):
        self.login_url = login_url.rstrip("/")
        self.username = username
        self.password = password
        self._http = httpx.Client(timeout=_TIMEOUT, transport=transport)
        self.session_id: str | None = None
        self.server_url: str | None = None

    @classmethod
    def from_connector(
        cls,
        config: dict[str, Any],
        secret_env: str | None,
        transport: httpx.BaseTransport | None = None,
        password: str | None = None,
    ) -> IICSClient:
        """`password` is the decrypted stored credential; without it the password is read from
        the environment variable `secret_env`."""
        if not password:
            password = os.environ.get(secret_env) if secret_env else None
            if not password:
                raise IICSError(f"Environment variable {secret_env} with the IICS password is not set.")
        try:
            return cls(config["login_url"], config["username"], password, transport=transport)
        except KeyError as exc:
            raise IICSError(f"Connector config is missing {exc.args[0]!r}.") from exc

    def __enter__(self) -> IICSClient:
        self.login()
        return self

    def __exit__(self, *exc: object) -> None:
        self.logout()
        self._http.close()

    def login(self) -> None:
        r = self._http.post(
            f"{self.login_url}/ma/api/v2/user/login",
            json={"@type": "login", "username": self.username, "password": self.password},
            headers={"Accept": "application/json"},
        )
        if r.status_code != 200:
            raise IICSError(f"IICS login failed with HTTP {r.status_code}: {_short(r.text)}")
        body = r.json()
        self.session_id = body.get("icSessionId")
        self.server_url = (body.get("serverUrl") or "").rstrip("/")
        if not self.session_id or not self.server_url:
            raise IICSError("IICS login response did not include icSessionId and serverUrl.")

    def logout(self) -> None:
        if not self.session_id:
            return
        try:
            self._http.post(f"{self.login_url}/ma/api/v2/user/logout", headers=self._headers())
        except httpx.HTTPError:
            pass
        self.session_id = None

    def _headers(self) -> dict[str, str]:
        return {"icSessionId": self.session_id or "", "Accept": "application/json"}

    def _get(self, path: str, params: dict[str, Any] | None = None, accept_json: bool = True) -> httpx.Response:
        if not self.server_url:
            raise IICSError("Not logged in.")
        headers = self._headers()
        if not accept_json:
            headers["Accept"] = "*/*"
        r = self._http.get(f"{self.server_url}{path}", params=params, headers=headers)
        if r.status_code != 200:
            raise IICSError(f"IICS GET {path} failed with HTTP {r.status_code}: {_short(r.text)}")
        return r

    def list_activity(self, row_limit: int = 100, offset: int = 0, failed_only: bool = True) -> list[ActivityEntry]:
        r = self._get("/api/v2/activity/activityLog", params={"rowLimit": min(row_limit, 1000), "offset": offset})
        data = r.json()
        entries = [_entry(d) for d in (data if isinstance(data, list) else [data])]
        return [e for e in entries if e.failed] if failed_only else entries

    def get_activity(self, log_id: str) -> ActivityEntry:
        return _entry(self._get(f"/api/v2/activity/activityLog/{log_id}").json())

    def get_session_log(self, log_id: str) -> str:
        return self._get(f"/api/v2/activity/activityLog/{log_id}/sessionLog", accept_json=False).text

    def start_job(self, task_id: str, task_type: str) -> dict[str, Any]:
        """Start a task run. Returns the job object (taskId, taskName, taskType, runId)."""
        task_type = task_type.upper()
        if task_type not in RETRYABLE_TASK_TYPES:
            raise IICSError(f"IICS does not document starting tasks of type {task_type!r} through this API.")
        if not self.server_url:
            raise IICSError("Not logged in.")
        r = self._http.post(
            f"{self.server_url}/api/v2/job",
            json={"@type": "job", "taskId": task_id, "taskType": task_type},
            headers={**self._headers(), "Content-Type": "application/json"},
        )
        if r.status_code != 200:
            raise IICSError(f"IICS POST /api/v2/job failed with HTTP {r.status_code}: {_short(r.text)}")
        return r.json()

    def list_task_runs(self, task_id: str, row_limit: int = 50) -> list[ActivityEntry]:
        """Recent completed runs of one task, successful and failed, newest first."""
        r = self._get("/api/v2/activity/activityLog", params={"taskId": task_id, "rowLimit": min(row_limit, 200)})
        data = r.json()
        return [_entry(d) for d in (data if isinstance(data, list) else [data]) if d]

    def find_run(self, task_id: str, run_id: str) -> ActivityEntry | None:
        """The completed activity log entry of a run, or None while it is still running."""
        r = self._get("/api/v2/activity/activityLog", params={"taskId": task_id, "runId": run_id})
        data = r.json()
        entries = [_entry(d) for d in (data if isinstance(data, list) else [data]) if d]
        return entries[0] if entries else None


def _short(text: str, n: int = 300) -> str:
    text = text.strip().replace("\n", " ")
    return text if len(text) <= n else text[:n] + "..."
