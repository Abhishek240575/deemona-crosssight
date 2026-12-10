"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { DailyBars } from "@/components/Charts";
import { int } from "@/components/Period";
import { api, ErrorPattern, ErrorPatternRow, label } from "@/lib/api";

const RANGES = [30, 60, 90, 180, 365];

const CHANGE_TEXT = { rising: "rising", falling: "falling", steady: "steady" } as const;

function Tile({ k, v, s }: { k: string; v: React.ReactNode; s?: React.ReactNode }) {
  return (
    <div className="tile">
      <div className="k">{k}</div>
      <div className="v">{v}</div>
      {s && <div className="s">{s}</div>}
    </div>
  );
}

function PatternList({ days, onPick }: { days: number; onPick: (code: string) => void }) {
  const [items, setItems] = useState<ErrorPatternRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setErr(null);
    api.errorPatterns(days).then((r) => setItems(r.items)).catch((e) => setErr((e as Error).message));
  }, [days]);
  if (err) return <div className="banner err">{err}</div>;
  if (!items) return <p className="muted">Loading...</p>;
  if (items.length === 0) return <p className="muted">No error code occurred in more than one incident in the last {days} days.</p>;
  return (
    <table>
      <thead>
        <tr><th>Error code</th><th>Incidents</th><th>Earlier / recent half</th><th>Trend</th><th>Jobs</th><th>Open</th><th>Last seen</th></tr>
      </thead>
      <tbody>
        {items.map((p) => (
          <tr key={p.code}>
            <td><a href="#" onClick={(e) => { e.preventDefault(); onPick(p.code); }}><code>{p.code}</code></a>
              {!p.seen_as_primary_code && <div className="note">underlying code</div>}</td>
            <td>{int(p.n)}</td>
            <td>{p.earlier} / {p.recent}</td>
            <td>{CHANGE_TEXT[p.change]}</td>
            <td>{p.jobs}</td>
            <td>{p.open}</td>
            <td className="note">{new Date(p.last_seen).toLocaleDateString()}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PatternDetail({ code, days }: { code: string; days: number }) {
  const [d, setD] = useState<ErrorPattern | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setErr(null);
    setD(null);
    api.errorPattern(code, days).then(setD).catch((e) => setErr((e as Error).message));
  }, [code, days]);
  if (err) return <div className="banner err">{err}</div>;
  if (!d) return <p className="muted">Loading...</p>;
  const t = d.trend;
  const half = Math.round(d.window.days / 2);
  return (
    <>
      <div className="tiles">
        <Tile k="Incidents" v={int(d.occurrences)} s={`last ${d.window.days} days · ${d.open} open`} />
        <Tile k={`Earlier ${half} d / last ${half} d`} v={`${t.earlier} / ${t.recent}`} s={CHANGE_TEXT[t.change]} />
        <Tile k="Typical gap" v={t.median_days_between === null ? "—" : `${t.median_days_between} days`} s="median between occurrences" />
        <Tile k="Affected jobs" v={d.affected_jobs.length} s={d.platforms.map((p) => p.platform).join(", ")} />
        <Tile
          k="Recurring owner"
          v={d.recurring_owner ? d.recurring_owner.owner : "—"}
          s={d.recurring_owner ? `${d.recurring_owner.incidents} of ${d.occurrences} incidents`
            : d.owners.length > 1 ? "no single owner (tie)" : "no SLA owner recorded"}
        />
      </div>
      {d.truncated && <div className="banner warn">Only the first 5,000 incidents in the period were counted.</div>}

      <div className="panel">
        <h2>Frequency trend</h2>
        <p className="note">
          {d.as_primary_code > 0 && `${d.as_primary_code} as the primary error code`}
          {d.as_primary_code > 0 && d.as_underlying_code > 0 && " · "}
          {d.as_underlying_code > 0 && `${d.as_underlying_code} as the underlying code inside another error`}
          {t.busiest_bucket && ` · busiest ${t.bucket_days === 1 ? "day" : "week"}: ${t.busiest_bucket.day} (${t.busiest_bucket.occurrences})`}
        </p>
        <DailyBars rows={t.series} series={[{ key: "occurrences", label: t.bucket_days === 1 ? "Incidents per day" : "Incidents per 7 days", color: "var(--series-1)" }]} />
      </div>

      <div className="grid-2">
        <div className="panel">
          <h2>Affected jobs</h2>
          <table>
            <thead><tr><th>Job</th><th>Incidents</th><th>Open</th><th>Business owner</th><th>Last</th></tr></thead>
            <tbody>
              {d.affected_jobs.map((j) => (
                <tr key={`${j.platform}-${j.pipeline}`}>
                  <td>
                    {j.pipeline ? <Link href={`/incidents?q=${encodeURIComponent(j.pipeline)}`}>{j.pipeline}</Link> : <span className="muted">not named in the log</span>}
                    <div className="note">{j.platform}{j.sessions.length ? ` · ${j.sessions.join(", ")}` : ""}{j.criticality ? ` · ${j.criticality}` : ""}</div>
                  </td>
                  <td>{j.incidents}</td>
                  <td>{j.open}</td>
                  <td>{j.business_owner ?? <span className="muted">{j.has_sla ? "not recorded" : "no SLA"}</span>}</td>
                  <td><Link href={`/incidents/${j.latest_incident_id}`} className="note">{new Date(j.last_seen).toLocaleDateString()}</Link></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="panel">
          <h2>Affected systems</h2>
          {d.affected_systems.length === 0 && d.business_services.length === 0 ? (
            <p className="muted">The logs name no repository, Integration Service, Secure Agent, runtime environment or connection, and no SLA records a business service.</p>
          ) : (
            <table>
              <thead><tr><th>System</th><th>Kind</th><th>Incidents</th></tr></thead>
              <tbody>
                {d.affected_systems.map((s) => (
                  <tr key={`${s.kind}-${s.name}`}><td><code>{s.name}</code></td><td>{s.kind}</td><td>{s.incidents}</td></tr>
                ))}
                {d.business_services.map((s) => (
                  <tr key={`svc-${s.service}`}><td>{s.service}</td><td>Business service (SLA)</td><td>{s.incidents}</td></tr>
                ))}
              </tbody>
            </table>
          )}
          <h3 style={{ marginTop: 14 }}>Owners</h3>
          {d.owners.length === 0 ? <p className="muted">No affected pipeline has an SLA with a business owner. Add one under SLA &amp; Business Impact.</p> : (
            <ul style={{ margin: 0 }}>
              {d.owners.map((o) => <li key={o.owner}><b>{o.owner}</b>{o.email ? ` (${o.email})` : ""}: {o.incidents} incident{o.incidents === 1 ? "" : "s"} on {o.pipelines.join(", ")}</li>)}
            </ul>
          )}
          {d.incidents_without_owner > 0 && <p className="note">{d.incidents_without_owner} incident{d.incidents_without_owner === 1 ? " is" : "s are"} on pipelines with no recorded owner.</p>}
        </div>
      </div>

      <div className="panel">
        <h2>Recorded fixes</h2>
        {d.fixes.length === 0 ? <p className="muted">Nobody has recorded a fix for this code yet.</p> : (
          <>
            <ul style={{ margin: 0 }}>
              {d.fixes.map((f) => <li key={f.incident_id}>{f.fix} <span className="note">· <Link href={`/incidents/${f.incident_id}`}>{f.title}</Link>, {new Date(f.resolved_at).toLocaleDateString()}</span></li>)}
            </ul>
            {d.occurrences_after_last_fix !== null && (
              <p className={d.occurrences_after_last_fix > 0 ? "banner warn" : "note"} style={{ marginTop: 8 }}>
                {d.occurrences_after_last_fix > 0 ? `It came back ${d.occurrences_after_last_fix} time${d.occurrences_after_last_fix === 1 ? "" : "s"} after the latest fix.` : "It has not come back since the latest fix."}
              </p>
            )}
          </>
        )}
      </div>

      <div className="panel">
        <h2>Incidents</h2>
        <table>
          <thead><tr><th>Incident</th><th>Job</th><th>Status</th><th>Logged</th></tr></thead>
          <tbody>
            {d.incidents.map((i) => (
              <tr key={i.id}>
                <td><Link href={`/incidents/${i.id}`}>{i.title}</Link></td>
                <td>{i.pipeline ?? "—"}</td>
                <td><span className={`badge st-${i.status}`}>{label(i.status)}</span></td>
                <td className="note">{new Date(i.created_at).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {d.occurrences > d.incidents.length && <p className="note">Showing the latest {d.incidents.length} of {d.occurrences}.</p>}
      </div>

      <details className="note">
        <summary>How these figures are counted</summary>
        <ul>{Object.entries(d.definitions).map(([k, v]) => <li key={k}><b>{label(k)}:</b> {v}</li>)}</ul>
      </details>
    </>
  );
}

function PatternsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const code = params.get("code") ?? "";
  const days = Number(params.get("days")) || 60;
  const [input, setInput] = useState(code);
  useEffect(() => setInput(code), [code]);

  const go = (c: string, d = days) => router.push(`/intelligence/patterns?${new URLSearchParams(c ? { code: c, days: String(d) } : { days: String(d) })}`);

  return (
    <div className="viz-root">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <div className="note"><Link href="/intelligence">Incident Intelligence</Link> / Error patterns</div>
          <h1>{code ? <>Pattern: <code>{code}</code></> : "Error patterns"}</h1>
          <div className="muted">How often an error code comes back, on which jobs and systems, and whose business it affects. Counted from your incidents, no AI.</div>
        </div>
        <div className="row">
          <form onSubmit={(e) => { e.preventDefault(); if (input.trim()) go(input.trim()); }} className="row">
            <input placeholder="Error code, e.g. ORA-12541" value={input} onChange={(e) => setInput(e.target.value)} aria-label="Error code" />
            <button type="submit">Show</button>
          </form>
          <select value={days} onChange={(e) => go(code, Number(e.target.value))} aria-label="Period">
            {RANGES.map((d) => <option key={d} value={d}>Last {d} days</option>)}
          </select>
        </div>
      </div>
      {code ? (
        <>
          <p><Link href={`/intelligence/patterns?days=${days}`}>All repeated error codes</Link></p>
          <PatternDetail code={code} days={days} />
        </>
      ) : (
        <div className="panel">
          <h2>Repeated error codes</h2>
          <p className="note">Codes seen in two or more incidents, including database and system codes found inside Informatica errors.</p>
          <PatternList days={days} onPick={(c) => go(c)} />
        </div>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <PatternsPage />
    </Suspense>
  );
}
