"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { int } from "@/components/Period";
import { useSession } from "@/components/Session";
import { API_URL, api, IngestionJob, IngestionSummary, IngestionToken } from "@/lib/api";
import { can } from "@/lib/auth";

const PROBLEM = new Set(["failed", "budget_exhausted", "analysis_disabled"]);
const RETRYABLE = new Set(["failed", "budget_exhausted", "duplicate_skipped", "no_error_found", "analysis_disabled"]);

const when = (s: string | null) => (s ? new Date(s).toLocaleString() : "-");
const kb = (n: number) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

function Tokens() {
  const [tokens, setTokens] = useState<IngestionToken[] | null>(null);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<{ name: string; token: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => api.ingestionTokens().then(setTokens).catch((e) => setErr((e as Error).message)), []);
  useEffect(() => { load(); }, [load]);

  return (
    <div className="panel">
      <h2>Ingestion tokens</h2>
      <p className="muted">
        ETL servers use a token to send failure logs to CrossSight. Create one per server or environment. The token is shown once;
        CrossSight keeps only a fingerprint of it. Revoke a token when a server is retired or the token may have leaked.
      </p>
      {err && <div className="banner err">{err}</div>}
      {created && (
        <div className="banner info">
          <div><b>Token for {created.name}.</b> Copy it now: it will not be shown again. Store it on the ETL server in a file only the Informatica service user can read.</div>
          <div className="row" style={{ marginTop: 6, gap: 8 }}>
            <code style={{ wordBreak: "break-all" }}>{created.token}</code>
            <button className="secondary" onClick={async () => { await navigator.clipboard.writeText(created.token); setCopied(true); }}>
              {copied ? "Copied" : "Copy"}</button>
            <button className="secondary" onClick={() => { setCreated(null); setCopied(false); }}>Done</button>
          </div>
        </div>
      )}
      <form className="row" style={{ gap: 8, margin: "8px 0" }} onSubmit={async (e) => {
        e.preventDefault();
        setErr(null);
        try {
          const t = await api.createIngestionToken(name.trim());
          setCreated({ name: t.name, token: t.token });
          setCopied(false);
          setName("");
          load();
        } catch (ex) { setErr((ex as Error).message); }
      }}>
        <input placeholder="Name, e.g. PowerCenter PROD" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} style={{ width: 280 }} />
        <button disabled={!name.trim()}>Create token</button>
      </form>
      {tokens && tokens.length > 0 && (
        <table>
          <thead><tr><th>Name</th><th>Token starts with</th><th>Created</th><th>Last used</th><th>Status</th><th></th></tr></thead>
          <tbody>
            {tokens.map((t) => (
              <tr key={t.id} style={t.revoked_at ? { opacity: 0.6 } : undefined}>
                <td>{t.name}</td>
                <td><code>{t.token_prefix}…</code></td>
                <td>{when(t.created_at)}<div className="note">{t.created_by_email}</div></td>
                <td>{when(t.last_used_at)}</td>
                <td>{t.revoked_at ? <>revoked {when(t.revoked_at)}<div className="note">{t.revoked_by_email}</div></> : "active"}</td>
                <td>
                  {!t.revoked_at && (
                    <button className="secondary" onClick={async () => {
                      if (!window.confirm(`Revoke "${t.name}"? Servers using it can no longer send logs until they get a new token.`)) return;
                      setErr(null);
                      try { await api.revokeIngestionToken(t.id); load(); } catch (ex) { setErr((ex as Error).message); }
                    }}>Revoke</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {tokens && tokens.length === 0 && <p className="muted">No tokens yet.</p>}
      <p className="note" style={{ marginTop: 8 }}>
        Endpoint for sender scripts: <code>{API_URL}/api/ingest/v1/logs</code>. Setup guides: <code>docs/etl-senders.md</code> (PowerCenter)
        and <code>docs/ingestion-api.md</code> in the repository. IICS needs no token: switch on automatic import on the{" "}
        <Link href="/integrations">Integrations</Link> page.
      </p>
    </div>
  );
}

function Jobs({ summary, onChanged }: { summary: IngestionSummary | null; onChanged: () => void }) {
  const { me } = useSession();
  const [status, setStatus] = useState("");
  const [data, setData] = useState<{ items: IngestionJob[]; total: number } | null>(null);
  const [offset, setOffset] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => {
    const p: Record<string, string> = { limit: "50", offset: String(offset) };
    if (status) p.status = status;
    api.ingestionJobs(p).then(setData).catch((e) => setErr((e as Error).message));
  }, [status, offset]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    // Refresh while something is waiting or running.
    if (!data?.items.some((j) => j.status === "queued" || j.status === "analyzing")) return;
    const t = setTimeout(() => { load(); onChanged(); }, 10000);
    return () => clearTimeout(t);
  }, [data, load, onChanged]);

  const labels = summary?.status_labels ?? {};
  return (
    <div className="panel">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2>Received logs</h2>
        <label className="note">Status{" "}
          <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All</option>
            {Object.entries(labels).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && data.items.length === 0 && <p className="muted">Nothing received yet.</p>}
      {data && data.items.length > 0 && (
        <table>
          <thead><tr><th>Received</th><th>From</th><th>Pipeline</th><th>Status</th><th>Notification</th><th></th></tr></thead>
          <tbody>
            {data.items.map((j) => {
              const m = j.source_metadata || {};
              const pipeline = [m.workflow, m.session || m.task].filter(Boolean).join(" / ") || j.incident_title || j.filename || "-";
              return (
                <tr key={j.id}>
                  <td>{when(j.created_at)}<div className="note">{kb(j.size_bytes)}</div></td>
                  <td>{j.token_name ? <>token {j.token_name}</> : m.platform === "iics" ? "IICS automatic import" : "-"}
                    <div className="note">{[m.platform, m.environment].filter(Boolean).join(" · ")}</div></td>
                  <td>{pipeline}{m.run_id && <div className="note">run {m.run_id}</div>}</td>
                  <td style={{ maxWidth: 380 }}>
                    <span className={PROBLEM.has(j.status) ? "badge" : undefined}>{j.status_label}</span>
                    {j.attempts > 1 && <span className="note"> · {j.attempts} attempts</span>}
                    {j.status_detail && <div className="note">{j.status_detail}</div>}
                    {j.duplicate_of_incident_id && <div className="note"><Link href={`/incidents/${j.duplicate_of_incident_id}`}>earlier incident</Link></div>}
                  </td>
                  <td className="note">{j.notified_at ? `sent ${when(j.notified_at)}` : j.notify_error ? <span title={j.notify_error}>failed: {j.notify_error.slice(0, 80)}</span> : "-"}</td>
                  <td>
                    <div className="row" style={{ gap: 6 }}>
                      {j.incident_id && <Link href={`/incidents/${j.incident_id}`}>open</Link>}
                      {RETRYABLE.has(j.status) && j.incident_id && summary?.analysis_enabled && can(me, "incidents:analyze") && (
                        <button className="secondary" title="Analyse with Claude now (uses the automatic-analysis budget)" onClick={async () => {
                          setErr(null);
                          try { await api.retryIngestion(j.id); load(); onChanged(); } catch (ex) { setErr((ex as Error).message); }
                        }}>{j.status === "duplicate_skipped" || j.status === "no_error_found" ? "Analyse anyway" : "Retry"}</button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {data && data.total > 50 && (
        <div className="row" style={{ marginTop: 8, gap: 8 }}>
          <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>Newer</button>
          <span className="note">{offset + 1}-{Math.min(offset + 50, data.total)} of {data.total}</span>
          <button className="secondary" disabled={offset + 50 >= data.total} onClick={() => setOffset(offset + 50)}>Older</button>
        </div>
      )}
    </div>
  );
}

export default function IngestionPage() {
  const { me } = useSession();
  const [summary, setSummary] = useState<IngestionSummary | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const loadSummary = useCallback(() => api.ingestionSummary().then(setSummary).catch((e) => setErr((e as Error).message)), []);
  useEffect(() => { loadSummary(); }, [loadSummary]);
  if (!can(me, "incidents:read")) return <div className="banner err">Your role does not include incidents.</div>;

  const by = summary?.by_status ?? {};
  const total = Object.values(by).reduce((a, b) => a + b, 0);
  const problems = (by.failed ?? 0) + (by.budget_exhausted ?? 0) + (by.analysis_disabled ?? 0);
  const b = summary?.budget;
  return (
    <>
      <h1>Automatic Ingestion</h1>
      <p className="muted">
        Failure logs sent by ETL servers, and failed IICS runs found by automatic import, become incidents and are investigated
        without anyone uploading a file.
      </p>
      {err && <div className="banner err">{err}</div>}
      {summary && (
        <div className="tiles">
          <div className="tile"><div className="k">Received</div><div className="v">{int(total)}</div></div>
          <div className="tile"><div className="k">Analysed</div><div className="v">{int(by.analyzed ?? 0)}</div></div>
          <div className="tile"><div className="k">Waiting or running</div><div className="v">{int((by.queued ?? 0) + (by.analyzing ?? 0))}</div></div>
          <div className="tile"><div className="k">Repeats not re-analysed</div><div className="v">{int(by.duplicate_skipped ?? 0)}</div></div>
          <div className="tile"><div className="k">Need attention</div><div className="v">{int(problems)}</div></div>
          {b && (
            <div className="tile">
              <div className="k">Automatic-analysis tokens this month</div>
              <div className="v">{int(b.tokens_used)}</div>
              <div className="s">of {int(b.monthly_token_limit)} · {b.exhausted ? "used up: new failures wait for a person" : `${int(b.remaining)} tokens left`}</div>
            </div>
          )}
        </div>
      )}
      {summary && !summary.analysis_enabled && <div className="banner err">Claude analysis is turned off on this server, so nothing is analysed automatically.</div>}
      {summary && (
        <p className="note">
          Limits: logs up to {kb(summary.max_bytes)}, {summary.rate_per_minute} per minute per token. The same error within {summary.dedupe_hours} hours
          is linked to the earlier incident instead of being analysed again. Notifications are set under{" "}
          <Link href="/remediation">Remediation › Delivery settings</Link>.
        </p>
      )}
      {can(me, "ingestion:manage") && <Tokens />}
      <Jobs summary={summary} onChanged={loadSummary} />
    </>
  );
}
