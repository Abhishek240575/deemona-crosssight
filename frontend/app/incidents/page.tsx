"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, IncidentSummary, label } from "@/lib/api";

const CATEGORIES = [
  "database_constraint", "database_connectivity", "authentication", "permission", "source_data_quality",
  "schema_mismatch", "file_not_found", "resource_exhaustion", "timeout", "lookup_or_cache",
  "transformation_logic", "configuration_or_parameter", "agent_or_service_unavailable", "network", "unknown",
];

export default function IncidentsPage() {
  const [items, setItems] = useState<IncidentSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [platform, setPlatform] = useState("");
  const [category, setCategory] = useState("");
  const [fingerprint, setFingerprint] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    const params: Record<string, string> = { limit: "100" };
    if (q) params.q = q;
    if (status) params.status = status;
    if (platform) params.platform = platform;
    if (category) params.category = category;
    if (fingerprint) params.fingerprint = fingerprint;
    try {
      const res = await api.listIncidents(params);
      setItems(res.items);
      setTotal(res.total);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [q, status, platform, category, fingerprint]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    setFingerprint(params.get("fingerprint") ?? "");
    setQ(params.get("q") ?? "");
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Refresh while any incident is still being analysed.
  useEffect(() => {
    if (!items.some((i) => i.status === "analyzing")) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [items, load]);

  return (
    <>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>Incidents</h1>
          <div className="muted">{total} incident{total === 1 ? "" : "s"}</div>
        </div>
        <Link href="/new"><button>Investigate a log</button></Link>
      </div>
      <div className="panel row">
        <input placeholder="Search workflow, session, error code or message" value={q} onChange={(e) => setQ(e.target.value)} style={{ flex: 1, minWidth: 260 }} />
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">Any status</option>
          {["new", "analyzing", "analyzed", "analysis_failed", "resolved"].map((s) => <option key={s} value={s}>{label(s)}</option>)}
        </select>
        <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
          <option value="">Any platform</option>
          <option value="powercenter">PowerCenter</option>
          <option value="iics">IICS / IDMC</option>
        </select>
        <select value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="">Any category</option>
          {CATEGORIES.map((c) => <option key={c} value={c}>{label(c)}</option>)}
        </select>
      </div>
      {fingerprint && (
        <div className="banner info">
          Showing incidents with error fingerprint <code>{fingerprint}</code>.{" "}
          <a href="/incidents" onClick={() => setFingerprint("")}>Show all</a>
        </div>
      )}
      {error && <div className="banner err">Could not load incidents: {error}</div>}
      <div className="panel" style={{ padding: 0 }}>
        <table>
          <thead>
            <tr>
              <th>Incident</th><th>Platform</th><th>Error</th><th>Category</th><th>Severity</th><th>Status</th><th>Created</th>
            </tr>
          </thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id}>
                <td>
                  <Link href={`/incidents/${i.id}`}>{i.title}</Link>
                  <div className="muted" style={{ fontSize: 12 }}>{[i.folder, i.workflow].filter(Boolean).join(" / ")}</div>
                </td>
                <td>{i.platform === "iics" ? "IICS" : "PowerCenter"}</td>
                <td><code>{i.primary_error_code ?? "-"}</code></td>
                <td>{label(i.category ?? i.preliminary_category)}</td>
                <td>{i.severity ? <span className={`badge sev-${i.severity}`}>{i.severity}</span> : <span className="muted">-</span>}</td>
                <td><span className={`badge st-${i.status}`}>{label(i.status)}</span></td>
                <td className="muted">{new Date(i.created_at).toLocaleString()}</td>
              </tr>
            ))}
            {!loading && items.length === 0 && (
              <tr><td colSpan={7} className="muted">No incidents yet. <Link href="/new">Upload a log</Link> to start.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
