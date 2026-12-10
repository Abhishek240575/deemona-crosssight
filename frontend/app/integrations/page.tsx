"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { ActivityEntry, api, Connector, ImportResult } from "@/lib/api";
import { can } from "@/lib/auth";

const STATE: Record<number, string> = { 1: "succeeded", 2: "completed with errors", 3: "failed", 4: "not started" };

function AutoImport({ c, onChanged }: { c: Connector; onChanged: () => void }) {
  const { me } = useSession();
  const [interval, setIntervalMinutes] = useState(c.poll_interval_minutes);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const manage = can(me, "connectors:manage");
  const go = async (fn: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await fn(); onChanged(); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  const when = (s: string | null) => (s ? new Date(s).toLocaleString() : "-");
  return (
    <div style={{ marginTop: 12, paddingTop: 10, borderTop: "1px solid var(--border, #e5e7eb)" }}>
      <div className="row" style={{ gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <b>Automatic import</b>
        {c.auto_import ? <span className="badge">on, every {c.poll_interval_minutes} min</span> : <span className="muted">off</span>}
        {manage && (
          <>
            <label className="muted" style={{ fontSize: 12 }}>every{" "}
              <input type="number" min={5} max={1440} value={interval} style={{ width: 70 }}
                     onChange={(e) => setIntervalMinutes(Number(e.target.value))} /> min</label>
            <button className="secondary" disabled={busy} onClick={() => go(() => api.setAutoImport(c.id, !c.auto_import, interval))}>
              {c.auto_import ? "Switch off" : "Switch on"}</button>
            {c.auto_import && interval !== c.poll_interval_minutes && (
              <button className="secondary" disabled={busy} onClick={() => go(() => api.setAutoImport(c.id, true, interval))}>Save interval</button>
            )}
          </>
        )}
        {c.auto_import && can(me, "connectors:use") && (
          <button className="secondary" disabled={busy} onClick={() => go(() => api.pollNow(c.id))}>Check now</button>
        )}
      </div>
      <p className="note" style={{ marginTop: 6 }}>
        When on, CrossSight checks this org&apos;s activity log for failed runs and investigates each new one automatically
        (runs that ended after it was switched on; within the monthly automatic-analysis budget).
        {c.auto_import && <> Last check: {when(c.last_polled_at)}{c.last_polled_at && <>, {c.last_poll_imported} new</>}. Next: {when(c.next_poll_at)}.</>}
      </p>
      {c.last_poll_error && <div className="banner err">Last check failed: {c.last_poll_error}</div>}
      {err && <div className="banner err">{err}</div>}
    </div>
  );
}

function ConnectorCard({ c, onDeleted }: { c: Connector; onDeleted: () => void }) {
  const { me } = useSession();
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
          <div className="muted" style={{ fontSize: 12 }}>{c.config.login_url} · user {c.config.username} · {c.credential_source === "encrypted" ? "password stored encrypted" : <>password from <code>{c.secret_env}</code></>}</div>
        </div>
        <div className="row">
          {can(me, "connectors:manage") && (
            <button className="secondary" disabled={busy} onClick={() => {
              const p = window.prompt(`IICS password for ${c.config.username} (stored encrypted, never shown again):`);
              if (p) run(async () => { await api.setConnectorPassword(c.id, p); setMsg("Password stored encrypted."); onDeleted(); });
            }}>{c.credential_source === "encrypted" ? "Replace password" : "Store password"}</button>
          )}
          <button className="secondary" disabled={busy} onClick={() => run(async () => {
            const r = await api.testConnector(c.id);
            if (r.ok) setMsg(`Login succeeded (${r.server_url}).`); else setErr(r.error ?? "Login failed.");
          })}>Test login</button>
          <button disabled={busy} onClick={() => run(async () => { setJobs(await api.listActivity(c.id)); setSelected(new Set()); })}>Load failed jobs</button>
          {can(me, "connectors:manage") && (
            <button className="secondary" disabled={busy} onClick={() => run(async () => { await api.deleteConnector(c.id); onDeleted(); })}>Delete</button>
          )}
        </div>
      </div>
      <AutoImport c={c} onChanged={onDeleted} />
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
  const { me } = useSession();
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [mode, setMode] = useState<"encrypted" | "environment">("encrypted");
  const [form, setForm] = useState({ name: "", login_url: "https://dm-us.informaticacloud.com", username: "", secret_env: "IICS_PASSWORD", password: "" });
  const [err, setErr] = useState<string | null>(null);

  const load = () => api.listConnectors().then(setConnectors).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);

  return (
    <>
      <h1>Integrations</h1>
      <h2 style={{ marginTop: 4 }}>IICS connectors</h2>
      <p className="muted">
        CrossSight reads failed jobs and their session logs through the IICS Platform REST API v2 (activity log and session log
        resources). Use the login host for your POD, for example <code>https://dm-us.informaticacloud.com</code>.
        The password is either stored encrypted in the database (never shown again, never sent to the browser) or read from
        an environment variable on the API server that you name here.
        PowerCenter has no equivalent REST API, so PowerCenter logs are uploaded on the <Link href="/new">investigate</Link> page.
      </p>
      {err && <div className="banner err">{err}</div>}
      {connectors.map((c) => <ConnectorCard key={c.id} c={c} onDeleted={load} />)}
      {can(me, "connectors:manage") && <form className="panel" onSubmit={async (e) => {
        e.preventDefault();
        setErr(null);
        const { password, secret_env, ...rest } = form;
        try {
          await api.createConnector(mode === "encrypted" ? { ...rest, password } : { ...rest, secret_env });
          setForm({ ...form, name: "", password: "" });
          load();
        } catch (ex) { setErr((ex as Error).message); }
      }}>
        <h2>Add connector</h2>
        <div className="row">
          <input required placeholder="Name, e.g. IICS Prod" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <input required placeholder="Login URL" value={form.login_url} onChange={(e) => setForm({ ...form, login_url: e.target.value })} style={{ minWidth: 300 }} />
          <input required placeholder="Username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <select value={mode} onChange={(e) => setMode(e.target.value as "encrypted" | "environment")}>
            <option value="encrypted">Store password encrypted</option>
            <option value="environment">Read password from env var</option>
          </select>
          {mode === "encrypted" ? (
            <input required type="password" autoComplete="new-password" placeholder="Password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          ) : (
            <input required placeholder="Password env var" value={form.secret_env} onChange={(e) => setForm({ ...form, secret_env: e.target.value.toUpperCase() })} />
          )}
          <button type="submit">Add</button>
        </div>
      </form>}
    </>
  );
}
