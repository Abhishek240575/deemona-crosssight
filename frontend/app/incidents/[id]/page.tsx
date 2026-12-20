"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Fragment, useCallback, useEffect, useState } from "react";
import { CopilotPanel } from "@/components/Copilot";
import { AttemptHistory, FeedbackPanel } from "@/components/Feedback";
import { DesignChanges, MappingDesignPanel, MigrationChanges } from "@/components/MappingDesign";
import { RemediationPanel } from "@/components/Remediation";
import { SlaPanel } from "@/components/SlaPanel";
import { api, browserTimeZone, EvidenceEvent, IncidentDetail, label, RootCauseAnalysis } from "@/lib/api";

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

const STATUS_TEXT: Record<string, string> = {
  confirmed: "Confirmed by the log",
  probable: "Probable",
  possible: "Possible",
  insufficient_evidence: "Insufficient evidence",
};

const FACT_ORDER = [
  "task", "workflow", "session", "mapping", "folder", "repository", "runtime_environment", "secure_agent",
  "integration_service", "run_id", "run_status", "rows_read", "rows_written", "rows_rejected",
];

const KEY_INFO = /(start|initiali|connect|rows|complet|status|abort|terminat|rolling back|commit)/i;

function firstLine(s: string) {
  return s.split("\n", 1)[0];
}

function LogProves({ incident, a, onPick }: { incident: IncidentDetail; a: RootCauseAnalysis | null; onPick: (id: string) => void }) {
  const byId = new Map(incident.events.map((e) => [e.evidence_id, e]));
  const primaryIds = a?.primary_error.evidence_ids.length ? a.primary_error.evidence_ids : incident.primary_evidence_id ? [incident.primary_evidence_id] : [];
  const primary = primaryIds.map((id) => byId.get(id)).filter((e): e is EvidenceEvent => !!e);
  const consequenceIds = new Set((a?.consequences ?? []).flatMap((c) => c.evidence_ids));
  const timeline = incident.events.filter(
    (e) => e.severity !== "INFO" && e.severity !== "DEBUG" || primaryIds.includes(e.evidence_id) || KEY_INFO.test(firstLine(e.message)),
  );
  const facts = FACT_ORDER.filter((k) => incident.facts[k]).map((k) => [k, incident.facts[k]] as const);
  const role = (e: EvidenceEvent) =>
    primaryIds.includes(e.evidence_id) ? <span className="badge sev-high">root error</span>
    : consequenceIds.has(e.evidence_id) ? <span className="badge">consequence</span>
    : e.severity === "ERROR" || e.severity === "FATAL" ? <span className="badge st-analysis_failed">error</span>
    : e.severity === "WARNING" ? <span className="badge sev-medium">warning</span>
    : <span className="muted">context</span>;

  return (
    <div className="panel">
      <h2>What the log proves</h2>
      <p className="muted" style={{ marginTop: 0 }}>Quoted straight from the log by CrossSight's parser. Only the "consequence" labels come from the analysis.</p>

      <h3>Primary error{a && a.primary_error.evidence_ids[0] !== incident.primary_evidence_id && incident.primary_evidence_id ? <span className="muted" style={{ fontWeight: 400 }}> (chosen by the analysis; the parser picked {incident.primary_evidence_id})</span> : null}</h3>
      {primary.length === 0 && <p className="muted">The log has no warning or error records.</p>}
      {primary.map((e) => (
        <div key={e.evidence_id} className="quote">
          <div className="row" style={{ gap: 8, marginBottom: 4 }}>
            <button type="button" className="chip" onClick={() => onPick(e.evidence_id)}>{e.evidence_id}</button>
            <span className="muted" style={{ fontSize: 12 }}>{e.line_start === e.line_end ? `line ${e.line_start}` : `lines ${e.line_start}-${e.line_end}`}{e.timestamp ? ` · ${e.timestamp}` : ""}{e.thread ? ` · ${e.thread}` : ""}</span>
            {e.code && <code>{e.code}</code>}
            {e.external_codes.map((c) => <span key={c} className="badge">{c}</span>)}
          </div>
          <pre>{e.message}</pre>
        </div>
      ))}

      {facts.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>Run</h3>
          <dl className="facts inline">
            {facts.map(([k, v]) => (<Fragment key={k}><dt>{label(k)}</dt><dd>{v}</dd></Fragment>))}
          </dl>
        </>
      )}

      <h3 style={{ marginTop: 14 }}>Failure sequence</h3>
      <table className="timeline">
        <thead><tr><th>Time</th><th>Log</th><th>Code</th><th>Message</th><th>Role</th></tr></thead>
        <tbody>
          {timeline.map((e) => (
            <tr key={e.evidence_id} className={primaryIds.includes(e.evidence_id) ? "root" : undefined}>
              <td className="muted" style={{ whiteSpace: "nowrap" }}>{e.timestamp ?? "-"}</td>
              <td style={{ whiteSpace: "nowrap" }}><button type="button" className="chip" onClick={() => onPick(e.evidence_id)}>{e.evidence_id}</button><span className="muted" style={{ fontSize: 12 }}>L{e.line_start}</span></td>
              <td><code>{e.code ?? e.external_codes[0] ?? ""}</code>{e.thread ? <div className="muted" style={{ fontSize: 11 }}>{e.thread}</div> : null}</td>
              <td><code style={{ whiteSpace: "pre-wrap" }}>{firstLine(e.message)}</code></td>
              <td>{role(e)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {a && a.consequences.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>Errors that follow from the primary error</h3>
          <ul style={{ margin: 0 }}>
            {a.consequences.map((c, i) => (
              <li key={i}><EvidenceChips ids={c.evidence_ids} onPick={onPick} /> {c.explanation}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function Checks({ checks }: { checks: RootCauseAnalysis["verification_checks"] }) {
  if (!checks.length) return null;
  return (
    <ul style={{ margin: 0 }}>
      {checks.map((c, j) => (
        <li key={j}>
          <b>{c.check}</b>
          <pre style={{ background: "#f3f4f6", padding: 6, borderRadius: 4, margin: "4px 0" }}>{c.how}</pre>
          <span className="muted">If confirmed: {c.expected_if_confirmed}</span>
        </li>
      ))}
    </ul>
  );
}

function AnalysisView({ a, attempt, onPick }: { a: RootCauseAnalysis; attempt: number; onPick: (id: string) => void }) {
  const rc = a.root_cause;
  const fromLog = rc.reasoning.filter((r) => r.basis === "log");
  const fromKnowledge = rc.reasoning.filter((r) => r.basis === "general_knowledge");
  const fromFeedback = rc.reasoning.filter((r) => r.basis === "engineer_feedback");
  return (
    <>
      <div className="panel">
        <h2>Analysis{attempt > 1 ? <span className="muted" style={{ fontWeight: 400 }}> · attempt {attempt}</span> : null}</h2>
        {a.feedback_review && (
          <div className="banner info"><b>What changed after your feedback:</b> {a.feedback_review}</div>
        )}
        <div className="row" style={{ marginBottom: 8 }}>
          <span className={`badge ev-${rc.evidence_status}`}>{STATUS_TEXT[rc.evidence_status] ?? rc.evidence_status}</span>
          <span className={`badge sev-${a.severity}`}>{a.severity}</span>
          <span className="badge">{label(a.category)}</span>
        </div>
        <h3>Root cause</h3>
        <p style={{ marginTop: 0, fontSize: 15 }}>{rc.statement} <EvidenceChips ids={rc.evidence_ids} onPick={onPick} /></p>

        {fromLog.length > 0 && (
          <>
            <h3>Shown by the log</h3>
            <ul>{fromLog.map((r, i) => <li key={i}>{r.statement} <EvidenceChips ids={r.evidence_ids} onPick={onPick} /></li>)}</ul>
          </>
        )}
        {fromKnowledge.length > 0 && (
          <>
            <h3>From general product knowledge <span className="badge">not in this log</span></h3>
            <ul>{fromKnowledge.map((r, i) => <li key={i}>{r.statement}{r.evidence_ids.length > 0 && <> <EvidenceChips ids={r.evidence_ids} onPick={onPick} /></>}</li>)}</ul>
          </>
        )}

        {fromFeedback.length > 0 && (
          <>
            <h3>From your team's feedback <span className="badge">reported by an engineer</span></h3>
            <ul>{fromFeedback.map((r, i) => <li key={i}>{r.statement}</li>)}</ul>
          </>
        )}

        {a.verification_checks.some((c) => c.applies_to === -1) && (
          <>
            <h3>How to confirm</h3>
            <Checks checks={a.verification_checks.filter((c) => c.applies_to === -1)} />
          </>
        )}

        <p className="muted" style={{ fontSize: 12 }}>Summary: {a.summary}</p>
        <p className="muted" style={{ fontSize: 12 }}>Severity {a.severity}: {a.severity_rationale}</p>
      </div>

      <DesignChanges a={a} onPick={onPick} />
      <MigrationChanges a={a} onPick={onPick} />

      <div className="panel">
        <h2>Fix</h2>
        <ol>
          {a.remediation.map((r, i) => (
            <li key={i} style={{ marginBottom: 4 }}>
              {r.step}{" "}
              <span className={`badge sev-${r.risk === "high" ? "high" : r.risk === "medium" ? "medium" : "low"}`}>{r.risk} risk</span>{" "}
              {r.requires_approval && <span className="badge">needs approval</span>}
            </li>
          ))}
        </ol>
        {a.prevention.length > 0 && (<><h3>Prevention</h3><ul>{a.prevention.map((p, i) => <li key={i}>{p}</li>)}</ul></>)}
        {a.missing_information.length > 0 && (<><h3>Not in the log, would settle the cause</h3><ul>{a.missing_information.map((m, i) => <li key={i}>{m}</li>)}</ul></>)}
        {a.similar_incident_notes && (<><h3>Related past incidents</h3><p>{a.similar_incident_notes}</p></>)}
      </div>

      {a.alternatives.length > 0 && (
        <details className="panel">
          <summary><b>Other possible causes the log can't rule out ({a.alternatives.length})</b></summary>
          {a.alternatives.map((h, i) => (
            <div className="hyp" key={i} style={{ marginTop: 10 }}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <b>{h.title}</b>
                <span className={`badge str-${h.evidence_strength}`}>{h.evidence_strength} evidence</span>
              </div>
              <p style={{ margin: "6px 0" }}>{h.explanation}</p>
              <div style={{ fontSize: 12 }}>
                Supported by: <EvidenceChips ids={h.supporting_evidence_ids} onPick={onPick} />
                {h.contradicting_evidence_ids.length > 0 && <> · Contradicted by: <EvidenceChips ids={h.contradicting_evidence_ids} onPick={onPick} contra /></>}
              </div>
              {a.verification_checks.some((c) => c.applies_to === i) && (
                <div style={{ marginTop: 8 }}><h3>How to check</h3><Checks checks={a.verification_checks.filter((c) => c.applies_to === i)} /></div>
              )}
            </div>
          ))}
        </details>
      )}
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
    setTimeout(() => document.getElementById(`ev-${eid}`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
  };

  if (error) return <div className="banner err">Could not load incident: {error}</div>;
  if (!incident) return <div className="muted">Loading...</div>;

  const analysis = incident.latest_analysis;
  const raw = analysis?.result ?? null;
  // Analyses made before the evidence-first format have no root_cause.
  const result = raw && "root_cause" in raw ? (raw as RootCauseAnalysis) : null;
  const legacy = !!raw && !result;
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
            {[incident.primary_error_code, ...incident.external_codes].filter((c, i, all): c is string => !!c && all.indexOf(c) === i).slice(0, 3).map((c) => (
              <Link key={c} href={`/intelligence/patterns?${new URLSearchParams({ code: c, days: "60" })}`} title="How often this code comes back">
                <span className="badge">pattern: {c}</span>
              </Link>
            ))}
            {incident.recurrence_count > 0 && (
              <Link href={`/incidents?fingerprint=${incident.fingerprint}`}><span className="badge sev-medium">seen {incident.recurrence_count} time{incident.recurrence_count === 1 ? "" : "s"} before</span></Link>
            )}
          </div>
        </div>
        <div className="row">
          <button
            className="secondary"
            title="Incident summary, business impact, timeline, root cause, resolution and prevention in one PDF"
            onClick={async () => {
              try { await api.downloadReport("investigation", { incident_id: incident.id, tz: browserTimeZone() }, "pdf"); }
              catch (e) { setError((e as Error).message); }
            }}
          >
            RCA report (PDF)
          </button>
          <button
            className="secondary"
            disabled={busy || incident.status === "analyzing"}
            onClick={async () => { setBusy(true); try { setIncident(await api.reanalyze(incident.id)); } catch (e) { setError((e as Error).message); } setBusy(false); }}
          >
            {incident.status === "analyzing" ? "Analysing..." : analysis ? "Re-run analysis" : "Run analysis"}
          </button>
        </div>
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
          {result?.human_review.required && (
            <div className="banner warn">
              <b>Needs a person to check.</b>
              <ul style={{ margin: "4px 0 0" }}>{result.human_review.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
            </div>
          )}

          <LogProves incident={incident} a={result} onPick={pick} />

          {result && analysis ? (
            <>
              <AnalysisView a={result} attempt={analysis.attempt} onPick={pick} />
              {incident.status !== "analyzing" && <FeedbackPanel incident={incident} analysis={analysis} onChange={setIncident} />}
              <AttemptHistory incident={incident} />
            </>
          ) : legacy ? (
            <div className="banner info">This incident's analysis was made with an earlier report format. Click <b>Re-run analysis</b> for the evidence-first report.</div>
          ) : (
            incident.status !== "analyzing" && (
              <div className="banner info">No analysis yet. Preliminary category from the parser: {label(incident.preliminary_category)}.</div>
            )
          )}

          <MappingDesignPanel incidentId={incident.id} onPick={pick} refreshKey={`${analysis?.id ?? ""}-${incident.status}`} />

          <details className="panel" open={!!highlight}>
            <summary><b>All extracted log records ({incident.events.length})</b> <span className="muted">· click any id on this page to open it here</span></summary>
            <div style={{ marginTop: 10 }}>
              {incident.events.map((e) => (
                <EventCard key={e.evidence_id} e={e} incident={incident} highlighted={highlight === e.evidence_id} />
              ))}
            </div>
          </details>
        </div>

        <div>
          <CopilotPanel incidentId={incident.id} />

          <div className="panel">
            <h2>All run facts</h2>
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

          <SlaPanel key={`${incident.id}-${incident.resolved_at ?? ""}`} incidentId={incident.id} />

          <RemediationPanel incidentId={incident.id} />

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
