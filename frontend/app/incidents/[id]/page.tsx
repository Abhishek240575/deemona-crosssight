"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Fragment, useCallback, useEffect, useState } from "react";
import { api, EvidenceEvent, IncidentDetail, label, RootCauseAnalysis } from "@/lib/api";

function EvidenceChips({ ids, onPick, contra }: { ids: string[]; onPick: (id: string) => void; contra?: boolean }) {
  if (!ids.length) return <span className="muted">none cited</span>;
  return (
    <>
      {ids.map((id) => (
        <button key={id} type="button" className={`chip${contra ? " contra" : ""}`} onClick={() => onPick(id)}>{id}</button>
      ))}
    </>
  );
}

function LogViewer({ incidentId, start, end, total }: { incidentId: string; start: number; end: number; total: number }) {
  const [lines, setLines] = useState<string[] | null>(null);
  const from = Math.max(1, start - 10);
  const to = Math.min(total, end + 10);
  useEffect(() => {
    api.getLog(incidentId, from, to).then((r) => setLines(r.lines)).catch(() => setLines([]));
  }, [incidentId, from, to]);
  if (!lines) return <div className="muted">Loading log...</div>;
  return (
    <pre className="loglines">
      {lines.map((l, i) => {
        const n = from + i;
        return (
          <span key={n} className={n >= start && n <= end ? "hl" : undefined}>
            <span className="ln">{n}</span>{l}{"\n"}
          </span>
        );
      })}
    </pre>
  );
}

function EventCard({ e, incident, highlighted }: { e: EvidenceEvent; incident: IncidentDetail; highlighted: boolean }) {
  const [open, setOpen] = useState(false);
  const isPrimary = e.evidence_id === incident.primary_evidence_id;
  return (
    <div id={`ev-${e.evidence_id}`} className={`event ${e.severity}${highlighted ? " highlight" : ""}${isPrimary ? " primary" : ""}`}>
      <div className="row" style={{ gap: 8 }}>
        <code><b>{e.evidence_id}</b></code>
        <span className="badge">{e.severity}</span>
        {e.code && <code>{e.code}</code>}
        {e.external_codes.map((c) => <span key={c} className="badge">{c}</span>)}
        <span className="muted" style={{ fontSize: 12 }}>
          {e.line_start === e.line_end ? `line ${e.line_start}` : `lines ${e.line_start}-${e.line_end}`}
          {e.thread ? ` · ${e.thread}` : ""}{e.timestamp ? ` · ${e.timestamp}` : ""}
        </span>
        {isPrimary && <span className="badge sev-high">primary error (parser)</span>}
        <button type="button" className="secondary" style={{ padding: "0 8px", marginLeft: "auto" }} onClick={() => setOpen(!open)}>
          {open ? "Hide log" : "View in log"}
        </button>
      </div>
      <pre style={{ marginTop: 4 }}>{e.message}</pre>
      {open && <div style={{ marginTop: 6 }}><LogViewer incidentId={incident.id} start={e.line_start} end={e.line_end} total={incident.total_lines} /></div>}
    </div>
  );
}

function AnalysisView({ a, onPick }: { a: RootCauseAnalysis; onPick: (id: string) => void }) {
  return (
    <>
      <div className="panel">
        {a.human_review.required && (
          <div className="banner warn">
            <b>Human review required.</b>
            <ul style={{ margin: "4px 0 0" }}>{a.human_review.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          </div>
        )}
        <div className="row" style={{ marginBottom: 8 }}>
          <span className={`badge sev-${a.severity}`}>{a.severity}</span>
          <span className="badge">{label(a.category)}</span>
        </div>
        <p style={{ marginTop: 0 }}>{a.summary}</p>
        <p className="muted" style={{ fontSize: 12 }}>Severity: {a.severity_rationale}</p>
        <h3>Primary error</h3>
        <div><code>{a.primary_error.code}</code> {a.primary_error.message} <EvidenceChips ids={a.primary_error.evidence_ids} onPick={onPick} /></div>
      </div>

      <div className="panel">
        <h2>Hypotheses</h2>
        {a.hypotheses.map((h, i) => (
          <div className="hyp" key={i}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <b>{i + 1}. {h.title}</b>
              <span className="row" style={{ gap: 8 }}>
                <span className="badge">{h.likelihood}</span>
                <span className="bar" title={`${Math.round(h.confidence * 100)}%`}><span style={{ width: `${h.confidence * 100}%` }} /></span>
                <span className="muted">{Math.round(h.confidence * 100)}%</span>
              </span>
            </div>
            <p style={{ margin: "6px 0" }}>{h.explanation}</p>
            <div style={{ fontSize: 12 }}>
              Supporting: <EvidenceChips ids={h.supporting_evidence_ids} onPick={onPick} />
              {h.contradicting_evidence_ids.length > 0 && <> · Contradicting: <EvidenceChips ids={h.contradicting_evidence_ids} onPick={onPick} contra /></>}
            </div>
            {a.verification_checks.filter((c) => c.hypothesis_index === i).length > 0 && (
              <div style={{ marginTop: 8 }}>
                <h3>How to verify</h3>
                <ul style={{ margin: 0 }}>
                  {a.verification_checks.filter((c) => c.hypothesis_index === i).map((c, j) => (
                    <li key={j}>
                      <b>{c.check}</b>
                      <pre style={{ background: "#f3f4f6", padding: 6, borderRadius: 4, margin: "4px 0" }}>{c.how}</pre>
                      <span className="muted">If confirmed: {c.expected_if_confirmed}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="panel">
        <h2>Remediation</h2>
        <ol>
          {a.remediation.map((r, i) => (
            <li key={i} style={{ marginBottom: 4 }}>
              {r.step}{" "}
              <span className={`badge sev-${r.risk === "high" ? "high" : r.risk === "medium" ? "medium" : "low"}`}>{r.risk} risk</span>{" "}
              {r.requires_approval && <span className="badge">needs approval</span>}
            </li>
          ))}
        </ol>
        <h3>Prevention</h3>
        <ul>{a.prevention.map((p, i) => <li key={i}>{p}</li>)}</ul>
        {a.missing_information.length > 0 && (
          <>
            <h3>Missing information</h3>
            <ul>{a.missing_information.map((m, i) => <li key={i}>{m}</li>)}</ul>
          </>
        )}
        {a.similar_incident_notes && (
          <>
            <h3>Related past incidents</h3>
            <p>{a.similar_incident_notes}</p>
          </>
        )}
      </div>
    </>
  );
}

export default function IncidentPage() {
  const { id } = useParams<{ id: string }>();
  const [incident, setIncident] = useState<IncidentDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<string | null>(null);
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const inc = await api.getIncident(id);
      setIncident(inc);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [id]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (incident?.status !== "analyzing") return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [incident?.status, load]);

  const pick = (eid: string) => {
    setHighlight(eid);
    document.getElementById(`ev-${eid}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  if (error) return <div className="banner err">Could not load incident: {error}</div>;
  if (!incident) return <div className="muted">Loading...</div>;

  const analysis = incident.latest_analysis;
  const facts = Object.entries(incident.facts).filter(([, v]) => v);

  return (
    <>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>{incident.title}</h1>
          <div className="row muted" style={{ gap: 8 }}>
            <span className={`badge st-${incident.status}`}>{label(incident.status)}</span>
            <span>{incident.platform === "iics" ? "IICS / IDMC" : "PowerCenter"}</span>
            <span>· {incident.log_filename ?? incident.source} · {incident.total_lines} lines · {incident.log_format}</span>
            {incident.recurrence_count > 0 && (
              <Link href={`/?fingerprint=${incident.fingerprint}`}><span className="badge sev-medium">seen {incident.recurrence_count} time{incident.recurrence_count === 1 ? "" : "s"} before</span></Link>
            )}
          </div>
        </div>
        <button
          className="secondary"
          disabled={busy || incident.status === "analyzing"}
          onClick={async () => { setBusy(true); try { setIncident(await api.reanalyze(incident.id)); } catch (e) { setError((e as Error).message); } setBusy(false); }}
        >
          {incident.status === "analyzing" ? "Analysing..." : analysis ? "Re-run analysis" : "Run analysis"}
        </button>
      </div>

      <div className="grid2">
        <div>
          {incident.status === "analyzing" && <div className="banner info">Claude is analysing this incident. This page refreshes automatically.</div>}
          {incident.status === "analysis_failed" && <div className="banner err">Analysis failed: {incident.analysis_error}</div>}
          {analysis?.validation_warnings?.length ? (
            <div className="banner warn">
              <b>Citation checks:</b>
              <ul style={{ margin: "4px 0 0" }}>{analysis.validation_warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
            </div>
          ) : null}
          {analysis?.result ? (
            <AnalysisView a={analysis.result} onPick={pick} />
          ) : (
            incident.status !== "analyzing" && (
              <div className="panel">
                <h2>Parser findings</h2>
                <p>Primary error: <code>{incident.primary_error_code ?? "none"}</code> · preliminary category {label(incident.preliminary_category)}</p>
                <pre>{incident.primary_error_message}</pre>
              </div>
            )
          )}

          <div className="panel">
            <h2>Evidence</h2>
            <p className="muted" style={{ marginTop: 0 }}>Warnings, errors and surrounding context extracted from the log. Click an id anywhere on this page to jump here.</p>
            {incident.events.map((e) => (
              <EventCard key={e.evidence_id} e={e} incident={incident} highlighted={highlight === e.evidence_id} />
            ))}
          </div>
        </div>

        <div>
          <div className="panel">
            <h2>Run facts</h2>
            <dl className="facts">
              {facts.map(([k, v]) => (<Fragment key={k}><dt>{label(k)}</dt><dd>{v}</dd></Fragment>))}
              {incident.fingerprint && (<><dt>fingerprint</dt><dd>{incident.fingerprint}</dd></>)}
            </dl>
          </div>

          <div className="panel">
            <h2>Similar incidents</h2>
            {incident.similar.length === 0 && <p className="muted">None found.</p>}
            {incident.similar.map((s) => (
              <div key={s.id} style={{ marginBottom: 10 }}>
                <Link href={`/incidents/${s.id}`}>{s.title}</Link>
                <div className="row muted" style={{ fontSize: 12, gap: 6 }}>
                  <span className="badge">{s.exact_match ? "same fingerprint" : `${Math.round(s.similarity * 100)}% similar`}</span>
                  <span>{label(s.status)}</span>
                  <span>{s.created_at.slice(0, 10)}</span>
                </div>
                {s.resolution_notes && <div style={{ fontSize: 12, marginTop: 2 }}><b>Resolution:</b> {s.resolution_notes}</div>}
              </div>
            ))}
          </div>

          <div className="panel">
            <h2>Resolution</h2>
            {incident.resolution_notes && (
              <p><b>Resolved {incident.resolved_at ? new Date(incident.resolved_at).toLocaleString() : ""}:</b> {incident.resolution_notes}</p>
            )}
            <textarea rows={4} placeholder="What was the actual cause and fix? Saved notes help future similar incidents." value={notes} onChange={(e) => setNotes(e.target.value)} style={{ fontFamily: "inherit", fontSize: 14 }} />
            <button
              style={{ marginTop: 8 }}
              disabled={!notes.trim() || busy}
              onClick={async () => { setBusy(true); try { setIncident(await api.resolve(incident.id, notes)); setNotes(""); } catch (e) { setError((e as Error).message); } setBusy(false); }}
            >
              {incident.resolution_notes ? "Update resolution" : "Mark resolved"}
            </button>
          </div>

          {analysis && (
            <div className="muted" style={{ fontSize: 12 }}>
              Analysis by {analysis.model} on {new Date(analysis.created_at).toLocaleString()}
              {analysis.input_tokens != null && ` · ${analysis.input_tokens} in / ${analysis.output_tokens} out tokens`}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
