"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { LevelBadge, LEVELS, StateBadge } from "@/components/Validation";
import { api, ValidationList } from "@/lib/api";

const PAGE = 50;

export default function ValidationPage() {
  const [offset, setOffset] = useState(0);
  const [d, setD] = useState<ValidationList | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    api.validations({ limit: String(PAGE), offset: String(offset) }).then((x) => { if (!gone) setD(x); }).catch((e) => setErr((e as Error).message));
    return () => { gone = true; };
  }, [offset]);

  return (
    <>
      <h1>Validation Centre</h1>
      <p className="muted">How far each proposed repair has been checked. Every result here is stored; a level without one shows as not run.</p>
      {err && <div className="banner err">{err}</div>}
      <div className="panel" style={{ overflowX: "auto" }}>
        {d && d.items.length === 0 && <p>No proposed repair yet. They come from the <Link href="/repairs">Repair Centre</Link>.</p>}
        {d && d.items.length > 0 && (
          <table>
            <thead><tr><th>Repair</th><th>State</th>{LEVELS.map(([k, t]) => <th key={k}>{t}</th>)}</tr></thead>
            <tbody>
              {d.items.map(({ repair: r, state, levels }) => (
                <tr key={r.id}>
                  <td><Link href={`/validation/${r.id}`}>{r.mapping}</Link><div className="muted">version {r.version_no}{r.folder && `, folder ${r.folder}`} · {new Date(r.created_at).toLocaleString()}</div></td>
                  <td><StateBadge state={state} /></td>
                  {LEVELS.map(([k]) => <td key={k}><LevelBadge status={levels[k] ?? "not_run"} /></td>)}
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
