"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { REPAIR_TEXT } from "@/components/Rca";
import { RepairBadge } from "@/components/Repair";
import { api, RepairList } from "@/lib/api";

const PAGE = 50;

export default function RepairsPage() {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [d, setD] = useState<RepairList | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    api.repairs({ limit: String(PAGE), offset: String(offset), status }).then((x) => { if (!gone) setD(x); }).catch((e) => setErr((e as Error).message));
    return () => { gone = true; };
  }, [status, offset]);

  return (
    <>
      <h1>Repair Centre</h1>
      <p className="muted">Proposed corrections of stored mappings. Start one from a mapping version, or from an incident with a mapping added to it.</p>
      {err && <div className="banner err">{err}</div>}
      <div className="panel">
        <label className="row" style={{ marginBottom: 10 }}>Show
          <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">all repairs</option><option value="proposed">proposed</option><option value="needs_information">needs an answer</option>
            <option value="refused">no change made</option><option value="failed">failed</option>
          </select>
        </label>
        {d && d.items.length === 0 && <p>{status ? "None with this status." : <>No repair yet. Open a version under <Link href="/mappings">Mappings</Link> to start.</>}</p>}
        {d && d.items.length > 0 && (
          <table>
            <thead><tr><th>Mapping</th><th>Status</th><th>Kind</th><th>Result</th><th>Started</th></tr></thead>
            <tbody>
              {d.items.map((r) => (
                <tr key={r.id}>
                  <td><Link href={`/repairs/${r.id}`}>{r.mapping}</Link><div className="muted">version {r.version_no}{r.folder && `, folder ${r.folder}`}</div></td>
                  <td><RepairBadge status={r.status} /></td>
                  <td>{REPAIR_TEXT[r.repair_type] ?? r.repair_type}</td>
                  <td>{r.reason}</td>
                  <td>{new Date(r.created_at).toLocaleString()}<div className="muted">{r.created_by_email}</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {d && d.total > PAGE && (
          <div className="row" style={{ marginTop: 10 }}>
            <button type="button" className="secondary" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>Newer</button>
            <span className="muted">{offset + 1} to {Math.min(offset + PAGE, d.total)} of {d.total}</span>
            <button type="button" className="secondary" disabled={offset + PAGE >= d.total} onClick={() => setOffset(offset + PAGE)}>Older</button>
          </div>
        )}
      </div>
    </>
  );
}
