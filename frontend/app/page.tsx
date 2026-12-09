"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DailyBars, HBars } from "@/components/Charts";
import { fmtHours, fmtMinutes, int, PeriodPicker, usd } from "@/components/Period";
import { useSession } from "@/components/Session";
import { AIUsage, api, label, Overview } from "@/lib/api";
import { can } from "@/lib/auth";

function Tile({ k, v, s }: { k: string; v: React.ReactNode; s?: React.ReactNode }) {
  return (
    <div className="tile">
      <div className="k">{k}</div>
      <div className="v">{v}</div>
      {s && <div className="s">{s}</div>}
    </div>
  );
}

const EVIDENCE_LABEL: Record<string, string> = {
  confirmed: "Confirmed by the log",
  probable: "Probable",
  possible: "Possible",
  insufficient_evidence: "Insufficient evidence",
};

export default function OverviewPage() {
  const { me } = useSession();
  const [days, setDays] = useState(30);
  const [data, setData] = useState<Overview | null>(null);
  const [usage, setUsage] = useState<AIUsage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const showUsage = can(me, "usage:read");

  useEffect(() => {
    setErr(null);
    api.overview(days).then(setData).catch((e) => setErr((e as Error).message));
    if (showUsage) api.aiUsage(days, false).then(setUsage).catch(() => setUsage(null));
  }, [days, showUsage]);

  const t = data?.totals;
  const repeatPct =
    data && data.recurring.incidents_with_fingerprint > 0
      ? Math.round((100 * data.recurring.incidents_in_repeating_failures) / data.recurring.incidents_with_fingerprint)
      : null;

  return (
    <div className="viz-root">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>Overview</h1>
          <div className="muted">{me?.tenant.name} · last {days} days · every figure is computed live from your incidents</div>
        </div>
        <PeriodPicker days={days} onChange={setDays} />
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && t && (
        <>
          {t.all_time === 0 && (
            <div className="banner info">
              No incidents yet, so every figure is zero. Numbers appear as soon as you{" "}
              <Link href="/new">investigate a log</Link> or import failed jobs from an <Link href="/integrations">integration</Link>.
            </div>
          )}
          <div className="tiles">
            <Tile k="Open incidents" v={int(t.open_now)} s={`${int(t.open_critical_high)} critical or high`} />
            <Tile k="New in period" v={int(t.created_in_window)} />
            <Tile k="Resolved in period" v={int(t.resolved_in_window)} />
            <Tile
              k="Repeat failures"
              v={repeatPct === null ? "—" : `${repeatPct}%`}
              s={`${int(data.recurring.incidents_in_repeating_failures)} of ${int(data.recurring.incidents_with_fingerprint)} incidents share an error fingerprint`}
            />
            <Tile
              k="Median time to resolve"
              v={fmtHours(data.resolution_time.median_hours)}
              s={data.resolution_time.n ? `p90 ${fmtHours(data.resolution_time.p90_hours)} · ${data.resolution_time.n} resolved` : "nothing resolved in period"}
            />
            <Tile
              k="Investigations run"
              v={int(data.analyses.total)}
              s={`${int(data.analyses.succeeded)} succeeded · ${int(data.analyses.failed)} failed`}
            />
            {data.sla.configured_slas > 0 ? (
              <Tile
                k="SLA compliance"
                v={data.sla.compliance_pct === null ? "—" : `${data.sla.compliance_pct}%`}
                s={<Link href="/sla">{`${int(data.sla.breached_open_now)} breached and open · ${int(data.sla.at_risk_now)} at risk`}</Link>}
              />
            ) : (
              <Tile k="SLA compliance" v="—" s={<Link href="/sla">no SLA configured</Link>} />
            )}
            <Tile k="MTTR" v={fmtMinutes(data.sla.mttr.mean_minutes)} s={`failure to recovery · ${data.sla.mttr.n} incidents`} />
            <Tile k="Need attention" v={int(t.analysis_failed_now + t.not_analysed_now)} s={`${t.analysis_failed_now} analysis failed · ${t.not_analysed_now} not analysed`} />
            {showUsage && usage && (
              <Tile
                k="AI cost (estimated)"
                v={usd(usage.totals.estimated_cost_usd)}
                s={<Link href="/admin/ai-usage">{int(usage.totals.calls)} Claude calls · details</Link>}
              />
            )}
          </div>

          <div className="panel">
            <h2>Incidents per day</h2>
            <DailyBars
              rows={data.daily}
              series={[
                { key: "created", label: "New", color: "var(--series-1)" },
                { key: "resolved", label: "Resolved", color: "var(--series-2)" },
              ]}
            />
          </div>

          <div className="grid-2">
            <div className="panel">
              <h2>By category</h2>
              <HBars items={data.by_category.map((c) => ({ key: label(c.key), count: c.count }))} />
            </div>
            <div className="panel">
              <h2>By severity</h2>
              <HBars items={data.by_severity.map((c) => ({ key: label(c.key), count: c.count }))} />
            </div>
            <div className="panel">
              <h2>How well the log proves the root cause</h2>
              <HBars
                items={data.evidence_status.map((e) => ({ key: EVIDENCE_LABEL[e.evidence_status ?? ""] ?? "Unknown", count: e.count }))}
                empty="No completed investigations in this period."
              />
              <p className="note">Latest investigation of each incident created in the period.</p>
            </div>
            <div className="panel">
              <h2>By platform and source</h2>
              <HBars items={[...data.by_platform.map((c) => ({ key: c.key, count: c.count })), ...data.by_source.map((c) => ({ key: `via ${label(c.key)}`, count: c.count }))]} />
            </div>
          </div>

          <div className="panel">
            <h2>Repeating failures</h2>
            {data.top_repeating_failures.length === 0 ? (
              <p className="muted">No failure happened more than once in this period.</p>
            ) : (
              <table>
                <thead><tr><th>Failure (latest occurrence)</th><th>Error</th><th>Times</th><th>Last seen</th><th>Known fix</th></tr></thead>
                <tbody>
                  {data.top_repeating_failures.map((f) => (
                    <tr key={f.fingerprint}>
                      <td><Link href={`/incidents/${f.latest_incident_id}`}>{f.latest_title}</Link></td>
                      <td><code>{f.error_code ?? "—"}</code></td>
                      <td><Link href={`/incidents?fingerprint=${f.fingerprint}`}>{f.count}</Link></td>
                      <td className="muted">{new Date(f.last_seen).toLocaleString()}</td>
                      <td>{f.has_known_fix ? <span className="badge st-resolved">recorded</span> : <span className="muted">none yet</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>Most affected workflows and tasks</h2>
            {data.top_objects.length === 0 ? (
              <p className="muted">No incidents in this period name a workflow, session or task.</p>
            ) : (
              <table>
                <thead><tr><th>Workflow / task</th><th>Platform</th><th>Incidents</th><th>Still open</th></tr></thead>
                <tbody>
                  {data.top_objects.map((o) => (
                    <tr key={`${o.platform}-${o.object}`}>
                      <td><Link href={`/incidents?q=${encodeURIComponent(o.object)}`}>{o.object}</Link></td>
                      <td>{o.platform}</td>
                      <td>{o.count}</td>
                      <td>{o.open}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>Not measured yet</h2>
            <p className="muted">These are common operations KPIs that CrossSight cannot compute honestly from the data it records today, so they are not shown.</p>
            <ul>
              {data.not_available.map((n) => (
                <li key={n.metric}><strong>{n.metric}.</strong> {n.reason}</li>
              ))}
            </ul>
            <p className="note">{data.resolution_time.definition}</p>
          </div>
        </>
      )}
    </div>
  );
}
