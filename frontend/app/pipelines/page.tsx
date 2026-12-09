"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { HBars } from "@/components/Charts";
import { int } from "@/components/Period";
import { api, label, PipelineDetail, PipelineRow } from "@/lib/api";

const RANGES = [30, 90, 365];

function Detail({ name, platform, days, onClose }: { name: string; platform: string; days: number; onClose: () => void }) {
  const [d, setD] = useState<PipelineDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setD(null);
    setErr(null);
    api.pipelineDetail(name, platform, days).then(setD).catch((e) => setErr((e as Error).message));
  }, [name, platform, days]);

  return (
    <div className="panel" style={{ borderColor: "var(--accent)" }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>{name} <span className="note">{platform}</span></h2>
        <button className="secondary" onClick={onClose}>Close</button>
      </div>
      {err && <div className="banner err">{err}</div>}
      {d && (
        <>
          <h3>Distinct failures</h3>
          {d.failures.length === 0 ? (
            <p className="muted">No error fingerprints recorded for this pipeline.</p>
          ) : (
            <table>
              <thead><tr><th>Failure (latest)</th><th>Error</th><th>Times</th><th>Last seen</th><th>Last recorded fix</th></tr></thead>
              <tbody>
                {d.failures.map((f) => (
                  <tr key={f.fingerprint}>
                    <td>{f.title}</td>
                    <td><code>{f.code ?? "—"}</code></td>
                    <td><Link href={`/incidents?fingerprint=${f.fingerprint}`}>{f.n}</Link></td>
                    <td className="muted">{new Date(f.last_seen).toLocaleString()}</td>
                    <td>{f.fix ?? <span className="muted">none yet</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <div className="grid-2" style={{ marginTop: 12 }}>
            <div>
              <h3>By category</h3>
              <HBars items={d.categories.map((c) => ({ key: label(c.key), count: c.count }))} />
            </div>
            <div>
              <h3>Incidents</h3>
              <table>
                <tbody>
                  {d.incidents.slice(0, 15).map((i) => (
                    <tr key={i.id}>
                      <td><Link href={`/incidents/${i.id}`}>{i.title}</Link>{i.session && <div className="note">session {i.session}</div>}</td>
                      <td><span className={`badge st-${i.status}`}>{label(i.status)}</span></td>
                      <td className="muted">{new Date(i.created_at).toLocaleDateString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {d.incidents.length > 15 && (
                <p className="note"><Link href={`/incidents?q=${encodeURIComponent(name)}`}>All {d.incidents.length} incidents</Link></p>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

export default function PipelinesPage() {
  const [days, setDays] = useState(90);
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<{ items: PipelineRow[]; incidents_without_pipeline_name: number; note: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<{ name: string; platform: string } | null>(null);

  useEffect(() => {
    setErr(null);
    api.pipelines(days, query).then(setData).catch((e) => setErr((e as Error).message));
  }, [days, query]);

  return (
    <div className="viz-root">
      <h1>Pipelines</h1>
      <p className="muted">Workflows, sessions and IICS tasks that have failed, grouped from your incidents.</p>
      <div className="row" style={{ marginBottom: 12 }}>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">
          {RANGES.map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <form className="inline-form" onSubmit={(e) => { e.preventDefault(); setQuery(q.trim()); }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by name" aria-label="Filter by name" />
          <button className="secondary" type="submit">Filter</button>
        </form>
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && (
        <>
          <div className="banner info">{data.note}</div>
          {open && <Detail {...open} days={days} onClose={() => setOpen(null)} />}
          <div className="panel">
            {data.items.length === 0 ? (
              <p className="muted">No incidents in this period name a workflow, session or task.</p>
            ) : (
              <table>
                <thead>
                  <tr><th>Pipeline</th><th>Platform</th><th>Incidents</th><th>Open</th><th>Critical/high</th><th>Distinct failures</th><th>Most common</th><th>Last failure</th></tr>
                </thead>
                <tbody>
                  {data.items.map((p) => (
                    <tr key={`${p.platform}-${p.name}`}>
                      <td>
                        <button className="link" style={{ color: "var(--accent)" }} onClick={() => setOpen({ name: p.name, platform: p.platform })}>{p.name}</button>
                        {p.folders && p.folders.length > 0 && <div className="note">{p.folders.join(", ")}</div>}
                      </td>
                      <td>{p.platform}</td>
                      <td>{int(p.incidents)}</td>
                      <td>{int(p.open)}</td>
                      <td>{int(p.critical_high)}</td>
                      <td>{int(p.distinct_failures)}</td>
                      <td>
                        {p.top_category ? label(p.top_category) : "—"}
                        {p.top_error_code && <div className="note"><code>{p.top_error_code}</code></div>}
                      </td>
                      <td className="muted">{new Date(p.last_seen).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {data.incidents_without_pipeline_name > 0 && (
              <p className="note">{int(data.incidents_without_pipeline_name)} incident(s) in this period don't name a workflow, session or task and are not counted here.</p>
            )}
          </div>
        </>
      )}
    </div>
  );
}
