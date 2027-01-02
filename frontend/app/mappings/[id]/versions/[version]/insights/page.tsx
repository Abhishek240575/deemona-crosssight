"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, ImpactReports, PerformanceReport } from "@/lib/api";

const KIND: Record<string, string> = {
  source: "Source", target: "Target", lookup_object: "Lookup table", reusable: "Reusable transformation", mapplet: "Mapplet", session: "Session", workflow: "Workflow",
  connection: "Connection", parameter_file: "Parameter file", transformation: "Transformation", mapping: "Mapping parameter", service: "Service parameter",
};
const AS: Record<string, string> = { source: "reads it", target: "writes it", lookup_object: "looks it up" };

function NotSeen({ items }: { items: string[] }) {
  return <details style={{ marginTop: 10 }}><summary>What this can&apos;t see ({items.length})</summary><ul className="muted">{items.map((x) => <li key={x}>{x}</li>)}</ul></details>;
}

function Basis({ source }: { source: string }) {
  return source ? <a href={source} target="_blank" rel="noreferrer">Informatica documentation</a> : <span>general knowledge, not an Informatica page</span>;
}

function Performance({ version }: { version: string }) {
  const [d, setD] = useState<PerformanceReport | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.performance(version).then(setD).catch((e) => setErr((e as Error).message)); }, [version]);
  const measure = async () => {
    setBusy(true); setErr(null);
    const form = new FormData();
    form.append("file", file!);
    try { setD(await api.measurePerformance(version, form)); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  return (
    <div className="panel">
      <h2>Performance</h2>
      <p className="muted">Found in the design by fixed rules. No gain has been measured: run the mapping before and after a change, with the same input, to know.</p>
      {err && <div className="banner err">{err}</div>}
      {!d && !err && <p className="muted">Loading…</p>}
      {d && (
        <>
          {d.findings.length === 0 && <p>None of the rules applies to this mapping. That does not mean it is fast.</p>}
          {d.findings.map((f, i) => (
            <div className="hyp" key={i}>
              <b>{f.title}</b> <span className="muted">{f.transformation || "session"}{f.line > 0 && ` · line ${f.line}`}</span>
              <p style={{ margin: "6px 0", overflowWrap: "anywhere" }}><b>Now:</b> {f.current}</p>
              <p style={{ margin: "6px 0" }}><b>Suggestion:</b> {f.proposed}</p>
              <details>
                <summary>Why, side effects and how to check</summary>
                <ul>
                  <li><b>Why:</b> {f.reasoning}</li><li><b>Expected:</b> {f.benefit} Not measured.</li><li><b>Side effects:</b> {f.side_effects}</li>
                  <li><b>How to check:</b> {f.validation}</li><li><b>Rests on:</b> <Basis source={f.source} /></li>
                </ul>
              </details>
            </div>
          ))}
          <h3>Where a run spends its time</h3>
          {d.run ? (
            <>
              <p>{d.run.busiest ? <>The <b>{d.run.busiest.stage} stage</b> ({d.run.busiest.thread}) was busiest, {d.run.busiest.busy_percent.toFixed(1)}% of its time. Look there first.</> : "No thread stands out as the slowest."} <span className="muted">From {d.run.incident_id ? <Link href={`/incidents/${d.run.incident_id}`}>{d.run.origin}</Link> : d.run.origin}. How to read this: <Basis source={d.run.source} />.</span></p>
              <div style={{ overflowX: "auto" }}>
                <table>
                  <thead><tr><th>Thread</th><th>Stage</th><th>Starts at</th><th>Run time</th><th>Idle</th><th>Busy</th></tr></thead>
                  <tbody>{d.run.threads.map((t, i) => <tr key={i}><td><code>{t.thread}</code></td><td>{t.stage}</td><td>{t.point}</td><td>{t.run_seconds?.toFixed(1) ?? "not given"} s</td><td>{t.idle_seconds?.toFixed(1) ?? "not given"} s</td><td>{t.busy_percent.toFixed(1)}%</td></tr>)}</tbody>
                </table>
              </div>
            </>
          ) : <p className="muted">No log of this mapping with thread statistics is stored.</p>}
          <div className="inline-form" style={{ marginTop: 10 }}>
            <input aria-label="Session log" type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            <button type="button" className="secondary" disabled={!file || busy} onClick={measure}>{busy ? "Reading…" : "Read a session log"}</button>
            <span className="muted">The log is not stored.</span>
          </div>
          <NotSeen items={d.not_seen} />
        </>
      )}
    </div>
  );
}

function Impact({ version }: { version: string }) {
  const [d, setD] = useState<ImpactReports | null>(null);
  const [focus, setFocus] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    api.impact(version, focus).then((x) => { if (!gone) setD(x); }).catch((e) => { if (!gone) setErr((e as Error).message); });
    return () => { gone = true; };
  }, [version, focus]);
  if (err) return <div className="banner err">{err}</div>;
  if (!d) return <p className="muted">Loading…</p>;
  return (
    <>
      <div className="panel">
        <h2>Dependencies and impact</h2>
        <label className="row">Look at
          <select value={focus} onChange={(e) => setFocus(e.target.value)}><option value="">the whole mapping</option>{d.transformations.map((t) => <option key={t}>{t}</option>)}</select>
        </label>
        {focus && <p className="muted">Sources, targets and transformations are narrowed to what is connected to {focus}. The other reports cover the whole mapping.</p>}
        {d.unread_versions > 0 && <p className="banner warn">{d.unread_versions} stored {d.unread_versions === 1 ? "version has" : "versions have"} not been read, so other mappings may be missing here.</p>}
      </div>
      {d.reports.map((r) => (
        <div className="panel" key={r.key} style={{ overflowX: "auto" }}>
          <h2>{r.title}</h2>
          {r.rows.length === 0 ? <p>Nothing found in this export.</p> : (
            <table>
              <thead><tr><th>What</th><th>Name</th><th>{r.key === "parameters" ? "Used in" : "Through"}</th><th>{r.key === "upstream" ? "Stored mappings that write it" : r.key === "downstream" ? "Stored mappings that read it" : "Other stored mappings"}</th></tr></thead>
              <tbody>
                {r.rows.map((x, i) => (
                  <tr key={i}>
                    <td>{KIND[x.kind] ?? x.kind}</td>
                    <td style={{ overflowWrap: "anywhere" }}>{x.name}{x.fields.length > 0 && <div className="muted">{x.fields.slice(0, 12).join(", ")}{x.fields.length > 12 && ` and ${x.fields.length - 12} more`}</div>}</td>
                    <td style={{ overflowWrap: "anywhere" }}>{x.through}</td>
                    <td>{x.others.length === 0 ? <span className="muted">{x.kind === "transformation" || r.key === "parameters" && x.kind !== "parameter_file" ? "not searched" : "none found"}</span> : x.others.map((o) => <div key={o.version_id}><Link href={`/mappings/${o.mapping_id}/versions/${o.version_id}`}>{o.mapping}</Link> {AS[o.as] && <span className="muted">{AS[o.as]}</span>}</div>)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <NotSeen items={r.not_seen} />
        </div>
      ))}
    </>
  );
}

export default function InsightsPage() {
  const { id, version } = useParams<{ id: string; version: string }>();
  return (
    <>
      <p><Link href="/mappings">Mappings</Link> / <Link href={`/mappings/${id}`}>Mapping</Link> / <Link href={`/mappings/${id}/versions/${version}`}>Version</Link></p>
      <h1>Performance and impact</h1>
      <Performance version={version} />
      <Impact version={version} />
    </>
  );
}
