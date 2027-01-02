"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { int } from "@/components/Period";
import { api, evidenceLabel, InvestigationList, label } from "@/lib/api";

const PAGE = 50;
const EVIDENCE = [
  ["", "Any evidence status"],
  ["confirmed", "Stated by the log"],
  ["probable", "Probable"],
  ["possible", "Possible"],
  ["insufficient_evidence", "Insufficient evidence"],
];
const RANGES = [7, 30, 90, 365];

export default function InvestigationsPage() {
  const [days, setDays] = useState(90);
  const [status, setStatus] = useState("");
  const [evidence, setEvidence] = useState("");
  const [latestOnly, setLatestOnly] = useState(false);
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<InvestigationList | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setErr(null);
    const params: Record<string, string> = { days: String(days), limit: String(PAGE), offset: String(offset) };
    if (status) params.status = status;
    if (evidence) params.evidence_status = evidence;
    if (latestOnly) params.latest_only = "true";
    api.investigations(params).then(setData).catch((e) => setErr((e as Error).message));
  }, [days, status, evidence, latestOnly, offset]);

  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    setOffset(0);
    set(v);
  };
  const s = data?.summary;

  return (
    <div>
      <h1>Investigations</h1>
      <p className="muted">
        Every Claude investigation run in your tenant, newest first. Re-running an incident adds a new run; earlier runs are kept so you can
        see how the conclusion changed.
      </p>

      <div className="row" style={{ marginBottom: 12 }}>
        <select value={days} onChange={(e) => reset(setDays)(Number(e.target.value))} aria-label="Period">
          {RANGES.map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <select value={status} onChange={(e) => reset(setStatus)(e.target.value)} aria-label="Run status">
          <option value="">Succeeded and failed</option>
          <option value="succeeded">Succeeded</option>
          <option value="failed">Failed</option>
        </select>
        <select value={evidence} onChange={(e) => reset(setEvidence)(e.target.value)} aria-label="Evidence status">
          {EVIDENCE.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <label className="row" style={{ gap: 6 }}>
          <input type="checkbox" checked={latestOnly} onChange={(e) => reset(setLatestOnly)(e.target.checked)} />
          Latest run per incident only
        </label>
      </div>

      {err && <div className="banner err">{err}</div>}
      {s && (
        <div className="tiles">
          <div className="tile"><div className="k">Runs</div><div className="v">{int(s.total)}</div><div className="s">across {int(s.incidents)} incidents</div></div>
          <div className="tile"><div className="k">Succeeded</div><div className="v">{int(s.succeeded)}</div><div className="s">{int(s.failed)} failed</div></div>
          <div className="tile"><div className="k">Stated by the log</div><div className="v">{int(s.confirmed)}</div><div className="s">root cause quoted from the log</div></div>
          <div className="tile"><div className="k">Flagged for human review</div><div className="v">{int(s.needs_review)}</div></div>
        </div>
      )}

      {data && (
        <div className="panel">
          {data.items.length === 0 ? (
            <p className="muted">No investigations match these filters.</p>
          ) : (
            <table>
              <thead>
                <tr><th>When</th><th>Incident</th><th>Root cause</th><th>Evidence</th><th>Category</th><th>Run</th><th>Model · tokens</th></tr>
              </thead>
              <tbody>
                {data.items.map((r) => (
                  <tr key={r.id}>
                    <td className="muted" style={{ whiteSpace: "nowrap" }}>{new Date(r.created_at).toLocaleString()}</td>
                    <td>
                      <Link href={`/incidents/${r.incident_id}`}>{r.incident_title}</Link>
                      <div className="note">{r.platform}</div>
                    </td>
                    <td style={{ maxWidth: 380 }}>
                      {r.status === "failed" ? (
                        <span className="badge out-failure" title={r.error ?? ""}>analysis failed</span>
                      ) : (
                        <>
                          {r.root_cause ?? <span className="muted">—</span>}
                          {r.alternatives > 0 && <div className="note">{r.alternatives} alternative explanation{r.alternatives > 1 ? "s" : ""} considered</div>}
                          {r.needs_review && <div className="note">Flagged for human review</div>}
                        </>
                      )}
                    </td>
                    <td>{r.evidence_status ? <span className={`badge ev-${r.evidence_status}`}>{evidenceLabel(r.evidence_status)}</span> : <span className="muted">—</span>}</td>
                    <td>{r.category ? label(r.category) : <span className="muted">—</span>}</td>
                    <td>{r.run_number} of {r.runs_for_incident}</td>
                    <td className="note">
                      {r.model}
                      {r.input_tokens !== null && <div>{int(r.input_tokens)} in · {int(r.output_tokens ?? 0)} out</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {data.total > PAGE && (
            <div className="row" style={{ marginTop: 12 }}>
              <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
              <span className="muted">{offset + 1}–{Math.min(offset + PAGE, data.total)} of {int(data.total)}</span>
              <button className="secondary" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
