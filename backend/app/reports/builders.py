"""The eight report types. Every figure comes from the tenant's rows at generation time.
Where the data model cannot support a figure, the report says so instead of estimating it."""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..models import Analysis, Incident, RemediationAction
from ..services import patterns, rca, remediation
from ..services import sla as sla_service
from ..services.rca import LOG_SUPPORT
from ..services.pricing import estimate_usd, price_table
from .model import Report, Section, Table


class ReportError(ValueError):
    pass


@dataclass
class Params:
    tenant_id: uuid.UUID
    tenant_name: str
    user_email: str
    tz: str
    start: date  # inclusive, local date
    end: date  # inclusive, local date
    include_cost: bool
    incident_id: uuid.UUID | None = None

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def since(self) -> datetime:
        return datetime.combine(self.start, time(), tzinfo=self.zone).astimezone(timezone.utc)

    @property
    def until(self) -> datetime:
        return datetime.combine(self.end + timedelta(days=1), time(), tzinfo=self.zone).astimezone(timezone.utc)

    @property
    def period(self) -> str:
        if self.start == self.end:
            return f"{self.start.isoformat()} ({self.tz})"
        return f"{self.start.isoformat()} to {self.end.isoformat()} ({self.tz})"

    def sql(self, **extra: Any) -> dict[str, Any]:
        return {"t": self.tenant_id, "since": self.since, "until": self.until, "tz": self.tz, **extra}

    def local(self, dt: datetime | None) -> str:
        return dt.astimezone(self.zone).strftime("%Y-%m-%d %H:%M") if dt else ""


# --- helpers ------------------------------------------------------------------------------------

def _rows(db: Session, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def _one(db: Session, sql: str, params: dict[str, Any]) -> dict[str, Any]:
    return dict(db.execute(text(sql), params).one()._mapping)


def _hours(h: float | None) -> str:
    if h is None:
        return "n/a"
    if h < 1:
        return f"{round(h * 60)} min"
    if h < 48:
        return f"{h:.1f} h"
    return f"{h / 24:.1f} days"


def _pct(a: int, b: int) -> str:
    return f"{round(100 * a / b)}%" if b else "n/a"


def _label(s: str | None) -> str:
    return (s or "").replace("_", " ")


IN_WINDOW = "tenant_id = :t AND created_at >= :since AND created_at < :until"


def _totals(db: Session, p: Params) -> dict[str, Any]:
    return _one(
        db,
        f"""
        SELECT count(*) FILTER (WHERE {IN_WINDOW}) AS created,
               count(*) FILTER (WHERE tenant_id = :t AND resolved_at >= :since AND resolved_at < :until) AS resolved,
               count(*) FILTER (WHERE tenant_id = :t AND created_at < :until
                                  AND (resolved_at IS NULL OR resolved_at >= :until)) AS open_at_end,
               count(*) FILTER (WHERE {IN_WINDOW} AND severity IN ('critical', 'high')) AS critical_high
        FROM incidents
        """,
        p.sql(),
    )


def _breakdown(db: Session, p: Params, expr: str) -> list[list[Any]]:
    rows = _rows(db, f"SELECT {expr} AS k, count(*) AS n FROM incidents WHERE {IN_WINDOW} GROUP BY 1 ORDER BY 2 DESC, 1", p.sql())
    return [[_label(r["k"]), r["n"]] for r in rows]


def _resolution(db: Session, p: Params) -> dict[str, Any]:
    return _one(
        db,
        """
        SELECT count(*) AS n,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS median,
               percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS p90
        FROM incidents WHERE tenant_id = :t AND resolved_at >= :since AND resolved_at < :until AND resolved_at >= created_at
        """,
        p.sql(),
    )


def _incident_list(db: Session, p: Params, where: str = IN_WINDOW, limit: int = 200) -> Table:
    rows = _rows(
        db,
        f"""
        SELECT created_at, title, platform, COALESCE(category, preliminary_category) AS category, severity, status,
               primary_error_code, resolved_at
        FROM incidents WHERE {where} ORDER BY created_at LIMIT :limit
        """,
        p.sql(limit=limit),
    )
    return Table(
        title="Incidents",
        columns=["Logged", "Incident", "Platform", "Category", "Severity", "Status", "Error code", "Resolved"],
        rows=[[p.local(r["created_at"]), r["title"], r["platform"], _label(r["category"]), r["severity"] or "not analysed",
               _label(r["status"]), r["primary_error_code"] or "", p.local(r["resolved_at"])] for r in rows],
    )


def _repeating(db: Session, p: Params, limit: int = 20) -> list[dict[str, Any]]:
    return _rows(
        db,
        f"""
        SELECT fingerprint, count(*) AS n, min(created_at) AS first_seen, max(created_at) AS last_seen,
               (array_agg(title ORDER BY created_at DESC))[1] AS title,
               (array_agg(primary_error_code ORDER BY created_at DESC))[1] AS code,
               (array_agg(resolution_notes ORDER BY resolved_at DESC NULLS LAST))[1] AS fix,
               count(*) FILTER (WHERE status <> 'resolved') AS open
        FROM incidents WHERE {IN_WINDOW} AND fingerprint IS NOT NULL
        GROUP BY fingerprint HAVING count(*) > 1 ORDER BY count(*) DESC, max(created_at) DESC LIMIT :limit
        """,
        p.sql(limit=limit),
    )


def _cost_section(db: Session, p: Params) -> Section:
    rows = _rows(
        db,
        """
        SELECT model, count(*) AS calls, COALESCE(sum(input_tokens), 0) AS tin, COALESCE(sum(output_tokens), 0) AS tout,
               count(*) FILTER (WHERE input_tokens IS NULL) AS no_usage
        FROM ai_usage_events WHERE tenant_id = :t AND created_at >= :since AND created_at < :until
        GROUP BY model ORDER BY 2 DESC
        """,
        p.sql(),
    )
    table = price_table()
    total = 0.0
    out = []
    for r in rows:
        c = estimate_usd(r["model"], r["tin"], r["tout"], table)
        total += c or 0
        out.append([r["model"], r["calls"], r["tin"], r["tout"], f"${c:.3f}" if c is not None else "no price"])
    return Section(
        heading="AI usage",
        figures=[("Claude calls", str(sum(r["calls"] for r in rows))), ("Estimated cost (USD)", f"${total:.2f}")],
        tables=[Table(columns=["Model", "Calls", "Input tokens", "Output tokens", "Est. cost"], rows=out,
                      empty="No Claude calls in this period.")],
        paragraphs=["Estimated from recorded tokens at Anthropic list prices; excludes caching, batch discounts and taxes."],
    )


def _report(p: Params, type_: str, title: str, subtitle: str, sections: list[Section], notes: list[str] | None = None,
            stem: str | None = None) -> Report:
    return Report(
        type=type_, title=title, subtitle=subtitle, tenant=p.tenant_name, generated_at=datetime.now(timezone.utc),
        generated_by=p.user_email, period=p.period, sections=sections, data_notes=notes or [],
        filename_stem=stem or f"crosssight-{type_.replace('_', '-')}-{p.start.isoformat()}"
                              + ("" if p.start == p.end else f"-to-{p.end.isoformat()}"),
    )


RESOLUTION_NOTE = ("Resolution time is measured from when an incident was logged in CrossSight to when it was marked "
                   "resolved. It is not time-to-recovery; the SLA performance report measures MTTD and MTTR from the "
                   "failure time.")


# --- 1. Incident RCA report --------------------------------------------------------------------

_FAILED_FROM = {"recorded": "recorded by an engineer", "iics_activity": "IICS activity log end time",
                "log": "primary error's log timestamp"}
_RECOVERED_FROM = {"recorded": "recorded by an engineer", "resolved": "time the incident was marked resolved"}


def _impact_section(db: Session, p: Params, inc: Incident, ev: dict[str, Any]) -> Section:
    if not ev or not ev.get("sla"):
        pipe = ev.get("pipeline") if ev else None
        return Section(heading="Business impact", notice=(
            "Not measured: " + (f"no SLA is configured for pipeline {pipe}. " if pipe else "the log names no pipeline. ")
            + "Add an SLA under SLA & Business Impact to record the business owner, the service that depends on the "
              "data and the delivery deadline."))
    pol = ev["sla"]
    figs = [("Pipeline", ev["pipeline"] or ""), ("Criticality", pol["criticality"]),
            ("Business owner", pol["business_owner"] + (f" ({pol['business_owner_email']})" if pol.get("business_owner_email") else "")),
            ("Depends on this data", pol["business_service"]),
            ("SLA deadline", p.local(ev["deadline"]) if ev.get("deadline") else "unknown (failure time not known)"),
            ("SLA status", _label(ev.get("status")))]
    if ev.get("minutes_late"):
        figs.append(("Late by", _hours(ev["minutes_late"] / 60)))
    elif ev.get("minutes_to_deadline") is not None and ev["minutes_to_deadline"] >= 0:
        figs.append(("Time left to deadline", _hours(ev["minutes_to_deadline"] / 60)))
    rep = ev.get("repeat") or {}
    if rep.get("is_repeat"):
        figs.append(("Repeat failure", f"yes: {rep['previous_in_lookback']} earlier in {rep['lookback_days']} days"))
    paras = []
    expl = inc.impact_explanation or {}
    if expl.get("text"):
        paras.append(f"Explanation written by Claude ({expl.get('model', '')}, {str(expl.get('generated_at', ''))[:16]}) "
                     f"from the figures above: {expl['text']}")
    figs = [f for f in figs if f[1]]
    return Section(heading="Business impact", figures=figs, paragraphs=paras)


def _lifecycle(db: Session, p: Params, inc: Incident, ev: dict[str, Any], actions: list[Any]) -> Table:
    rows: list[tuple[datetime, str, str]] = []
    if ev.get("failed_at"):
        rows.append((ev["failed_at"], "Job failed", _FAILED_FROM.get(ev.get("failed_at_source") or "", "")))
    rows.append((inc.created_at, "Incident logged in CrossSight", _label(inc.source)))
    for a in sorted(inc.analyses, key=lambda a: a.created_at):
        rows.append((a.created_at, f"Investigation {'completed' if a.status == 'succeeded' else 'failed'}", a.model))
    for act in actions:
        for e in act.events:
            rows.append((e.created_at, f"{_label(act.action_type).capitalize()}: {_label(e.kind)}", e.actor_email or ""))
    if ev.get("deadline"):
        rows.append((ev["deadline"], "SLA deadline", "from the pipeline's SLA"))
    if inc.recovered_at:
        rows.append((inc.recovered_at, "Data delivered again", "recorded by an engineer"))
    if inc.resolved_at:
        rows.append((inc.resolved_at, "Incident marked resolved", ""))
    rows.sort(key=lambda r: r[0])
    return Table(columns=["Time", "Event", "Source"], rows=[[p.local(t), e, src] for t, e, src in rows])


def _prevention_section(db: Session, p: Params, inc: Incident, r: dict[str, Any]) -> Section:
    paras = [f"From the investigation: {x}" for x in r.get("prevention", [])]
    figs: list[tuple[str, str]] = []
    if inc.fingerprint:
        rec = _one(db, """
            SELECT count(*) FILTER (WHERE created_at < :c) AS before, count(*) FILTER (WHERE created_at > :c) AS after,
                   count(*) FILTER (WHERE resolution_notes IS NOT NULL) AS fixed
            FROM incidents WHERE tenant_id = :t AND fingerprint = :fp AND id <> :id""",
                   {"t": p.tenant_id, "fp": inc.fingerprint, "c": inc.created_at, "id": inc.id})
        figs += [("Same failure before this incident", str(rec["before"])), ("Same failure since", str(rec["after"]))]
        if rec["before"] or rec["after"]:
            total = rec["before"] + rec["after"] + 1
            paras.append(
                f"This exact failure has happened {total} times in total. " + (
                    "It was fixed before and came back, so the earlier fix did not remove the cause." if rec["fixed"]
                    else "No fix has been recorded for it yet; record one when it is resolved so the next occurrence "
                         "starts from it."))
    seen_counts: set[int] = set()
    for code in patterns.codes_for(inc.primary_error_code, inc.external_codes)[:2]:
        d = patterns.pattern_detail(db, p.tenant_id, code, 60)
        if d and d["occurrences"] > 1 and d["occurrences"] not in seen_counts:
            seen_counts.add(d["occurrences"])
            paras.append(patterns.summary_line(d))
    if not paras:
        return Section(heading="Prevention recommendations", notice="No prevention recommendation: the incident has no "
                       "completed investigation and its failure has not happened before.")
    return Section(heading="Prevention recommendations", paragraphs=paras, figures=figs)


FIX_STATE = {"recommended": "recommended, not applied or verified", "verified": "applied and verified to work",
             "partly_worked": "applied, partly worked", "did_not_work": "applied, did not work",
             "applied_not_verified": "applied, result not verified", "not_used": "not used; another solution was applied"}


def _check_result(check: dict[str, Any]) -> str:
    r = check["result"]
    if not r:
        return "not done"
    return f"{_label(r['outcome'])} ({r['user_email'] or 'engineer'})" + (f": {r['finding']}" if r["finding"] else "")


def investigation(db: Session, p: Params) -> Report:
    inc = db.get(Incident, p.incident_id) if p.incident_id else None
    if inc is None or inc.tenant_id != p.tenant_id:
        raise ReportError("Incident not found.")
    latest = db.query(Analysis).filter(Analysis.incident_id == inc.id).order_by(Analysis.created_at.desc()).first()
    r = (latest.result if latest and latest.status == "succeeded" else None) or {}
    ev = sla_service.evaluate_incident(db, p.tenant_id, inc.id)
    view = rca.build(db, inc)
    actions = (db.query(RemediationAction).filter(RemediationAction.incident_id == inc.id)
               .order_by(RemediationAction.created_at).all())

    facts = [("Platform", inc.platform), ("Source", _label(inc.source)), ("Status", _label(inc.status)),
             ("Severity", inc.severity or ""), ("Workflow", inc.workflow or ""), ("Session / task", inc.session or ""),
             ("Mapping", inc.mapping or ""), ("Folder", inc.folder or ""), ("Run id", inc.run_id or ""),
             ("Occurred", inc.occurred_at or ""), ("Logged", p.local(inc.created_at)), ("Log file", inc.log_filename or ""),
             ("Log lines", str(inc.total_lines))]
    summary = r.get("summary") or (f"{inc.primary_error_code or ''} {inc.primary_error_message or ''}".strip()
                                   or "No error line was found in the log and the incident has not been investigated.")
    ttr = ev.get("time_to_recover_minutes") if ev else None
    sections = [
        Section(heading="Incident summary", paragraphs=[summary], figures=[f for f in facts if f[1]]),
        _impact_section(db, p, inc, ev),
        Section(heading="Timeline", tables=[_lifecycle(db, p, inc, ev or {}, actions)],
                paragraphs=[f"Time to detect: {_hours(ev['time_to_detect_minutes'] / 60)}." if ev and ev.get("time_to_detect_minutes") is not None
                            else "Time to detect: not known (the failure time is not known)."]
                + ([f"Time to recover: {_hours(ttr / 60)} (recovery {_RECOVERED_FROM.get(ev.get('recovered_at_source') or '', '')})."]
                   if ttr is not None else [])),
        Section(
            heading="Primary error (from the log)",
            paragraphs=[f"{inc.primary_error_code or ''} {inc.primary_error_message or 'No error line was found in the log.'}".strip()],
            figures=[("Evidence line", inc.primary_evidence_id or "none")],
        ),
        Section(
            heading="Evidence timeline",
            tables=[Table(columns=["Evidence", "Lines", "Time", "Severity", "Code", "Message"],
                          rows=[[e.evidence_id, f"{e.line_start}-{e.line_end}" if e.line_end != e.line_start else str(e.line_start),
                                 e.timestamp or "", e.severity, e.code or "", e.message] for e in inc.events],
                          empty="No evidence lines were selected.")],
        ),
    ]
    found = view["evidence"]
    sections.append(Section(
        heading="Evidence: what the log proves",
        figures=[("Evidence quality", found["quality"])],
        paragraphs=[found["quality_reason"]] + [f"Not shown by the log: {g}" for g in found["not_established"]],
        tables=[Table(columns=["Observation", "Evidence"], rows=[[o["statement"], ", ".join(o["evidence_ids"])] for o in found["observations"]],
                      empty="No observation beyond the quoted error.")],
    ))
    if r:
        rc = r.get("root_cause", {})
        cause = view["inference"] or {}
        sections += [
            Section(
                heading="Root cause",
                figures=[("Evidence status", _label(LOG_SUPPORT.get(rc.get("evidence_status"), ""))),
                         ("Verification", _label(cause.get("state")) if cause.get("state") in ("confirmed", "refuted", "partly_right") else "not verified"),
                         ("Technical severity", r.get("severity", "")),
                         ("Category", _label(r.get("category"))), ("Model", latest.model),
                         ("Analysed", p.local(latest.created_at))],
                paragraphs=[rc.get("statement", "")] + ([cause["state_reason"]] if cause.get("state_reason") else []),
                tables=[Table(title="Reasoning", columns=["Basis", "Statement", "Evidence"],
                              rows=[[_label(x.get("basis")), x.get("statement", ""), ", ".join(x.get("evidence_ids", []))]
                                    for x in rc.get("reasoning", [])])],
            ),
            Section(
                heading="Alternatives considered",
                tables=[Table(columns=["Alternative", "Evidence strength", "Explanation", "Supporting", "Contradicting"],
                              rows=[[a.get("title", ""), a.get("evidence_strength", ""), a.get("explanation", ""),
                                     ", ".join(a.get("supporting_evidence_ids", [])), ", ".join(a.get("contradicting_evidence_ids", []))]
                                    for a in r.get("alternatives", [])], empty="None.")],
            ),
            Section(
                heading="Verification checks",
                tables=[Table(columns=["Check", "How", "Expected if confirmed", "Result"],
                              rows=[[v["check"], v["how"], v["expected_if_confirmed"], _check_result(v)]
                                    for v in view["validation"]["checks"]], empty="None.")],
            ),
            Section(
                heading="Recommended remediation",
                figures=[("Status", FIX_STATE[view["fix"]["state"]])],
                tables=[Table(columns=["Step", "Risk", "Needs approval"],
                              rows=[[s.get("step", ""), s.get("risk", ""), "yes" if s.get("requires_approval") else "no"]
                                    for s in r.get("remediation", [])], empty="None.")],
            ),
        ]
        if r.get("missing_information"):
            sections.append(Section(heading="Missing information", paragraphs=list(r["missing_information"])))
    else:
        sections.append(Section(heading="Root cause", notice=(
            "No completed investigation: " + (inc.analysis_error or "the incident has not been analysed yet.")),
            paragraphs=[f"CrossSight's rule for this error suggests, not verified: {view['inference']['statement']}"] if view["inference"] else []))
    res_figs = [("Resolved", p.local(inc.resolved_at))] if inc.resolved_at else []
    if inc.recovered_at:
        res_figs.append(("Data delivered again", p.local(inc.recovered_at)))
    done = view["resolution"]
    compared = [Table(title="Suggested and actual", columns=["", "CrossSight suggested", "Engineer recorded", "Result"], rows=[
        ["Root cause", done["suggested_root_cause"] or "none", done["confirmed_root_cause"],
         f"{'verified' if done['cause_verified'] else 'believed, not verified'}; suggestion {_label(done['cause_match'])}"],
        ["Solution", "; ".join(done["recommended_solution"]) or "none", done["applied_solution"],
         f"{_label(done['outcome'])}. {done['outcome_evidence']}".strip()]])] if done else []
    if done and done["minutes_to_resolve"] is not None:
        res_figs.append(("Time to resolve", _hours(done["minutes_to_resolve"] / 60)))
    sections.append(Section(
        heading="Resolution",
        paragraphs=[inc.resolution_notes or "Not resolved yet."],
        figures=res_figs,
        tables=[Table(title="Remediation actions", columns=["Action", "Status", "Requested by", "Decided by", "Executed", "Verified"],
                      rows=[[remediation.LABELS.get(a.action_type, a.action_type), _label(a.status), a.requested_by_email or "",
                             a.decided_by_email or "", p.local(a.executed_at), p.local(a.verified_at)] for a in actions],
                      empty="No remediation actions were proposed."), *compared],
    ))
    sections.append(_prevention_section(db, p, inc, r))
    notes = ["Quoted errors, the evidence timeline, run facts and the timeline come from the log and from CrossSight's "
             "own records. Root cause, alternatives, checks and prevention advice come from the Claude investigation and "
             "are labelled with their evidence status. Recurrence counts are plain counts of this tenant's incidents."]
    return _report(p, "investigation", "Incident RCA report", inc.title, sections, notes,
                   stem=f"crosssight-rca-{str(inc.id)[:8]}")


# --- 2. Daily summary ---------------------------------------------------------------------------

def daily_summary(db: Session, p: Params) -> Report:
    t = _totals(db, p)
    sections = [
        Section(heading="Summary", figures=[
            ("New incidents", str(t["created"])), ("Resolved", str(t["resolved"])),
            ("Open at end of day", str(t["open_at_end"])), ("New critical or high", str(t["critical_high"]))]),
        Section(heading="By category", tables=[Table(columns=["Category", "Incidents"], rows=_breakdown(db, p, "COALESCE(category, preliminary_category)"))]),
        Section(heading="By severity", tables=[Table(columns=["Severity", "Incidents"], rows=_breakdown(db, p, "COALESCE(severity, 'not analysed')"))]),
        Section(heading="Incidents logged", tables=[_incident_list(db, p)]),
    ]
    if p.include_cost:
        sections.append(_cost_section(db, p))
    return _report(p, "daily_summary", "Daily summary", f"{p.tenant_name} · {p.start.isoformat()}", sections)


# --- 3. Weekly operational ----------------------------------------------------------------------

def weekly_operational(db: Session, p: Params) -> Report:
    t = _totals(db, p)
    res = _resolution(db, p)
    # Bucket by local day in Python: PostgreSQL may not know every zone name a browser reports.
    stamps = _rows(db, """
        SELECT created_at, resolved_at FROM incidents
        WHERE tenant_id = :t AND ((created_at >= :since AND created_at < :until)
                                  OR (resolved_at >= :since AND resolved_at < :until))""", p.sql())
    days = [p.start + timedelta(days=i) for i in range((p.end - p.start).days + 1)]
    created = {d: 0 for d in days}
    resolved = {d: 0 for d in days}
    for r in stamps:
        for key, bucket in (("created_at", created), ("resolved_at", resolved)):
            if r[key] is not None:
                d = r[key].astimezone(p.zone).date()
                if d in bucket:
                    bucket[d] += 1
    daily = [{"day": d, "created": created[d], "resolved": resolved[d]} for d in days]
    rep = _repeating(db, p, 10)
    objects = _rows(
        db,
        f"""
        SELECT COALESCE(NULLIF(workflow, ''), NULLIF(session, '')) AS obj, platform, count(*) AS n,
               count(*) FILTER (WHERE status <> 'resolved') AS open
        FROM incidents WHERE {IN_WINDOW} AND COALESCE(NULLIF(workflow, ''), NULLIF(session, '')) IS NOT NULL
        GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT 10
        """,
        p.sql(),
    )
    open_crit = _incident_list(db, p, "tenant_id = :t AND status <> 'resolved' AND severity IN ('critical', 'high')")
    open_crit.title = "Open critical and high incidents (now)"
    open_crit.empty = "None open."
    sections = [
        Section(heading="Summary", figures=[
            ("New incidents", str(t["created"])), ("Resolved", str(t["resolved"])), ("Open at end of week", str(t["open_at_end"])),
            ("New critical or high", str(t["critical_high"])),
            ("Median time to resolve", _hours(res["median"])), ("Resolved incidents measured", str(res["n"]))]),
        Section(heading="Per day", tables=[Table(columns=["Day", "New", "Resolved"],
                                                 rows=[[r["day"].isoformat(), r["created"], r["resolved"]] for r in daily])]),
        Section(heading="Repeating failures", tables=[Table(
            columns=["Failure (latest)", "Error code", "Times", "Still open", "Known fix"],
            rows=[[r["title"], r["code"] or "", r["n"], r["open"], "yes" if r["fix"] else "no"] for r in rep],
            empty="No failure repeated this week.")]),
        Section(heading="Most affected workflows and tasks", tables=[Table(
            columns=["Workflow / task", "Platform", "Incidents", "Still open"],
            rows=[[r["obj"], r["platform"], r["n"], r["open"]] for r in objects])]),
        Section(heading="Needs attention", tables=[open_crit]),
    ]
    if p.include_cost:
        sections.append(_cost_section(db, p))
    return _report(p, "weekly_operational", "Weekly operational report", f"{p.tenant_name} · week ending {p.end.isoformat()}",
                   sections, [RESOLUTION_NOTE])


# --- 4. Monthly platform health ------------------------------------------------------------------

def monthly_platform_health(db: Session, p: Params) -> Report:
    prev_end = p.start - timedelta(days=1)
    prev = Params(**{**p.__dict__, "start": prev_end.replace(day=1), "end": prev_end})
    t, tp = _totals(db, p), _totals(db, prev)
    res = _resolution(db, p)

    def by_platform(q: Params) -> dict[str, dict[str, int]]:
        rows = _rows(db, f"""
            SELECT platform, count(*) AS n, count(*) FILTER (WHERE status = 'resolved') AS resolved,
                   count(*) FILTER (WHERE severity IN ('critical','high')) AS crit
            FROM incidents WHERE {IN_WINDOW} GROUP BY 1""", q.sql())
        return {r["platform"]: r for r in rows}

    cur, before = by_platform(p), by_platform(prev)
    cats_now = dict((k, n) for k, n in _breakdown(db, p, "COALESCE(category, preliminary_category)"))
    cats_prev = dict((k, n) for k, n in _breakdown(db, prev, "COALESCE(category, preliminary_category)"))
    an = _one(db, """
        SELECT count(*) AS total, count(*) FILTER (WHERE status = 'succeeded') AS ok
        FROM ai_usage_events WHERE tenant_id = :t AND created_at >= :since AND created_at < :until""", p.sql())
    rep = _repeating(db, p, 1000)

    sections = [
        Section(heading="Summary", figures=[
            ("New incidents", f"{t['created']} (previous month {tp['created']})"),
            ("Resolved", f"{t['resolved']} (previous month {tp['resolved']})"),
            ("Open at month end", str(t["open_at_end"])),
            ("Critical or high", f"{t['critical_high']} (previous month {tp['critical_high']})"),
            ("Median time to resolve", _hours(res["median"])), ("p90 time to resolve", _hours(res["p90"])),
            ("Investigations succeeded", f"{an['ok']} of {an['total']} ({_pct(an['ok'], an['total'])})"),
            ("Incidents in repeating failures", str(sum(r["n"] for r in rep)))]),
        Section(heading="By platform", tables=[Table(
            columns=["Platform", "Incidents", "Previous month", "Resolved", "Critical or high"],
            rows=[[k, cur.get(k, {}).get("n", 0), before.get(k, {}).get("n", 0), cur.get(k, {}).get("resolved", 0),
                   cur.get(k, {}).get("crit", 0)] for k in sorted(set(cur) | set(before))])]),
        Section(heading="By category", tables=[Table(
            columns=["Category", "This month", "Previous month", "Change"],
            rows=[[k, cats_now.get(k, 0), cats_prev.get(k, 0), f"{cats_now.get(k, 0) - cats_prev.get(k, 0):+d}"]
                  for k in sorted(set(cats_now) | set(cats_prev), key=lambda k: -cats_now.get(k, 0))])]),
        Section(heading="Platform health measures not available yet", notice=(
            "Job success rate, run durations and data freshness need successful-run data, which CrossSight does not "
            "ingest yet. This report covers failures only.")),
    ]
    if p.include_cost:
        sections.append(_cost_section(db, p))
    return _report(p, "monthly_platform_health", "Monthly platform health report",
                   f"{p.tenant_name} · {p.start.strftime('%B %Y')}", sections, [RESOLUTION_NOTE],
                   stem=f"crosssight-monthly-platform-health-{p.start.strftime('%Y-%m')}")


# --- 5. Recurring failures ------------------------------------------------------------------------

def recurring_failures(db: Session, p: Params) -> Report:
    rep = _repeating(db, p, 200)
    occurrences = _rows(db, f"""
        SELECT fingerprint, created_at, title, status FROM incidents
        WHERE {IN_WINDOW} AND fingerprint = ANY(CAST(:fps AS text[])) ORDER BY fingerprint, created_at""",
        p.sql(fps=[r["fingerprint"] for r in rep]))
    total = _one(db, f"SELECT count(*) AS n FROM incidents WHERE {IN_WINDOW} AND fingerprint IS NOT NULL", p.sql())["n"]
    in_rep = sum(r["n"] for r in rep)
    order = {r["fingerprint"]: i for i, r in enumerate(rep)}
    sections = [
        Section(heading="Summary", figures=[
            ("Distinct repeating failures", str(len(rep))), ("Incidents in repeating failures", str(in_rep)),
            ("Share of incidents", _pct(in_rep, total)),
            ("Repeating failures with a recorded fix", str(sum(1 for r in rep if r["fix"])))],
            paragraphs=["Two incidents are the same failure when they share an error fingerprint: same platform, error "
                        "code, external codes and normalised error message."]),
        Section(heading="Repeating failures", tables=[Table(
            columns=["Failure (latest)", "Error code", "Times", "First seen", "Last seen", "Still open", "Latest recorded fix"],
            rows=[[r["title"], r["code"] or "", r["n"], p.local(r["first_seen"]), p.local(r["last_seen"]), r["open"], r["fix"] or ""]
                  for r in rep], empty="No failure happened more than once in this period.")]),
        Section(heading="Occurrences", tables=[Table(
            columns=["Failure #", "Logged", "Incident", "Status"],
            rows=[[order[o["fingerprint"]] + 1, p.local(o["created_at"]), o["title"], _label(o["status"])]
                  for o in sorted(occurrences, key=lambda o: (order[o["fingerprint"]], o["created_at"]))])]),
    ]
    return _report(p, "recurring_failures", "Recurring failure report", p.tenant_name, sections)


# --- 6. SLA performance ---------------------------------------------------------------------------

def _mins(m: float | None) -> str:
    return _hours(m / 60) if m is not None else "n/a"


def sla_performance(db: Session, p: Params) -> Report:
    from ..services import sla as sla_service

    s = sla_service.summary(db, p.tenant_id, p.since, p.until)
    by_sev = _rows(db, """
        SELECT COALESCE(severity, 'not analysed') AS sev, count(*) AS n,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS median,
               percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - created_at)) / 3600 AS p90,
               max(extract(epoch FROM resolved_at - created_at)) / 3600 AS worst
        FROM incidents WHERE tenant_id = :t AND resolved_at >= :since AND resolved_at < :until AND resolved_at >= created_at
        GROUP BY 1 ORDER BY 2 DESC""", p.sql())
    counts = s["sla_status_counts"]
    if s["configured_slas"]:
        compliance = Section(heading="SLA compliance", figures=[
            ("Pipelines with an SLA", str(s["configured_slas"])),
            ("SLA compliance", f"{s['sla_compliance_pct']}%" if s["sla_compliance_pct"] is not None else "n/a"),
            ("Breached", str(counts["breached"])), ("Met", str(counts["met"])),
            ("Still open: at risk / on track", f"{counts['at_risk']} / {counts['on_track']}"),
            ("Failure time unknown", str(counts["unknown"]))],
            paragraphs=[s["definitions"]["status"], s["definitions"]["deadline"]])
    else:
        compliance = Section(heading="SLA compliance", notice=(
            "Not measured. No SLA is configured for any pipeline yet, so breaches and compliance cannot be calculated. "
            "Configure SLAs under SLA & Business Impact. Detection, recovery and repeat-failure figures below do not need an SLA."))
    sections = [
        compliance,
        Section(heading="Detection and recovery", figures=[
            ("MTTD (mean / median)", f"{_mins(s['mttd']['mean_minutes'])} / {_mins(s['mttd']['median_minutes'])}"),
            ("Incidents measured for MTTD", str(s["mttd"]["n"])),
            ("MTTR (mean / median)", f"{_mins(s['mttr']['mean_minutes'])} / {_mins(s['mttr']['median_minutes'])}"),
            ("Incidents measured for MTTR", str(s["mttr"]["n"])),
            ("MTTR using resolved time (no recovery time recorded)", str(s["mttr"]["using_resolved_time"])),
            ("Incidents with no known failure time", str(s["incidents_without_failure_time"])),
            ("Repeat failures", f"{s['repeat_failures']['n']} ({s['repeat_failures']['rate_pct'] or 0}%)")],
            paragraphs=[s["definitions"]["failure_time"], s["definitions"]["mttd"], s["definitions"]["mttr"],
                        s["definitions"]["repeat"]]),
        Section(heading="SLA breaches", tables=[Table(
            columns=["Pipeline", "Criticality", "Business owner", "Failed", "Deadline", "Recovered", "Late by", "Incident"],
            rows=[[b["pipeline"], b["criticality"], b["business_owner"], p.local(b["failed_at"]), p.local(b["deadline"]),
                   p.local(b["recovered_at"]) or "not yet", _mins(b["minutes_late"]), b["title"]] for b in s["breaches"]],
            empty="No SLA breaches in this period." if s["configured_slas"] else "No SLA configured.")]),
        Section(heading="By pipeline", tables=[Table(
            columns=["Pipeline", "Platform", "SLA", "Incidents", "Breached", "Compliance", "MTTD", "MTTR", "Repeat failures"],
            rows=[[x["pipeline"], x["platform"], x["criticality"] or "none", x["incidents"], x["breached"],
                   f"{x['compliance_pct']}%" if x["compliance_pct"] is not None else "n/a",
                   _mins(x["mttd_minutes"]), _mins(x["mttr_minutes"]), x["repeat_failures"]] for x in s["pipelines"]],
            empty="No incidents named a pipeline in this period.")]),
        Section(heading="Open incidents on SLA pipelines (now)", tables=[Table(
            columns=["Pipeline", "Criticality", "Status", "Deadline", "Escalations due", "Incident"],
            rows=[[x["pipeline"], x["criticality"], _label(x["status"]), p.local(x["deadline"]),
                   "; ".join(f"L{e['level']} {e['notify']}" for e in x["escalations_due"]), x["title"]]
                  for x in s["open_on_sla_pipelines"]],
            empty="No open incidents on pipelines with an SLA.")]),
        Section(heading="Time to resolve by severity (logged to resolved)", tables=[Table(
            columns=["Severity", "Resolved incidents", "Median", "p90", "Longest"],
            rows=[[r["sev"], r["n"], _hours(r["median"]), _hours(r["p90"]), _hours(r["worst"])] for r in by_sev],
            empty="No incidents were resolved in this period.")]),
    ]
    return _report(p, "sla_performance", "SLA performance report", p.tenant_name, sections, [RESOLUTION_NOTE])


# --- 7. Root cause analysis ------------------------------------------------------------------------

def root_cause_analysis(db: Session, p: Params) -> Report:
    latest = _rows(db, f"""
        SELECT i.created_at, i.title, COALESCE(i.category, i.preliminary_category) AS category, i.primary_error_code,
               a.result -> 'root_cause' ->> 'evidence_status' AS ev, a.result -> 'root_cause' ->> 'statement' AS statement
        FROM incidents i
        JOIN LATERAL (SELECT result FROM analyses WHERE incident_id = i.id AND status = 'succeeded'
                      ORDER BY created_at DESC LIMIT 1) a ON true
        WHERE i.tenant_id = :t AND i.created_at >= :since AND i.created_at < :until
        ORDER BY i.created_at""", p.sql())
    total = _one(db, f"SELECT count(*) AS n FROM incidents WHERE {IN_WINDOW}", p.sql())["n"]
    by_cat: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in latest:
        by_cat[_label(r["category"])][r["ev"] or "unknown"] += 1
    statuses = ["confirmed", "probable", "possible", "insufficient_evidence"]
    codes = _rows(db, f"""
        SELECT primary_error_code AS code, count(*) AS n FROM incidents
        WHERE {IN_WINDOW} AND primary_error_code IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 15""", p.sql())
    sections = [
        Section(heading="Summary", figures=[
            ("Incidents", str(total)), ("With a completed investigation", str(len(latest))),
            ("Root cause stated by the log", f"{sum(1 for r in latest if r['ev'] == 'confirmed')}"),
            ("Insufficient evidence", f"{sum(1 for r in latest if r['ev'] == 'insufficient_evidence')}")]),
        Section(heading="Root cause categories by evidence status", tables=[Table(
            columns=["Category", "Total", *[_label(s) for s in statuses]],
            rows=sorted([[c, sum(v.values()), *[v.get(s, 0) for s in statuses]] for c, v in by_cat.items()], key=lambda r: -r[1]),
            empty="No completed investigations in this period.")]),
        Section(heading="Most frequent error codes", tables=[Table(columns=["Error code", "Incidents"],
                                                                     rows=[[r["code"], r["n"]] for r in codes])]),
        Section(heading="Root causes", tables=[Table(
            columns=["Logged", "Incident", "Category", "Evidence status", "Root cause"],
            rows=[[p.local(r["created_at"]), r["title"], _label(r["category"]), _label(r["ev"]), r["statement"] or ""] for r in latest],
            empty="No completed investigations in this period.")]),
    ]
    return _report(p, "root_cause_analysis", "Root cause analysis report", p.tenant_name, sections,
                   ["Uses the latest completed investigation of each incident logged in the period."])


# --- 8. Remediation effectiveness ------------------------------------------------------------------

def remediation_effectiveness(db: Session, p: Params) -> Report:
    rows = _rows(db, """
        SELECT i.id, i.title, i.primary_error_code, i.resolved_at, i.resolution_notes,
               (SELECT count(*) FROM incidents j WHERE j.tenant_id = i.tenant_id AND j.fingerprint = i.fingerprint
                  AND j.created_at > i.resolved_at) AS recurred,
               (SELECT min(j.created_at) FROM incidents j WHERE j.tenant_id = i.tenant_id AND j.fingerprint = i.fingerprint
                  AND j.created_at > i.resolved_at) AS next_at
        FROM incidents i
        WHERE i.tenant_id = :t AND i.resolved_at >= :since AND i.resolved_at < :until AND i.fingerprint IS NOT NULL
        ORDER BY i.resolved_at""", p.sql())
    held = [r for r in rows if r["recurred"] == 0]
    actions = _rows(db, """
        SELECT action_type, count(*) AS n,
               count(*) FILTER (WHERE executed_at IS NOT NULL) AS run,
               count(*) FILTER (WHERE status = 'verified') AS verified,
               count(*) FILTER (WHERE status IN ('failed', 'verification_failed')) AS bad,
               count(*) FILTER (WHERE status IN ('rejected', 'cancelled')) AS stopped
        FROM remediation_actions WHERE tenant_id = :t AND created_at >= :since AND created_at < :until
        GROUP BY 1 ORDER BY 2 DESC""", p.sql())
    sections = [
        Section(heading="Summary", figures=[
            ("Incidents resolved", str(len(rows))), ("Failure has not come back", str(len(held))),
            ("Failure came back", str(len(rows) - len(held))), ("Fix held", _pct(len(held), len(rows)))],
            paragraphs=["A fix is counted as holding when no later incident with the same error fingerprint has been "
                        "logged since the incident was resolved, up to the time this report was generated. Recently "
                        "resolved incidents have had less time to recur."]),
        Section(heading="Resolved incidents", tables=[Table(
            columns=["Resolved", "Incident", "Error code", "Fix recorded", "Came back", "Next occurrence"],
            rows=[[p.local(r["resolved_at"]), r["title"], r["primary_error_code"] or "", r["resolution_notes"] or "",
                   r["recurred"], p.local(r["next_at"])] for r in rows], empty="No incidents were resolved in this period.")]),
        Section(heading="Remediation actions", tables=[Table(
            columns=["Action", "Proposed", "Approved and run", "Verified", "Failed or not verified", "Rejected or cancelled"],
            rows=[[r["action_type"].replace("_", " "), r["n"], r["run"], r["verified"], r["bad"], r["stopped"]] for r in actions],
            empty="No remediation actions were proposed in this period.")]),
    ]
    return _report(p, "remediation_effectiveness", "Remediation effectiveness report", p.tenant_name, sections)


# --- registry ----------------------------------------------------------------------------------------

@dataclass
class ReportType:
    key: str
    title: str
    description: str
    period: str  # incident | day | week | month | range
    build: Callable[[Session, Params], Report]
    limitations: str = ""


REPORT_TYPES: dict[str, ReportType] = {r.key: r for r in [
    ReportType("investigation", "Incident RCA report", "One incident: summary, business impact, timeline, root cause, resolution and prevention.", "incident", investigation,
               "Business impact needs an SLA on the pipeline; without one it is reported as not measured."),
    ReportType("daily_summary", "Daily summary", "Incidents logged and resolved on one day.", "day", daily_summary),
    ReportType("weekly_operational", "Weekly operational", "Seven days: trend per day, repeating failures, most affected workflows, open critical incidents.", "week", weekly_operational),
    ReportType("monthly_platform_health", "Monthly platform health", "One month compared with the previous one, by platform and category.", "month", monthly_platform_health,
               "Covers failures only: job success rate and freshness need successful-run data."),
    ReportType("recurring_failures", "Recurring failures", "Failures that happened more than once, with occurrences and known fixes.", "range", recurring_failures),
    ReportType("sla_performance", "SLA performance", "SLA compliance and breaches, MTTD, MTTR and repeat failures by pipeline.", "range", sla_performance,
               "Compliance and breaches cover only pipelines with an SLA configured."),
    ReportType("root_cause_analysis", "Root cause analysis", "Root causes by category and evidence status, and top error codes.", "range", root_cause_analysis),
    ReportType("remediation_effectiveness", "Remediation effectiveness", "Whether resolved failures came back.", "range", remediation_effectiveness,
               "Fixes are judged by recurrence; remediation actions by approval, execution and verification."),
]}
