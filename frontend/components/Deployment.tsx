"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import Link from "next/link";
import { useSession } from "@/components/Session";
import { api, DeploymentRow, DeploymentStatus, Repair } from "@/lib/api";
import { can } from "@/lib/auth";

const STATUS: Record<DeploymentStatus, [string, string]> = {
  awaiting_approval: ["waiting for approval", "sev-medium"], approved: ["approved, not started", "rm-proposed"], released: ["started, not confirmed", "sev-medium"],
  succeeded: ["import confirmed", "st-resolved"], failed: ["failed", "sev-high"], rejected: ["rejected", "sev-high"], cancelled: ["cancelled", ""], invalidated: ["withdrawn", "sev-high"],
};

export function DeploymentBadge({ status }: { status: DeploymentStatus }) {
  return <span className={`badge ${STATUS[status][1]}`}>{STATUS[status][0]}</span>;
}

export const target = (d: { environment_kind: string; environment: string; repository: string; folder: string }) =>
  `${d.environment} (${d.environment_kind === "production" ? "production" : "not production"}), folder ${d.folder} of ${d.repository}`;

/** Earlier deployments of a repair, and the form to ask for a new one. */
export function DeploymentRequest({ repair }: { repair: Repair }) {
  const { me } = useSession();
  const router = useRouter();
  const [rows, setRows] = useState<DeploymentRow[]>([]);
  const [f, setF] = useState({ environment_kind: "", environment: "", repository: "", folder: repair.folder, comment: "", high_risk: false });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.deployments({ repair_id: repair.id }).then((x) => setRows(x.items)).catch((e) => setErr((e as Error).message)); }, [repair.id]);
  const ask = async () => {
    setBusy(true); setErr(null);
    try { router.push(`/deployments/${(await api.requestDeployment({ repair_id: repair.id, ...f })).id}`); } catch (e) { setErr((e as Error).message); setBusy(false); }
  };
  return (
    <div className="panel">
      <h2>Deployment</h2>
      {rows.length > 0 && <ul>{rows.map((d) => <li key={d.id}><Link href={`/deployments/${d.id}`}>{d.kind === "rollback" ? "Rollback in " : ""}{target(d)}</Link> <DeploymentBadge status={d.status} /></li>)}</ul>}
      {!can(me, "mappings:deploy") ? <p className="muted">Your role can read deployments but not ask for one.</p> : (
        <>
          <p className="muted">Ask for approval to bring this exact file into one PowerCenter folder. Production needs a passed import and test run first, and someone else has to approve it.</p>
          <div className="form-grid">
            <label>Kind of environment
              <select value={f.environment_kind} onChange={(e) => setF({ ...f, environment_kind: e.target.value })}><option value="">Choose</option><option value="non_production">Not production</option><option value="production">Production</option></select>
            </label>
            <label>Environment name<input value={f.environment} maxLength={200} onChange={(e) => setF({ ...f, environment: e.target.value })} /></label>
            <label>Repository<input value={f.repository} maxLength={300} placeholder="As PowerCenter spells it" onChange={(e) => setF({ ...f, repository: e.target.value })} /></label>
            <label>Folder<input value={f.folder} maxLength={300} onChange={(e) => setF({ ...f, folder: e.target.value })} /></label>
          </div>
          <label style={{ display: "block", margin: "10px 0", fontSize: 13 }} className="muted">Why this should be deployed
            <textarea value={f.comment} maxLength={2000} rows={2} style={{ width: "100%" }} onChange={(e) => setF({ ...f, comment: e.target.value })} />
          </label>
          <label style={{ display: "block", margin: "10px 0" }}><input type="checkbox" checked={f.high_risk} onChange={(e) => setF({ ...f, high_risk: e.target.checked })} /> Treat as high risk (production then needs two approvers)</label>
          {err && <div className="banner err">{err}</div>}
          <button type="button" disabled={busy || !f.environment_kind || !f.environment.trim() || !f.repository.trim() || !f.folder.trim() || !f.comment.trim()} onClick={ask}>{busy ? "Asking…" : "Ask for approval"}</button>
        </>
      )}
    </div>
  );
}

const PAGE = 50;

/** The table behind the Approval Centre and the Deployment History. */
export function DeploymentTable({ status, empty }: { status: string; empty: string }) {
  const [offset, setOffset] = useState(0);
  const [d, setD] = useState<{ items: DeploymentRow[]; total: number } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    api.deployments({ limit: String(PAGE), offset: String(offset), status }).then((x) => { if (!gone) setD(x); }).catch((e) => setErr((e as Error).message));
    return () => { gone = true; };
  }, [status, offset]);
  const RUN = { passed: "run passed", failed: "run failed", incomplete: "run incomplete", not_run: "no run recorded" };
  return (
    <>
      {err && <div className="banner err">{err}</div>}
      {d && d.items.length === 0 && <p>{empty}</p>}
      {d && d.items.length > 0 && (
        <table>
          <thead><tr><th>Mapping</th><th>Target</th><th>Status</th><th>Approved by</th><th>File</th><th>Asked for</th></tr></thead>
          <tbody>
            {d.items.map((x) => (
              <tr key={x.id}>
                <td><Link href={`/deployments/${x.id}`}>{x.mapping}</Link>{x.kind === "rollback" && <div className="muted">rollback</div>}</td>
                <td>{x.environment} {x.environment_kind === "production" && <span className="tag">production</span>}<div className="muted">{x.repository} / {x.folder}</div></td>
                <td><DeploymentBadge status={x.status} />{x.status === "succeeded" && <div className="muted">{RUN[x.execution_status]}</div>}{x.rolled_back_by && <div><Link href={`/deployments/${x.rolled_back_by}`}>rolled back</Link></div>}</td>
                <td>{x.approved_by.join(", ") || "nobody"}<div className="muted">{x.approved_by.length} of {x.approvals_needed}{x.high_risk && ", high risk"}</div></td>
                <td title={x.sha256}><code>{x.sha256.slice(0, 12)}…</code></td>
                <td>{new Date(x.created_at).toLocaleString()}<div className="muted">{x.requested_by_email}</div></td>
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
    </>
  );
}
