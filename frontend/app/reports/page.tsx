"use client";

import { Fragment, useEffect, useState } from "react";
import { api, browserTimeZone, IncidentSummary, ReportDoc, ReportType } from "@/lib/api";

const isoDay = (d: Date) => d.toLocaleDateString("en-CA"); // YYYY-MM-DD in the browser's zone

function defaults(kind: ReportType["period"]): Record<string, string> {
  const today = new Date();
  const ago = new Date(today.getTime() - 29 * 86400_000);
  switch (kind) {
    case "day":
      return { day: isoDay(today) };
    case "week":
      return { end: isoDay(today) };
    case "month":
      return { month: isoDay(today).slice(0, 7) };
    case "range":
      return { start: isoDay(ago), end: isoDay(today) };
    default:
      return {};
  }
}

function Preview({ doc }: { doc: ReportDoc }) {
  return (
    <div className="panel" style={{ background: "#fcfcfd" }}>
      <h2 style={{ marginBottom: 0 }}>{doc.title}</h2>
      <div className="muted">{doc.subtitle} · {doc.period}</div>
      {doc.data_notes.map((n) => <p key={n} className="note">{n}</p>)}
      {doc.sections.map((s) => (
        <div key={s.heading} style={{ marginTop: 14 }}>
          <h3>{s.heading}</h3>
          {s.notice && <div className="banner warn">{s.notice}</div>}
          {s.figures.length > 0 && (
            <dl className="facts inline">
              {s.figures.map(([k, v]) => (
                <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>
              ))}
            </dl>
          )}
          {s.paragraphs.filter(Boolean).map((p, i) => <p key={i} style={{ whiteSpace: "pre-wrap" }}>{p}</p>)}
          {s.tables.map((t, i) => (
            <div key={i} style={{ overflowX: "auto" }}>
              {t.title && <h3 className="muted">{t.title}</h3>}
              {t.rows.length === 0 ? <p className="muted">{t.empty}</p> : (
                <table>
                  <thead><tr>{t.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                  <tbody>
                    {t.rows.slice(0, 200).map((r, j) => <tr key={j}>{r.map((v, k) => <td key={k}>{v}</td>)}</tr>)}
                  </tbody>
                </table>
              )}
              {t.rows.length > 200 && <p className="note">Showing 200 of {t.rows.length} rows; the PDF and CSV have all of them.</p>}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function ReportCard({ rt, incidents, tz }: { rt: ReportType; incidents: IncidentSummary[]; tz: string }) {
  const [params, setParams] = useState<Record<string, string>>(() => defaults(rt.period));
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [doc, setDoc] = useState<ReportDoc | null>(null);
  const all = { ...params, tz };
  const ready = rt.period !== "incident" || !!params.incident_id;

  const run = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    setErr(null);
    try { await fn(); } catch (e) { setErr((e as Error).message); }
    setBusy(null);
  };
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setParams({ ...params, [k]: e.target.value });

  return (
    <div className="panel">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-start" }}>
        <div style={{ maxWidth: 560 }}>
          <h2 style={{ marginBottom: 2 }}>{rt.title}</h2>
          <div className="muted">{rt.description}</div>
          {rt.limitations && <div className="note" style={{ marginTop: 4 }}>⚠ {rt.limitations}</div>}
        </div>
        <div className="inline-form">
          {rt.period === "incident" && (
            <select value={params.incident_id ?? ""} onChange={set("incident_id")} style={{ maxWidth: 320 }}>
              <option value="">Choose an incident…</option>
              {incidents.map((i) => <option key={i.id} value={i.id}>{i.title}</option>)}
            </select>
          )}
          {rt.period === "day" && <input type="date" value={params.day} onChange={set("day")} aria-label="Day" />}
          {rt.period === "week" && <label className="muted">Week ending <input type="date" value={params.end} onChange={set("end")} /></label>}
          {rt.period === "month" && <input type="month" value={params.month} onChange={set("month")} aria-label="Month" />}
          {rt.period === "range" && (
            <>
              <input type="date" value={params.start} onChange={set("start")} aria-label="From" />
              <span className="muted">to</span>
              <input type="date" value={params.end} onChange={set("end")} aria-label="To" />
            </>
          )}
          <button className="secondary" disabled={!ready || !!busy} onClick={() => run("preview", async () => setDoc(doc ? null : await api.reportPreview(rt.key, all)))}>
            {doc ? "Hide preview" : busy === "preview" ? "Loading…" : "Preview"}
          </button>
          <button disabled={!ready || !!busy} onClick={() => run("pdf", () => api.downloadReport(rt.key, all, "pdf"))}>{busy === "pdf" ? "Preparing…" : "PDF"}</button>
          <button disabled={!ready || !!busy} onClick={() => run("csv", () => api.downloadReport(rt.key, all, "csv"))}>{busy === "csv" ? "Preparing…" : "CSV"}</button>
        </div>
      </div>
      {err && <div className="banner err" style={{ marginTop: 10 }}>{err}</div>}
      {doc && <div style={{ marginTop: 12 }}><Preview doc={doc} /></div>}
    </div>
  );
}

export default function ReportsPage() {
  const [types, setTypes] = useState<ReportType[]>([]);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const tz = browserTimeZone();

  useEffect(() => {
    api.reportTypes().then(setTypes).catch((e) => setErr((e as Error).message));
    api.listIncidents({ limit: "200" }).then((r) => setIncidents(r.items)).catch(() => setIncidents([]));
  }, []);

  return (
    <>
      <h1>Reports</h1>
      <p className="muted">
        Every report is generated from your incidents at the moment you download it, as PDF or CSV. Days are counted in your time
        zone ({tz}). Downloads are recorded in the audit log.
      </p>
      {err && <div className="banner err">{err}</div>}
      {types.map((t) => <ReportCard key={t.key} rt={t} incidents={incidents} tz={tz} />)}
    </>
  );
}
