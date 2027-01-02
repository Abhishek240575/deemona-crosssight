"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { int } from "@/components/Period";
import { api, evidenceLabel, Intelligence, label } from "@/lib/api";

const RANGES = [30, 90, 180, 365];

function Change({ earlier, recent }: { earlier: number; recent: number }) {
  const d = recent - earlier;
  if (d === 0) return <span className="muted">no change</span>;
  return <span style={{ fontWeight: 600 }}>{d > 0 ? `up ${d}` : `down ${-d}`}</span>;
}

export default function IntelligencePage() {
  const [days, setDays] = useState(90);
  const [data, setData] = useState<Intelligence | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setErr(null);
    api.intelligence(days).then(setData).catch((e) => setErr((e as Error).message));
  }, [days]);

  const half = Math.round(days / 2);

  return (
    <div>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>Incident Intelligence</h1>
          <div className="muted">Patterns across your incidents: what keeps failing, what has been fixed before, and what is trending. <Link href="/intelligence/knowledge">Knowledge base of real causes and fixes</Link></div>
        </div>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">
          {RANGES.map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && (
        <>
          <div className="panel">
            <h2>Open incidents with a known fix</h2>
            <p className="note">The same failure was resolved before and someone recorded how. Try that fix first.</p>
            {data.known_fixes_for_open_incidents.length === 0 ? (
              <p className="muted">No open incident matches a failure that was fixed before.</p>
            ) : (
              <table>
                <thead><tr><th>Open incident</th><th>Error</th><th>Recorded fix</th><th>From</th></tr></thead>
                <tbody>
                  {data.known_fixes_for_open_incidents.map((k) => (
                    <tr key={k.id}>
                      <td>
                        <Link href={`/incidents/${k.id}`}>{k.title}</Link>
                        <div className="note">{new Date(k.created_at).toLocaleString()}</div>
                      </td>
                      <td><code>{k.primary_error_code ?? "—"}</code></td>
                      <td style={{ maxWidth: 420 }}>{k.fix}</td>
                      <td className="note">
                        <Link href={`/incidents/${k.fixed_incident_id}`}>{k.fixed_title}</Link>
                        {k.fixed_at && <div>resolved {new Date(k.fixed_at).toLocaleDateString()}</div>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>Repeating failures</h2>
            {data.repeating_failures.length === 0 ? (
              <p className="muted">No failure happened more than once in this period.</p>
            ) : (
              <table>
                <thead>
                  <tr><th>Failure (latest)</th><th>Error</th><th>Times</th><th>Earlier {half} d / last {half} d</th><th>Open</th><th>Pipelines</th><th>Fix</th></tr>
                </thead>
                <tbody>
                  {data.repeating_failures.map((r) => (
                    <tr key={r.fingerprint}>
                      <td>
                        <Link href={`/incidents/${r.latest_incident_id}`}>{r.title}</Link>
                        <div className="note">first {new Date(r.first_seen).toLocaleDateString()} · last {new Date(r.last_seen).toLocaleDateString()}</div>
                      </td>
                      <td><code>{r.code ?? "—"}</code></td>
                      <td><Link href={`/incidents?fingerprint=${r.fingerprint}`}>{r.n}</Link></td>
                      <td>{r.earlier} / {r.recent}</td>
                      <td>{r.open}</td>
                      <td>{r.pipelines}</td>
                      <td>
                        {!r.has_fix ? <span className="muted">none recorded</span>
                          : r.recurred_after_fix ? <span className="badge out-denied">came back after the fix</span>
                          : <span className="badge st-resolved">recorded</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="grid-2">
            <div className="panel">
              <h2>Category trend</h2>
              {data.category_trends.length === 0 ? (
                <p className="muted">No incidents in this period.</p>
              ) : (
                <table>
                  <thead><tr><th>Category</th><th>Earlier {half} d</th><th>Last {half} d</th><th>Change</th></tr></thead>
                  <tbody>
                    {data.category_trends.map((t) => (
                      <tr key={t.category}>
                        <td>{label(t.category)}</td>
                        <td>{int(t.earlier)}</td>
                        <td>{int(t.recent)}</td>
                        <td><Change earlier={t.earlier} recent={t.recent} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
            <div className="panel">
              <h2>Most frequent error codes</h2>
              <p className="note">Click a code for its trend, affected jobs, systems and owner. <Link href={`/intelligence/patterns?days=${days}`}>All repeated codes, including database codes</Link></p>
              {data.error_codes.length === 0 ? (
                <p className="muted">No error codes recorded in this period.</p>
              ) : (
                <table>
                  <thead><tr><th>Code</th><th>Platform</th><th>Incidents</th><th>Change</th><th>Pipelines</th></tr></thead>
                  <tbody>
                    {data.error_codes.map((c) => (
                      <tr key={`${c.platform}-${c.code}`}>
                        <td><Link href={`/intelligence/patterns?${new URLSearchParams({ code: c.code, days: String(days) })}`}><code>{c.code}</code></Link></td>
                        <td>{c.platform}</td>
                        <td>{int(c.n)}</td>
                        <td><Change earlier={c.earlier} recent={c.recent} /></td>
                        <td>{c.pipelines}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          <div className="panel">
            <h2>Open incidents where the log doesn't prove the cause</h2>
            <p className="note">The latest investigation rated the root cause possible or insufficient evidence. What it said is missing is the next thing to collect.</p>
            {data.open_with_weak_evidence.length === 0 ? (
              <p className="muted">Every open, investigated incident has at least a probable root cause.</p>
            ) : (
              <table>
                <thead><tr><th>Incident</th><th>Evidence</th><th>Missing information</th></tr></thead>
                <tbody>
                  {data.open_with_weak_evidence.map((w) => (
                    <tr key={w.id}>
                      <td><Link href={`/incidents/${w.id}`}>{w.title}</Link></td>
                      <td><span className={`badge ev-${w.evidence_status}`}>{evidenceLabel(w.evidence_status)}</span></td>
                      <td>{w.missing && w.missing.length > 0 ? <ul style={{ margin: 0, paddingLeft: 18 }}>{w.missing.map((m, i) => <li key={i}>{m}</li>)}</ul> : <span className="muted">—</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          {data.notes.map((n) => <p key={n} className="note">{n}</p>)}
        </>
      )}
    </div>
  );
}
