"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { CAUSE_TEXT, duration, MATCH_TEXT, OUTCOME_TEXT } from "@/components/Rca";
import { api, KnowledgeBase, label, ResolutionRecord } from "@/lib/api";

function Share({ k, n, of, s }: { k: string; n: number; of: number; s: string }) {
  return (
    <div className="tile">
      <div className="k">{k}</div>
      <div className="v">{of ? `${n} of ${of}` : "—"}</div>
      <div className="s">{of ? s : "No verified records yet"}</div>
    </div>
  );
}

export default function KnowledgePage() {
  const [q, setQ] = useState("");
  const [outcome, setOutcome] = useState("");
  const [data, setData] = useState<KnowledgeBase | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      api.knowledgeBase(q.trim(), outcome).then((d) => { if (live) { setData(d); setErr(null); } }).catch((e) => { if (live) setErr((e as Error).message); });
    }, 250);
    return () => { live = false; clearTimeout(t); };
  }, [q, outcome]);

  const s = data?.stats;
  return (
    <div>
      <div style={{ marginBottom: 12 }}>
        <div className="note"><Link href="/intelligence">Incident Intelligence</Link> / Knowledge base</div>
        <h1>Knowledge base</h1>
        <div className="muted">How your incidents were really resolved, and how CrossSight&apos;s suggestions held up.</div>
      </div>
      {err && <div className="banner err">{err}</div>}
      {s && (
        <div className="tiles">
          <div className="tile"><div className="k">Resolutions recorded</div><div className="v">{s.recorded}</div><div className="s">{s.causes_verified} with a verified cause</div></div>
          <Share k="Suggested cause was right" n={s.causes_correct} of={s.causes_judged} s={s.causes_partly ? `${s.causes_partly} more partly right` : "where the real cause was verified"} />
          <Share k="Recommended fix worked" n={s.fixes_worked} of={s.fixes_judged} s="where it was applied and the result is known" />
          <div className="tile"><div className="k">Typical time to resolve</div><div className="v">{s.median_minutes == null ? "—" : duration(s.median_minutes)}</div><div className="s">median of fixes that worked, fully or partly</div></div>
        </div>
      )}
      {data && data.accuracy_by_status.length > 0 && (
        <div className="panel">
          <h2>Can you trust the status labels?</h2>
          <table>
            <thead><tr><th>CrossSight said</th><th>Verified causes</th><th>Suggestion was right</th></tr></thead>
            <tbody>{data.accuracy_by_status.map((a) => <tr key={a.status}><td>{CAUSE_TEXT[a.status].split(",")[0]}</td><td>{a.judged}</td><td>{a.correct}</td></tr>)}</tbody>
          </table>
        </div>
      )}
      <div className="panel">
        <div className="row" style={{ marginBottom: 8 }}>
          <input aria-label="Search" placeholder="Search by error code, cause, fix or job" value={q} onChange={(e) => setQ(e.target.value)} style={{ flex: 1, minWidth: 220 }} />
          <select aria-label="Result" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="">All results</option>
            {(Object.keys(OUTCOME_TEXT) as ResolutionRecord["outcome"][]).map((o) => <option key={o} value={o}>{OUTCOME_TEXT[o]}</option>)}
          </select>
        </div>
        {data && data.entries.length === 0 && (
          <p className="muted">{q || outcome ? "Nothing matches." : "Nothing recorded yet. Open an incident and choose Record the resolution."}</p>
        )}
        {data && data.entries.length > 0 && (
          <table>
            <thead><tr><th>Incident</th><th>Actual cause</th><th>Fix applied</th><th>Result</th><th>Time</th></tr></thead>
            <tbody>
              {data.entries.map((e) => (
                <tr key={e.incident_id}>
                  <td><Link href={`/incidents/${e.incident_id}`}>{e.title}</Link><div className="note">{e.primary_error_code ? `${e.primary_error_code} · ` : ""}{label(e.category)} · {new Date(e.created_at).toLocaleDateString()}</div></td>
                  <td>{e.confirmed_root_cause}<div className="note">{e.cause_verified ? "Verified" : "Believed, not verified"} · {MATCH_TEXT[e.cause_match]}</div></td>
                  <td>{e.applied_solution}</td>
                  <td><span className={`badge out-${e.outcome}`}>{OUTCOME_TEXT[e.outcome]}</span>{e.seen_since > 0 && <div className="note">Same failure seen {e.seen_since} time{e.seen_since === 1 ? "" : "s"} since</div>}</td>
                  <td style={{ whiteSpace: "nowrap" }}>{duration(e.minutes_to_resolve)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
