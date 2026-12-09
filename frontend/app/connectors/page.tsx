"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ActivityEntry, api, Connector, ImportResult } from "@/lib/api";

const STATE: Record<number, string> = { 1: "succeeded", 2: "completed with errors", 3: "failed", 4: "not started" };

function ConnectorCard({ c, onDeleted }: { c: Connector; onDeleted: () => void }) {
  const [jobs, setJobs] = useState<ActivityEntry[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [results, setResults] = useState<ImportResult[]>([]);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setErr(null);
    setMsg(null);
    try { await fn(); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };

  return (
    <div className="panel">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h2 style={{ marginBottom: 0 }}>{c.name}</h2>
          <div className="muted" style={{ fontSize: 12 }}>{c.config.login_url} · user {c.config.username} · password from <code>{c.secret_env}</code></div>
        </div>
        <div className="row">
          <button className="secondary" disabled={busy} onClick={() => run(async () => {
            const r = await api.testConnector(c.id);
            if (r.ok) setMsg(`Login succeeded (${r.server_url}).`); else setErr(r.error ?? "Login failed.");
          })}>Test login</button>
          <button disabled={busy} onClick={() => run(async () => { setJobs(await api.listActivity(c.id)); setSelected(new Set()); })}>Load failed jobs</button>
          <button className="secondary" disabled={busy} onClick={() => run(async () => { await api.deleteConnector(c.id); onDeleted(); })}>Delete</button>
        </div>
      </div>
      {msg && <div className="banner info" style={{ marginTop: 10 }}>{msg}</div>}
      {err && <div className="banner err" style={{ marginTop: 10 }}>{err}</div>}
      {jobs && (
        <div style={{ marginTop: 12 }}>
          {jobs.length === 0 ? <p className="muted">No failed jobs in the recent activity log.</p> : (
            <>
              <table>
                <thead><tr><th></th><th>Task</th><th>State</th><th>Run</th><th>Started (UTC)</th><th>Error</th></tr></thead>
                <tbody>
                  {jobs.map((j) => (
                    <tr key={j.id}>
                      <td>
                        {j.imported_incident_id ? <Link href={`/incidents/${j.imported_incident_id}`}>open</Link> : (
                          <input type="checkbox" checked={selected.has(j.id)} onChange={(e) => {
                            const s = new Set(selected);
                            if (e.target.checked) s.add(j.id); else s.delete(j.id);
                            setSelected(s);
                          }} />
                        )}
                      </td>
                      <td>{j.object_name}<div className="muted" style={{ fontSize: 12 }}>{j.task_type}</div></td>
                      <td>{j.state != null ? STATE[j.state] ?? j.state : "-"}</td>
                      <td>{j.run_id ?? "-"}</td>
                      <td className="muted">{j.start_time_utc ?? "-"}</td>
                      <td style={{ maxWidth: 380 }}><pre>{j.error_msg}</pre></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <button style={{ marginTop: 10 }} disabled={busy || selected.size === 0} onClick={() => run(async () => {
                const r = await api.importJobs(c.id, [...selected]);
                setResults(r);
                setJobs(await api.listActivity(c.id));
                setSelected(new Set());
              })}>Import and analyse {selected.size || ""} selected</button>
            </>
          )}
          {results.length > 0 && (
            <ul>
              {results.map((r) => (
                <li key={r.log_id}>
                  {r.log_id}: {r.status}
                  {r.incident_id && <> · <Link href={`/incidents/${r.incident_id}`}>open incident</Link></>}
                  {r.error && <span className="muted"> · {r.error}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

export default function ConnectorsPage() {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [form, setForm] = useState({ name: "", login_url: "https://dm-us.informaticacloud.com", username: "", secret_env: "IICS_PASSWORD" });
  const [err, setErr] = useState<string | null>(null);

  const load = () => api.listConnectors().then(setConnectors).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);

  return (
    <>
      <h1>IICS connectors</h1>
      <p className="muted">
        CrossSight reads failed jobs and their session logs through the IICS Platform REST API v2 (activity log and session log
        resources). Use the login host for your POD, for example <code>https://dm-us.informaticacloud.com</code>.
        The password is never stored: set it on the API server in the environment variable you name here.
        PowerCenter has no equivalent REST API, so PowerCenter logs are uploaded on the <Link href="/new">investigate</Link> page.
      </p>
      {err && <div className="banner err">{err}</div>}
      {connectors.map((c) => <ConnectorCard key={c.id} c={c} onDeleted={load} />)}
      <form className="panel" onSubmit={async (e) => {
        e.preventDefault();
        setErr(null);
        try { await api.createConnector(form); setForm({ ...form, name: "" }); load(); } catch (ex) { setErr((ex as Error).message); }
      }}>
        <h2>Add connector</h2>
        <div className="row">
          <input required placeholder="Name, e.g. IICS Prod" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <input required placeholder="Login URL" value={form.login_url} onChange={(e) => setForm({ ...form, login_url: e.target.value })} style={{ minWidth: 300 }} />
          <input required placeholder="Username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <input required placeholder="Password env var" value={form.secret_env} onChange={(e) => setForm({ ...form, secret_env: e.target.value.toUpperCase() })} />
          <button type="submit">Add</button>
        </div>
      </form>
    </>
  );
}
