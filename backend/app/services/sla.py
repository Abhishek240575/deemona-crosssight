"""SLA & Business Impact: deterministic calculations only.

Definitions (also returned to the UI and printed in reports, so every figure says what it means):

* Pipeline: the workflow (or, when absent, the session / IICS task) named in an incident, on one
  platform. An SLA policy is configured per pipeline.
* Failure time: when the job failed. In order of preference:
    1. recorded on the incident by an engineer (`failed_at`),
    2. the IICS activity log end time of the failed job (UTC, from the connector),
    3. the timestamp of the primary error in the log. Informatica log timestamps carry no time
       zone, so they are read in the pipeline's SLA time zone (UTC when no SLA is configured).
  Incidents with none of these are left out of MTTD, MTTR and SLA status, and counted as such.
* Detection time: when the incident was logged in CrossSight.
* Recovery time: when the data was delivered again, as recorded by an engineer (`recovered_at`).
  When it was not recorded, the time the incident was marked resolved is used, and the count of
  such incidents is reported next to MTTR.
* MTTD = detection - failure. MTTR = recovery - failure. Means and medians, in minutes.
* SLA deadline of a failed run: the run started at the latest expected window start at or before
  the failure (midnight of the failure day when no window is configured); the deadline is the first
  deadline time at or after that start, in the SLA time zone. This handles windows that cross
  midnight (e.g. runs 23:00, deadline 06:00 next morning).
* SLA status: "met" when recovered by the deadline; "breached" when recovered after it, or not yet
  recovered and the deadline has passed; "at_risk" when not recovered and the deadline is within
  `at_risk_minutes`; "on_track" otherwise; "unknown" when the failure time is unknown.
* Repeat failure: an incident whose error fingerprint already occurred on the same pipeline within
  the previous `REPEAT_LOOKBACK_DAYS` days.
* Escalations due: rules whose condition holds now for an unrecovered incident. CrossSight lists
  them; it does not send anything (notification is part of Remediation, with human approval).
"""

from __future__ import annotations

import re
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..models import PipelineSLA

CRITICALITIES = ("critical", "high", "medium", "low")
TRIGGERS = ("minutes_after_failure", "minutes_before_deadline", "on_breach")
REPEAT_LOOKBACK_DAYS = 30
STATUS_ORDER = {"breached": 0, "at_risk": 1, "on_track": 2, "unknown": 3, "met": 4}

DEFINITIONS = {
    "failure_time": "Recorded by an engineer; otherwise the IICS activity end time; otherwise the primary error's log "
                    "timestamp read in the pipeline's SLA time zone (UTC when none is configured).",
    "mttd": "Mean time to detect: from the failure to the incident being logged in CrossSight.",
    "mttr": "Mean time to recover: from the failure to the data being delivered again (recorded recovery time, or the "
            "time the incident was marked resolved when no recovery time was recorded).",
    "deadline": "The first SLA deadline at or after the start of the failed run's expected window, in the SLA time zone.",
    "status": "met: recovered by the deadline. breached: recovered after it, or still not recovered after it. "
              "at_risk: not recovered and the deadline is within the at-risk margin. on_track: not recovered, more time left. "
              "unknown: the failure time is not known.",
    "repeat": f"A repeat failure is an incident whose error fingerprint already occurred on the same pipeline within "
              f"the previous {REPEAT_LOOKBACK_DAYS} days.",
}

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


# --- validation ---------------------------------------------------------------------------------

def valid_hhmm(v: str | None) -> bool:
    return v is None or bool(_HHMM.match(v))


def valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def _hhmm(v: str) -> time:
    h, m = v.split(":")
    return time(int(h), int(m))


# --- time parsing -------------------------------------------------------------------------------

_LOG_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
    "%a %b %d %H:%M:%S %Y", "%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y/%m/%d %H:%M:%S",
)


def parse_log_time(value: str | None, zone: ZoneInfo) -> datetime | None:
    """A log or API timestamp as an aware UTC datetime. Values with an offset keep it; values
    without one are read in `zone`. Returns None when the format is not recognised."""
    if not value:
        return None
    v = value.strip().strip("[]")
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    v = v.replace(",", ".")
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        dt = None
        for fmt in _LOG_FORMATS:
            try:
                dt = datetime.strptime(v, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone)
    return dt.astimezone(timezone.utc)


# --- per-incident evaluation --------------------------------------------------------------------

@dataclass
class Policy:
    id: uuid.UUID
    platform: str
    pipeline_name: str
    criticality: str
    tz: str
    window_start: str | None
    window_end: str | None
    deadline: str
    at_risk_minutes: int
    business_owner: str
    business_owner_email: str | None
    business_service: str
    escalation_rules: list[dict[str, Any]]

    @classmethod
    def of(cls, s: PipelineSLA) -> Policy:
        return cls(s.id, s.platform, s.pipeline_name, s.criticality, s.timezone, s.window_start, s.window_end,
                   s.deadline, s.at_risk_minutes, s.business_owner, s.business_owner_email, s.business_service,
                   list(s.escalation_rules or []))

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    def public(self) -> dict[str, Any]:
        return {
            "id": str(self.id), "platform": self.platform, "pipeline_name": self.pipeline_name,
            "criticality": self.criticality, "timezone": self.tz, "window_start": self.window_start,
            "window_end": self.window_end, "deadline": self.deadline, "at_risk_minutes": self.at_risk_minutes,
            "business_owner": self.business_owner, "business_owner_email": self.business_owner_email,
            "business_service": self.business_service, "escalation_rules": self.escalation_rules,
        }


def deadline_for(policy: Policy, failed_at: datetime) -> tuple[datetime, datetime]:
    """(run window start, SLA deadline) in UTC for a run that failed at `failed_at`."""
    zone = policy.zone
    local = failed_at.astimezone(zone)

    def at(d: date, t: time) -> datetime:
        return datetime.combine(d, t, tzinfo=zone)

    if policy.window_start:
        ws = _hhmm(policy.window_start)
        start = at(local.date(), ws)
        if start > local:
            start = at(local.date() - timedelta(days=1), ws)
    else:
        start = at(local.date(), time(0, 0))
    dl = at(start.date(), _hhmm(policy.deadline))
    if dl < start:
        dl = at(start.date() + timedelta(days=1), _hhmm(policy.deadline))
    return start.astimezone(timezone.utc), dl.astimezone(timezone.utc)


@dataclass
class Evaluation:
    failed_at: datetime | None
    failed_at_source: str | None  # recorded | iics_activity | log | None
    detected_at: datetime
    recovered_at: datetime | None
    recovered_at_source: str | None  # recorded | resolved | None
    run_window_start: datetime | None = None
    deadline: datetime | None = None
    status: str | None = None  # None when the pipeline has no SLA
    minutes_to_deadline: float | None = None  # negative once past
    minutes_late: float | None = None
    escalations_due: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ttd_minutes(self) -> float | None:
        if self.failed_at and self.detected_at >= self.failed_at:
            return (self.detected_at - self.failed_at).total_seconds() / 60
        return None

    @property
    def ttr_minutes(self) -> float | None:
        if self.failed_at and self.recovered_at and self.recovered_at >= self.failed_at:
            return (self.recovered_at - self.failed_at).total_seconds() / 60
        return None

    def public(self) -> dict[str, Any]:
        return {
            "failed_at": self.failed_at, "failed_at_source": self.failed_at_source,
            "detected_at": self.detected_at,
            "recovered_at": self.recovered_at, "recovered_at_source": self.recovered_at_source,
            "run_window_start": self.run_window_start, "deadline": self.deadline, "status": self.status,
            "minutes_to_deadline": _r(self.minutes_to_deadline), "minutes_late": _r(self.minutes_late),
            "time_to_detect_minutes": _r(self.ttd_minutes), "time_to_recover_minutes": _r(self.ttr_minutes),
            "escalations_due": self.escalations_due,
        }


def _r(v: float | None) -> float | None:
    return round(v, 1) if v is not None else None


def evaluate(row: dict[str, Any], policy: Policy | None, now: datetime) -> Evaluation:
    """`row` needs: failed_at, recovered_at, resolved_at, created_at, facts, primary_ts."""
    zone = policy.zone if policy else ZoneInfo("UTC")
    facts = row.get("facts") or {}
    failed, src = row.get("failed_at"), "recorded"
    if failed is None:
        failed, src = parse_log_time(facts.get("failed_at_utc"), ZoneInfo("UTC")), "iics_activity"
    if failed is None:
        failed, src = parse_log_time(row.get("primary_ts"), zone), "log"
    if failed is None:
        src = None
    recovered, rsrc = row.get("recovered_at"), "recorded"
    if recovered is None and row.get("resolved_at") is not None:
        recovered, rsrc = row["resolved_at"], "resolved"
    if recovered is None:
        rsrc = None
    ev = Evaluation(failed, src, row["created_at"], recovered, rsrc)
    if policy is None:
        return ev
    if failed is None:
        ev.status = "unknown"
        return ev
    ev.run_window_start, ev.deadline = deadline_for(policy, failed)
    if recovered is not None:
        late = (recovered - ev.deadline).total_seconds() / 60
        ev.status = "breached" if late > 0 else "met"
        ev.minutes_late = max(late, 0.0)
    else:
        left = (ev.deadline - now).total_seconds() / 60
        ev.minutes_to_deadline = left
        if left < 0:
            ev.status, ev.minutes_late = "breached", -left
        elif left <= policy.at_risk_minutes:
            ev.status = "at_risk"
        else:
            ev.status = "on_track"
        since_failure = (now - failed).total_seconds() / 60
        for n, rule in enumerate(policy.escalation_rules):
            trig, mins = rule.get("trigger"), int(rule.get("minutes") or 0)
            due = (
                (trig == "minutes_after_failure" and since_failure >= mins)
                or (trig == "minutes_before_deadline" and left <= mins)
                or (trig == "on_breach" and ev.status == "breached")
            )
            if due:
                ev.escalations_due.append({"level": n + 1, "trigger": trig, "minutes": mins, "notify": rule.get("notify", "")})
    return ev


# --- loading ------------------------------------------------------------------------------------

PIPELINE_EXPR = "COALESCE(NULLIF(i.workflow, ''), NULLIF(i.session, ''))"


def policies(db: Session, tenant_id: uuid.UUID, enabled_only: bool = True) -> dict[tuple[str, str], Policy]:
    q = select(PipelineSLA).where(PipelineSLA.tenant_id == tenant_id)
    if enabled_only:
        q = q.where(PipelineSLA.enabled.is_(True))
    return {(s.platform, s.pipeline_name): Policy.of(s) for s in db.scalars(q)}


def load_incidents(db: Session, tenant_id: uuid.UUID, where: str = "TRUE", **params: Any) -> list[dict[str, Any]]:
    sql = f"""
        SELECT i.id, i.title, i.platform, i.status, i.severity, i.fingerprint, i.primary_error_code,
               {PIPELINE_EXPR} AS pipeline, i.created_at, i.resolved_at, i.failed_at, i.recovered_at, i.facts,
               (SELECT e.timestamp FROM log_events e WHERE e.incident_id = i.id
                  AND e.evidence_id = i.primary_evidence_id LIMIT 1) AS primary_ts
        FROM incidents i WHERE i.tenant_id = :t AND ({where})
        ORDER BY i.created_at
    """
    return [dict(r._mapping) for r in db.execute(text(sql), {"t": tenant_id, **params})]


def evaluate_incident(db: Session, tenant_id: uuid.UUID, incident_id: uuid.UUID,
                      now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rows = load_incidents(db, tenant_id, "i.id = :id", id=incident_id)
    if not rows:
        return {}
    row = rows[0]
    pol = policies(db, tenant_id).get((row["platform"], row["pipeline"])) if row["pipeline"] else None
    ev = evaluate(row, pol, now)
    return {
        "pipeline": row["pipeline"], "platform": row["platform"],
        "sla": pol.public() if pol else None,
        **ev.public(),
        "repeat": _repeat_of(db, tenant_id, row),
    }


def _repeat_of(db: Session, tenant_id: uuid.UUID, row: dict[str, Any]) -> dict[str, Any]:
    if not row["fingerprint"] or not row["pipeline"]:
        return {"is_repeat": False, "previous_in_lookback": 0}
    n = db.execute(text(f"""
        SELECT count(*) FROM incidents i WHERE i.tenant_id = :t AND i.fingerprint = :fp AND i.platform = :pl
          AND {PIPELINE_EXPR} = :p AND i.created_at < :c AND i.created_at >= :c - make_interval(days => :d)"""),
        {"t": tenant_id, "fp": row["fingerprint"], "pl": row["platform"], "p": row["pipeline"],
         "c": row["created_at"], "d": REPEAT_LOOKBACK_DAYS}).scalar_one()
    return {"is_repeat": n > 0, "previous_in_lookback": n, "lookback_days": REPEAT_LOOKBACK_DAYS}


# --- aggregates ---------------------------------------------------------------------------------

def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean_minutes": None, "median_minutes": None}
    return {"n": len(values), "mean_minutes": round(statistics.fmean(values), 1),
            "median_minutes": round(statistics.median(values), 1)}


def summary(db: Session, tenant_id: uuid.UUID, since: datetime, until: datetime | None = None,
            now: datetime | None = None) -> dict[str, Any]:
    """SLA, MTTD, MTTR and repeat-failure figures for incidents logged in [since, until), plus the
    live state of every unresolved, unrecovered incident on an SLA pipeline (whenever it was logged)."""
    now = now or datetime.now(timezone.utc)
    until = until or now
    pols = policies(db, tenant_id)
    lookback_start = since - timedelta(days=REPEAT_LOOKBACK_DAYS)
    rows = load_incidents(
        db, tenant_id,
        "(i.created_at >= :ls AND i.created_at < :until) OR (i.status <> 'resolved' AND i.created_at < :until)",
        ls=lookback_start, until=until,
    )

    seen: dict[tuple[str, str, str], list[datetime]] = {}
    per_pipe: dict[tuple[str, str], dict[str, Any]] = {}
    ttd: list[float] = []
    ttr: list[float] = []
    ttr_from_resolved = 0
    no_failure_time = 0
    in_window = 0
    repeats = 0
    status_counts = {k: 0 for k in STATUS_ORDER}
    breaches: list[dict[str, Any]] = []
    live: list[dict[str, Any]] = []

    for row in rows:
        key = (row["platform"], row["pipeline"]) if row["pipeline"] else None
        pol = pols.get(key) if key else None
        is_repeat = False
        if key and row["fingerprint"]:
            fk = (row["platform"], row["pipeline"], row["fingerprint"])
            prev = seen.setdefault(fk, [])
            is_repeat = any(row["created_at"] - p <= timedelta(days=REPEAT_LOOKBACK_DAYS) for p in prev)
            prev.append(row["created_at"])
        windowed = since <= row["created_at"] < until
        ev = evaluate(row, pol, now)

        if row["status"] != "resolved" and pol is not None and ev.recovered_at is None:
            live.append(_item(row, pol, ev))
        if not windowed:
            continue

        in_window += 1
        repeats += is_repeat
        if ev.failed_at is None:
            no_failure_time += 1
        if ev.ttd_minutes is not None:
            ttd.append(ev.ttd_minutes)
        if ev.ttr_minutes is not None:
            ttr.append(ev.ttr_minutes)
            ttr_from_resolved += ev.recovered_at_source == "resolved"
        if ev.status:
            status_counts[ev.status] += 1
            if ev.status == "breached":
                breaches.append(_item(row, pol, ev))

        if key:
            pp = per_pipe.setdefault(key, {
                "pipeline": key[1], "platform": key[0], "has_sla": pol is not None,
                "criticality": pol.criticality if pol else None,
                "business_owner": pol.business_owner if pol else None,
                "incidents": 0, "repeat_failures": 0, "breached": 0, "met": 0, "_ttd": [], "_ttr": [],
            })
            pp["incidents"] += 1
            pp["repeat_failures"] += is_repeat
            if ev.status in ("breached", "met"):
                pp[ev.status] += 1
            if ev.ttd_minutes is not None:
                pp["_ttd"].append(ev.ttd_minutes)
            if ev.ttr_minutes is not None:
                pp["_ttr"].append(ev.ttr_minutes)

    pipelines = []
    for pp in per_pipe.values():
        d, r = pp.pop("_ttd"), pp.pop("_ttr")
        pp["mttd_minutes"] = _stats(d)["mean_minutes"]
        pp["mttr_minutes"] = _stats(r)["mean_minutes"]
        decided = pp["breached"] + pp["met"]
        pp["compliance_pct"] = round(100 * pp["met"] / decided, 1) if decided else None
        pp["repeat_rate_pct"] = round(100 * pp["repeat_failures"] / pp["incidents"], 1) if pp["incidents"] else None
        pipelines.append(pp)
    pipelines.sort(key=lambda p: (-p["breached"], -p["repeat_failures"], -p["incidents"], p["pipeline"]))

    decided = status_counts["met"] + status_counts["breached"]
    live.sort(key=lambda x: (STATUS_ORDER[x["status"]], CRITICALITIES.index(x["criticality"]),
                             x["minutes_to_deadline"] if x["minutes_to_deadline"] is not None else 0))
    breaches.sort(key=lambda x: x["deadline"] or now, reverse=True)
    return {
        "window": {"since": since, "until": until},
        "configured_slas": len(pols),
        "incidents": in_window,
        "incidents_without_failure_time": no_failure_time,
        "sla_status_counts": status_counts,
        "sla_compliance_pct": round(100 * status_counts["met"] / decided, 1) if decided else None,
        "mttd": _stats(ttd),
        "mttr": {**_stats(ttr), "using_resolved_time": ttr_from_resolved},
        "repeat_failures": {"n": repeats, "rate_pct": round(100 * repeats / in_window, 1) if in_window else None,
                            "lookback_days": REPEAT_LOOKBACK_DAYS},
        "open_on_sla_pipelines": live,
        "breaches": breaches,
        "pipelines": pipelines,
        "definitions": DEFINITIONS,
    }


def _item(row: dict[str, Any], pol: Policy, ev: Evaluation) -> dict[str, Any]:
    return {
        "incident_id": str(row["id"]), "title": row["title"], "pipeline": row["pipeline"], "platform": row["platform"],
        "incident_status": row["status"], "severity": row["severity"], "criticality": pol.criticality,
        "business_owner": pol.business_owner, "business_service": pol.business_service, "sla_id": str(pol.id),
        **ev.public(),
    }
