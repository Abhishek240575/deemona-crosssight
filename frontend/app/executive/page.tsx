"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DailyBars, HBars } from "@/components/Charts";
import { fmtMinutes, int, usd } from "@/components/Period";
import { api, evidenceLabel, Change, Executive, ExecView, label } from "@/lib/api";

const VIEWS: { key: ExecView; label: string; blurb: string }[] = [
  { key: "cio", label: "CIO", blurb: "Is the data estate getting more reliable, which business owners felt the failures, and what CrossSight costs." },
  { key: "platform", label: "Data Platform Head", blurb: "Which platforms, error codes and pipelines keep failing, and how solid the root causes and recorded fixes are." },
  { key: "operations", label: "Operations Head", blurb: "What is open and at risk now, how fast the team detects and recovers, and what is waiting on someone." },
];
const RANGES = [30, 90, 180, 365];

type Better = "lower" | "higher";

function Delta({ c, better, fmt = (n: number) => String(n), days }: { c: Change; better: Better; fmt?: (n: number) => string; days: number }) {
  if (c.value === null && c.previous === null) return <>not enough data in either period</>;
  if (c.previous === null) return <>no data for the previous {days} days</>;
  if (c.value === null) return <>no data now; previous {fmt(c.previous)}</>;
  if (c.delta === 0) return <>same as the previous {days} days</>;
  const up = (c.delta ?? 0) > 0;
  const good = (better === "lower") !== up;
  return (
    <>
      <span className={good ? "delta-good" : "delta-bad"}>{up ? "up" : "down"} {c.pct !== null ? `${Math.abs(c.pct)}%` : fmt(Math.abs(c.delta ?? 0))}</span>
      {" "}vs previous {days} days ({fmt(c.previous)})
    </>
  );
}

function Tile({ k, v, s }: { k: string; v: React.ReactNode; s?: React.ReactNode }) {
  return (
    <div className="tile">
      <div className="k">{k}</div>
      <div className="v">{v}</div>
      {s && <div className="s">{s}</div>}
    </div>
  );
}

function Headline({ d }: { d: Executive }) {
  const h = d.headline;
  const days = d.window.days;
  const pct = (n: number) => `${n}%`;
  return (
    <div className="tiles">
      <Tile k="Failures" v={int(h.incidents.value ?? 0)} s={<Delta c={h.incidents} better="lower" days={days} />} />
      <Tile k="MTTD (mean time to detect)" v={fmtMinutes(h.mttd_minutes.value)} s={<Delta c={h.mttd_minutes} better="lower" fmt={fmtMinutes} days={days} />} />
      <Tile k="MTTR (mean time to recover)" v={fmtMinutes(h.mttr_minutes.value)} s={<Delta c={h.mttr_minutes} better="lower" fmt={fmtMinutes} days={days} />} />
      {h.sla_breaches ? (
        <>
          <Tile k="SLA breaches" v={int(h.sla_breaches.value ?? 0)} s={<Delta c={h.sla_breaches} better="lower" days={days} />} />
          <Tile k="Recovered before the SLA deadline" v={int(h.recovered_before_deadline?.value ?? 0)}
            s={<Delta c={h.recovered_before_deadline!} better="higher" days={days} />} />
          <Tile k="SLA compliance" v={h.sla_compliance_pct?.value === null || h.sla_compliance_pct?.value === undefined ? "—" : `${h.sla_compliance_pct.value}%`}
            s={<Delta c={h.sla_compliance_pct!} better="higher" fmt={pct} days={days} />} />
        </>
      ) : (
        <Tile k="SLA breaches" v="not measured" s="no SLA configured" />
      )}
      <Tile k="Repeat failures" v={h.repeat_rate_pct.value === null ? "—" : `${h.repeat_rate_pct.value}%`} s={<Delta c={h.repeat_rate_pct} better="lower" fmt={pct} days={days} />} />
    </div>
  );
}

function Causes({ d }: { d: Executive }) {
  return (
    <div className="grid-2">
      <div className="panel">
        <h2>Top recurring causes</h2>
        <HBars items={d.top_recurring_causes.map((c) => ({ key: label(c.cause), count: c.incidents }))} empty="No failures in this period." />
        <p className="note">{d.definitions.causes}</p>
      </div>
      <div className="panel">
        <h2>Top recurring error codes</h2>
        {d.top_recurring_codes.length === 0 ? <p className="muted">No error code repeated in this period.</p> : (
          <table>
            <thead><tr><th>Code</th><th>Failures</th><th>Earlier / recent half</th><th>Jobs</th></tr></thead>
            <tbody>
              {d.top_recurring_codes.map((c) => (
                <tr key={c.code}>
                  <td><Link href={`/intelligence/patterns?${new URLSearchParams({ code: c.code, days: String(d.window.days) })}`}><code>{c.code}</code></Link></td>
                  <td>{c.n}</td>
                  <td>{c.earlier} / {c.recent} <span className="note">{c.change}</span></td>
                  <td>{c.jobs}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function Trend({ d }: { d: Executive }) {
  return (
    <div className="panel">
      <h2>Failure trend</h2>
      <p className="note">Failures logged and resolved per 7 days, from {new Date(d.window.since).toLocaleDateString()}.</p>
      <DailyBars rows={d.failure_trend} series={[
        { key: "created", label: "Failures", color: "var(--series-1)" },
        { key: "resolved", label: "Resolved", color: "var(--series-2)" },
      ]} />
    </div>
  );
}

function CioView({ d }: { d: Executive }) {
  const b = d.business_impact!;
  return (
    <>
      <Trend d={d} />
      <div className="grid-2">
        <div className="panel">
          <h2>Business owners affected by SLA breaches</h2>
          {d.sla.configured_slas === 0 ? <p className="muted">Not measured: no SLA is configured.</p>
            : b.breaches_by_owner.length === 0 ? <p className="muted">No SLA breach in this period.</p> : (
              <table>
                <thead><tr><th>Business owner</th><th>Breaches</th><th>Services that depend on the data</th></tr></thead>
                <tbody>
                  {b.breaches_by_owner.map((o) => (
                    <tr key={o.owner}><td>{o.owner}</td><td>{o.breaches}</td><td>{o.services.join(", ") || <span className="muted">not recorded</span>}</td></tr>
                  ))}
                </tbody>
              </table>
            )}
          <p className="note">Pipelines that failed: {b.pipelines_failed.value ?? 0} (previous {d.window.days} days: {b.pipelines_failed.previous ?? 0}).</p>
        </div>
        {d.ai_cost ? (
          <div className="panel">
            <h2>What CrossSight's AI cost</h2>
            <div className="tiles">
              <Tile k="Estimated Claude cost" v={usd(d.ai_cost.current.estimated_cost_usd)} s={`previous ${d.window.days} days: ${usd(d.ai_cost.previous.estimated_cost_usd)}`} />
              <Tile k="Claude calls" v={int(d.ai_cost.current.calls)} s={`previous: ${int(d.ai_cost.previous.calls)}`} />
            </div>
            <p className="note">{d.ai_cost.current.note}{d.ai_cost.current.unpriced_calls ? ` ${d.ai_cost.current.unpriced_calls} calls used a model without a list price and are not included.` : ""}</p>
          </div>
        ) : <div />}
      </div>
      <Causes d={d} />
    </>
  );
}

function PlatformView({ d }: { d: Executive }) {
  const fc = d.fix_coverage!;
  return (
    <>
      <div className="grid-2">
        <div className="panel">
          <h2>By platform</h2>
          {d.by_platform!.length === 0 ? <p className="muted">No failures in this period.</p> : (
            <table>
              <thead><tr><th>Platform</th><th>Failures</th><th>Open</th><th>Distinct failures</th><th>Pipelines</th></tr></thead>
              <tbody>{d.by_platform!.map((p) => (
                <tr key={p.platform}><td>{p.platform === "iics" ? "IICS / IDMC" : "PowerCenter"}</td><td>{p.incidents}</td><td>{p.open}</td><td>{p.distinct_failures}</td><td>{p.pipelines}</td></tr>
              ))}</tbody>
            </table>
          )}
        </div>
        <div className="panel">
          <h2>Root cause quality and recorded fixes</h2>
          <HBars items={d.root_cause_quality!.map((q) => ({ key: evidenceLabel(q.evidence_status), count: q.incidents }))} empty="No failures in this period." />
          <p className="note">Evidence status of each failure's latest investigation.</p>
          <p>{fc.repeating_failures === 0 ? "No failure repeated in this period." : `${fc.with_recorded_fix} of ${fc.repeating_failures} repeating failures have a recorded fix.`}</p>
        </div>
      </div>
      <Causes d={d} />
      <div className="panel">
        <h2>Pipelines with repeat failures</h2>
        {d.repeat_pipelines!.length === 0 ? <p className="muted">No pipeline failed the same way twice within {d.sla.repeat_failures.lookback_days} days.</p> : (
          <table>
            <thead><tr><th>Pipeline</th><th>Failures</th><th>Repeats</th><th>MTTR</th><th>Owner</th></tr></thead>
            <tbody>{d.repeat_pipelines!.map((p) => (
              <tr key={`${p.platform}-${p.pipeline}`}><td>{p.pipeline}<div className="note">{p.platform}</div></td><td>{p.incidents}</td><td>{p.repeat_failures}</td><td>{fmtMinutes(p.mttr_minutes)}</td><td>{p.business_owner ?? <span className="muted">no SLA</span>}</td></tr>
            ))}</tbody>
          </table>
        )}
      </div>
      <Trend d={d} />
    </>
  );
}

function OperationsView({ d }: { d: Executive }) {
  const n = d.now!;
  return (
    <>
      <div className="tiles">
        <Tile k="Open now" v={int(n.open)} s={`${n.open_critical_high} critical or high`} />
        <Tile k="Open over 24 hours" v={int(n.open_over_24h)} s={`${n.open_over_7d} over 7 days`} />
        <Tile k="Not investigated" v={int(n.not_investigated)} s="new or analysis failed" />
        <Tile k="SLA breached, still open" v={d.sla.configured_slas ? int(n.sla_breached_open) : "—"} s={d.sla.configured_slas ? `${n.sla_at_risk} at risk` : "no SLA configured"} />
        <Tile k="Escalations due" v={d.sla.configured_slas ? int(n.escalations_due) : "—"} s="from SLA escalation rules" />
        <Tile k="Actions awaiting approval" v={<Link href="/remediation">{int(n.awaiting_approval)}</Link>} />
      </div>
      {d.at_risk!.length > 0 && (
        <div className="panel">
          <h2>Breached or at risk now</h2>
          <table>
            <thead><tr><th>Incident</th><th>Pipeline</th><th>Status</th><th>Deadline</th><th>Owner</th></tr></thead>
            <tbody>{d.at_risk!.map((x) => (
              <tr key={x.incident_id}>
                <td><Link href={`/incidents/${x.incident_id}`}>{x.title}</Link></td>
                <td>{x.pipeline}<div className="note">{x.criticality}</div></td>
                <td><span className={`badge sla-${x.status}`}>{label(x.status ?? "")}</span></td>
                <td className="note">{x.deadline ? new Date(x.deadline).toLocaleString() : "—"}</td>
                <td>{x.business_owner}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <Trend d={d} />
      <div className="grid-2">
        <div className="panel">
          <h2>Slowest recovery by pipeline</h2>
          {d.mttr_by_pipeline!.length === 0 ? <p className="muted">No recovery time recorded in this period.</p> : (
            <table>
              <thead><tr><th>Pipeline</th><th>MTTR</th><th>MTTD</th><th>Failures</th></tr></thead>
              <tbody>{d.mttr_by_pipeline!.map((p) => (
                <tr key={`${p.platform}-${p.pipeline}`}><td>{p.pipeline}</td><td>{fmtMinutes(p.mttr_minutes)}</td><td>{fmtMinutes(p.mttd_minutes)}</td><td>{p.incidents}</td></tr>
              ))}</tbody>
            </table>
          )}
          <p className="note">MTTR uses the recorded recovery time, or the resolved time when none was recorded ({d.sla.mttr.using_resolved_time} of {d.sla.mttr.n} this period).</p>
        </div>
        <div className="panel">
          <h2>How failures arrived</h2>
          <HBars items={d.by_source!.map((s) => ({ key: label(s.source), count: s.incidents }))} empty="No failures in this period." />
          <p className="note">ingest api and iics api are automatic; upload and paste are manual.</p>
        </div>
      </div>
      <Causes d={d} />
    </>
  );
}

export default function ExecutivePage() {
  const [view, setView] = useState<ExecView>("cio");
  const [days, setDays] = useState(90);
  const [d, setD] = useState<Executive | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setErr(null);
    api.executive(view, days).then(setD).catch((e) => setErr((e as Error).message));
  }, [view, days]);

  const meta = VIEWS.find((v) => v.key === view)!;
  return (
    <div className="viz-root">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>Executive Dashboards</h1>
          <div className="muted">{meta.blurb}</div>
        </div>
        <div className="row">
          <div className="seg" role="tablist" aria-label="Dashboard">
            {VIEWS.map((v) => (
              <button key={v.key} role="tab" aria-selected={v.key === view} className={v.key === view ? "on" : ""} onClick={() => setView(v.key)}>{v.label}</button>
            ))}
          </div>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">
            {RANGES.map((r) => <option key={r} value={r}>Last {r} days</option>)}
          </select>
        </div>
      </div>
      {err && <div className="banner err">{err}</div>}
      {d && d.view === view && (
        <>
          <Headline d={d} />
          {view === "cio" ? <CioView d={d} /> : view === "platform" ? <PlatformView d={d} /> : <OperationsView d={d} />}
          <div className="panel">
            <h2>Not measured</h2>
            <ul style={{ margin: 0 }}>{d.not_measured.map((n) => <li key={n.metric}><b>{n.metric}:</b> {n.reason}</li>)}</ul>
          </div>
          <details className="note">
            <summary>How these figures are counted</summary>
            <ul>{Object.entries(d.definitions).map(([k, v]) => <li key={k}><b>{label(k)}:</b> {v}</li>)}</ul>
          </details>
        </>
      )}
    </div>
  );
}
