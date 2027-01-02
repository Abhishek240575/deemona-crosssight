"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { api, AuditEntry } from "@/lib/api";
import { can } from "@/lib/auth";

const PAGE = 100;

export default function AuditPage() {
  const { me } = useSession();
  const [filters, setFilters] = useState({ action: "", actor: "", outcome: "" });
  const [allTenants, setAllTenants] = useState(false);
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ items: AuditEntry[]; total: number } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const params: Record<string, string> = { limit: String(PAGE), offset: String(offset) };
    Object.entries(filters).forEach(([k, v]) => v && (params[k] = v));
    if (allTenants) params.all_tenants = "true";
    api.listAudit(params).then(setData).catch((e) => setErr((e as Error).message));
  }, [filters, allTenants, offset]);

  const set = (k: keyof typeof filters, v: string) => { setOffset(0); setFilters({ ...filters, [k]: v }); };

  return (
    <>
      <h1>Audit log</h1>
      <p className="muted">
        Every sign-in, refused action and change in {allTenants ? "all tenants" : me?.tenant.name}. Entries cannot be edited or deleted.
      </p>
      <div className="panel inline-form">
        <select value={filters.action} onChange={(e) => set("action", e.target.value)}>
          <option value="">All actions</option>
          <option value="auth.">Sign-in and sessions</option>
          <option value="permission.">Refused actions</option>
          <option value="incident.">Incidents</option>
          <option value="mapping.">Mappings</option>
          <option value="connector.">Connectors</option>
          <option value="user.">Users</option>
          <option value="tenant.">Tenants</option>
        </select>
        <select value={filters.outcome} onChange={(e) => set("outcome", e.target.value)}>
          <option value="">Any outcome</option>
          <option value="success">Success</option>
          <option value="denied">Denied</option>
          <option value="failure">Failure</option>
        </select>
        <input placeholder="Actor e-mail contains" value={filters.actor} onChange={(e) => set("actor", e.target.value)} />
        {can(me, "tenants:manage") && (
          <label><input type="checkbox" checked={allTenants} onChange={(e) => { setOffset(0); setAllTenants(e.target.checked); }} /> All tenants</label>
        )}
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && (
        <div className="panel">
          <div className="muted" style={{ marginBottom: 8 }}>{data.total} entries</div>
          <table>
            <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Outcome</th><th>Target</th><th>Details</th><th>From</th></tr></thead>
            <tbody>
              {data.items.map((e) => (
                <tr key={e.id} className={`out-${e.outcome}`}>
                  <td className="muted" style={{ whiteSpace: "nowrap" }}>{new Date(e.created_at).toLocaleString()}</td>
                  <td>{e.actor_email ?? "system"}</td>
                  <td><code>{e.action}</code></td>
                  <td>{e.outcome}</td>
                  <td className="muted">{e.target_type ? `${e.target_type} ${e.target_id?.slice(0, 8) ?? ""}` : ""}</td>
                  <td style={{ maxWidth: 360 }}><pre>{Object.keys(e.details).length ? JSON.stringify(e.details) : ""}</pre></td>
                  <td className="muted">{e.ip}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</button>
            <button className="secondary" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Older</button>
          </div>
        </div>
      )}
    </>
  );
}
