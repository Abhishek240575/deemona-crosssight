"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { api, CauseState, IncidentDetail, label, Rca, RcaCheck, ResolutionBody, ResolutionRecord, ValidationOutcome } from "@/lib/api";
import { can } from "@/lib/auth";

// "Confirmed" and "verified" are only ever used for something a person recorded.
export const CAUSE_TEXT: Record<CauseState, string> = {
  stated_by_log: "Stated by the log, not verified",
  probable: "Probable, not verified",
  possible: "Possible, not verified",
  insufficient_evidence: "The log doesn't show the cause",
  confirmed: "Confirmed by an engineer",
  partly_right: "Partly right",
  refuted: "Ruled out",
};

export const FIX_TEXT: Record<Rca["fix"]["state"], string> = {
  recommended: "Recommended, not verified",
  applied_not_verified: "Applied, result not verified",
  verified: "Verified: it worked",
  partly_worked: "Partly worked",
  did_not_work: "Did not work",
  not_used: "Not used, another fix was applied",
};

export const OUTCOME_TEXT: Record<ResolutionRecord["outcome"], string> = {
  worked: "Worked",
  partly_worked: "Partly worked",
  did_not_work: "Did not work",
  not_verified: "Not verified yet",
};

export const MATCH_TEXT: Record<ResolutionRecord["cause_match"], string> = {
  correct: "Suggested cause was right",
  partly_correct: "Suggested cause was partly right",
  incorrect: "Suggested cause was wrong",
  no_suggestion: "Nothing was suggested",
};

const SOLUTION_TEXT: Record<ResolutionRecord["solution_match"], string> = {
  as_recommended: "As recommended",
  modified: "Recommended, with changes",
  different: "A different fix",
  no_suggestion: "No fix was suggested",
};

export const REPAIR_TEXT: Record<string, string> = {
  expression_repair: "Correct an expression",
  transformation_repair: "Correct a transformation",
  mapping_reconstruction: "Rebuild the mapping",
  parameter_correction: "Correct a parameter or parameter file",
  connection_correction: "Correct a connection",
  runtime_configuration_correction: "Correct the runtime configuration",
  infrastructure_correction: "Correct the infrastructure",
  no_mapping_change: "No mapping change",
};

export function duration(minutes: number | null | undefined): string {
  if (minutes == null) return "not recorded";
  const m = Math.round(minutes);
  if (m < 60) return `${m} min`;
  if (m < 48 * 60) return `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`;
  return `${(m / 1440).toFixed(1)} days`;
}

function Ids({ ids, onPick }: { ids: string[]; onPick: (id: string) => void }) {
  return <>{ids.map((id) => <button key={id} type="button" className="chip" onClick={() => onPick(id)}>{id}</button>)}</>;
}

/** The three questions, answered separately, plus severity and business impact side by side. */
export function RcaSummary({ rca }: { rca: Rca }) {
  const v = rca.validation;
  const biz = rca.impact.business;
  return (
    <div className="rca-strip" aria-label="Status of this investigation">
      <div className="rca-cell ev">
        <div className="k">Evidence</div>
        <div className="v">{label(rca.evidence.quality)}</div>
        <div className="s">{rca.evidence.quality_reason}</div>
      </div>
      <div className="rca-cell inf">
        <div className="k">Root cause</div>
        <div className="v">{rca.inference ? CAUSE_TEXT[rca.inference.state] : "Not investigated"}</div>
        <div className="s">{rca.inference?.state_reason ?? "Run the analysis to get a likely cause."}</div>
      </div>
      <div className="rca-cell val">
        <div className="k">Validation</div>
        <div className="v">{v.total ? `${v.done} of ${v.total} checks done` : "No checks"}</div>
        <div className="s">{v.required ? "Someone has to verify the cause before it is treated as fact." : rca.inference ? "No further check of the cause is required." : ""}</div>
      </div>
      <div className="rca-cell">
        <div className="k">Technical severity</div>
        <div className="v">{rca.impact.technical.severity ? label(rca.impact.technical.severity) : "Not rated"}</div>
        <div className="s">{rca.impact.technical.reason ?? ""}</div>
      </div>
      <div className="rca-cell">
        <div className="k">Business impact</div>
        <div className="v">{biz.assessed ? `SLA ${label(biz.sla_status)}` : "Not known"}</div>
        <div className="s">{biz.assessed ? [biz.business_service, biz.criticality && `${biz.criticality} pipeline`].filter(Boolean).join(" · ") : biz.reason}</div>
      </div>
    </div>
  );
}

/** What the log proves beyond the quoted error, and what it leaves open. Goes inside the evidence panel. */
export function EvidenceDetails({ rca, onPick }: { rca: Rca; onPick: (id: string) => void }) {
  const e = rca.evidence;
  const x = e.extracted;
  const values: [string, string[]][] = [["Files", x.files], ["Parameters", x.parameters], ["Expression", x.expressions], ["System error number", x.os_errors]];
  return (
    <>
      {e.observations.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>Confirmed observations</h3>
          <ul>{e.observations.map((o, i) => <li key={i}>{o.statement} <Ids ids={o.evidence_ids} onPick={onPick} /></li>)}</ul>
        </>
      )}
      {values.some(([, v]) => v.length > 0) && (
        <>
          <h3>Values in the log</h3>
          <dl className="facts">
            {values.filter(([, v]) => v.length).map(([k, v]) => (<div key={k} style={{ display: "contents" }}><dt>{k}</dt><dd>{v.join(", ")}</dd></div>))}
          </dl>
        </>
      )}
      {e.not_established.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>What the log does not show</h3>
          <ul>{e.not_established.map((g, i) => <li key={i}>{g}</li>)}</ul>
        </>
      )}
      {e.source_type !== "log" && (
        <div className="banner warn" style={{ marginTop: 10 }}>
          <b>{e.source_type === "screenshot_transcription" ? "Copied from a screenshot, not the original log." : "Written down by hand, not the original log."}</b>{" "}
          {e.unverified_fields.length > 0 && <>Unreadable or unknown: {e.unverified_fields.map(label).join(", ").toLowerCase()}. </>}
          {e.notes.length > 0 && (
            <details>
              <summary>{e.notes.length} comment{e.notes.length === 1 ? "" : "s"} in the file {e.notes.length === 1 ? "is" : "are"} not counted as evidence</summary>
              <ul style={{ margin: "4px 0 0" }}>{e.notes.map((n) => <li key={n.evidence_id}>{n.message} <span className="muted">(line {n.line_start})</span></li>)}</ul>
            </details>
          )}
        </div>
      )}
    </>
  );
}

/** The likely cause from CrossSight's own rule, shown while there is no Claude investigation. */
export function RuleInference({ rca, onPick }: { rca: Rca; onPick: (id: string) => void }) {
  const inf = rca.inference;
  if (!inf || inf.source !== "rule") return null;
  return (
    <div className="panel rca-inf">
      <h2><span className="step">2</span> Inference: what CrossSight believes happened</h2>
      <div className="row" style={{ marginBottom: 8 }}><span className={`badge cause-${inf.state}`}>{CAUSE_TEXT[inf.state]}</span><span className="badge">from a built-in rule, not Claude</span></div>
      <p style={{ marginTop: 0, fontSize: 15 }}>{inf.statement} <Ids ids={inf.evidence_ids} onPick={onPick} /></p>
      <h3>Other explanations the log can&apos;t rule out</h3>
      <ul>{inf.alternatives.map((a, i) => <li key={i}>{a.title}</li>)}</ul>
    </div>
  );
}

const OUTCOMES: { value: ValidationOutcome; test: string; collect: string }[] = [
  { value: "confirmed", test: "Supports the cause", collect: "Got it" },
  { value: "refuted", test: "Rules it out", collect: "Not available" },
  { value: "inconclusive", test: "Inconclusive", collect: "Inconclusive" },
];

function CheckRow({ c, incidentId, editable, onSaved }: { c: RcaCheck; incidentId: string; editable: boolean; onSaved: (r: Rca) => void }) {
  const [open, setOpen] = useState(false);
  const [outcome, setOutcome] = useState<ValidationOutcome | null>(null);
  const [finding, setFinding] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const text = (o: ValidationOutcome) => OUTCOMES.find((x) => x.value === o)![c.kind];
  const choices = c.kind === "collect" ? OUTCOMES.filter((o) => o.value !== "refuted") : OUTCOMES;
  const save = async () => {
    if (!outcome) return;
    setBusy(true);
    setErr(null);
    try {
      onSaved(await api.recordValidation(incidentId, { check_key: c.key, outcome, finding }));
      setOpen(false); setOutcome(null); setFinding("");
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  };
  return (
    <li className="check">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-start", flexWrap: "nowrap" }}>
        <div>
          <b>{c.check}</b>
          {c.alternative && <span className="muted"> · tests another possible cause: {c.alternative}</span>}
        </div>
        {c.result ? <span className={`badge vr-${c.result.outcome}`}>{text(c.result.outcome)}</span> : <span className="badge">Not done</span>}
      </div>
      <pre className="how">{c.how}</pre>
      <div className="muted">{c.kind === "collect" ? "You should get: " : "If the cause is right: "}{c.expected_if_confirmed}</div>
      {c.result && (
        <div style={{ marginTop: 4 }}>
          {c.result.finding && <>Found: {c.result.finding} </>}
          <span className="muted">{c.result.user_email ?? "someone"}, {new Date(c.result.created_at).toLocaleString()}{!c.result.counts && " · recorded for an earlier investigation, so it does not count towards this cause"}</span>
        </div>
      )}
      {editable && !open && <button type="button" className="secondary small" style={{ marginTop: 6 }} onClick={() => setOpen(true)}>{c.result ? "Record again" : "Record result"}</button>}
      {open && (
        <div style={{ marginTop: 6 }}>
          <div className="row" style={{ gap: 6 }}>
            {choices.map((o) => (
              <button key={o.value} type="button" aria-pressed={outcome === o.value} className={`small${outcome === o.value ? "" : " secondary"}`} onClick={() => setOutcome(o.value)}>{o[c.kind]}</button>
            ))}
          </div>
          <textarea aria-label="What you found" className="plain" rows={2} style={{ marginTop: 6 }} value={finding} onChange={(e) => setFinding(e.target.value)}
            placeholder={outcome === "refuted" ? "What did you find? (required)" : "What did you find? For example the path, the value or the command output"} />
          <div className="row" style={{ gap: 6, marginTop: 6 }}>
            <button type="button" className="small" disabled={busy || !outcome || (outcome === "refuted" && !finding.trim())} onClick={save}>Save result</button>
            <button type="button" className="small secondary" onClick={() => setOpen(false)}>Cancel</button>
          </div>
          {err && <div className="banner err" style={{ marginTop: 6 }}>{err}</div>}
        </div>
      )}
    </li>
  );
}

export function ValidationPanel({ rca, onChange, locked }: { rca: Rca; onChange: (r: Rca) => void; locked: boolean }) {
  const { me } = useSession();
  const v = rca.validation;
  if (!rca.inference && !v.checks.length) return null;
  const editable = can(me, "incidents:resolve") && !locked;
  return (
    <div className="panel rca-val">
      <h2><span className="step">3</span> Validation required: what someone has to check</h2>
      <p className="muted" style={{ marginTop: 0 }}>The cause counts as confirmed when every check of it supports it, or when an engineer verifies it in the resolution.</p>
      {v.checks.length > 0 ? (
        <ul className="checks">{v.checks.map((c) => <CheckRow key={c.key} c={c} incidentId={rca.incident_id} editable={editable} onSaved={onChange} />)}</ul>
      ) : <p className="muted">This investigation lists no checks.</p>}
      {v.missing_information.length > 0 && (<><h3>Missing information</h3><ul>{v.missing_information.map((m, i) => <li key={i}>{m}</li>)}</ul></>)}
      {v.earlier_results.length > 0 && (
        <details>
          <summary>Results from earlier investigations ({v.earlier_results.length})</summary>
          <ul>{v.earlier_results.map((r, i) => <li key={i}>{r.check}: {r.outcome}{r.finding && `. ${r.finding}`}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

export function FixPanel({ rca }: { rca: Rca }) {
  const f = rca.fix;
  if (!f.steps.length && !rca.mapping_repair) return null;
  return (
    <div className="panel">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>Recommended fix</h2>
        <span className={`badge fix-${f.state}`}>{FIX_TEXT[f.state]}</span>
      </div>
      {f.on_hold && <div className="banner warn" style={{ marginTop: 10 }}><b>Find the actual value first.</b> The right correction depends on a value the log doesn&apos;t show. Record it under the checks above.</div>}
      <ol>
        {f.steps.map((r, i) => (
          <li key={i} style={{ marginBottom: 4 }}>
            {r.step}{" "}
            {r.risk && <span className={`badge sev-${r.risk}`}>{r.risk} risk</span>}{" "}
            {r.requires_approval && <span className="badge">needs approval</span>}{" "}
            {r.after_validation && <span className="badge vr-inconclusive">only after the cause is checked</span>}
          </li>
        ))}
      </ol>
      {rca.mapping_repair && <p><b>Kind of correction:</b> {REPAIR_TEXT[rca.mapping_repair.type] ?? label(rca.mapping_repair.type)}. {rca.mapping_repair.rationale}</p>}
      {f.checklist.length > 0 && (<><h3>Before you rerun</h3><ul>{f.checklist.map((c, i) => <li key={i}>{c}</li>)}</ul></>)}
      {f.prevention.length > 0 && (<><h3>Prevention</h3><ul>{f.prevention.map((p, i) => <li key={i}>{p}</li>)}</ul></>)}
    </div>
  );
}

function Recorded({ r }: { r: ResolutionRecord }) {
  return (
    <table className="compare">
      <thead><tr><th></th><th>CrossSight suggested</th><th>What really happened</th></tr></thead>
      <tbody>
        <tr>
          <th scope="row">Root cause</th>
          <td>{r.suggested_root_cause ?? <span className="muted">Nothing</span>}</td>
          <td>{r.confirmed_root_cause}<div><span className={`badge ${r.cause_verified ? "cause-confirmed" : ""}`}>{r.cause_verified ? "verified" : "believed, not verified"}</span> <span className="muted">{MATCH_TEXT[r.cause_match]}</span></div></td>
        </tr>
        <tr>
          <th scope="row">Fix</th>
          <td>{r.recommended_solution.length ? r.recommended_solution.join(" · ") : <span className="muted">Nothing</span>}</td>
          <td>{r.applied_solution}<div><span className={`badge out-${r.outcome}`}>{OUTCOME_TEXT[r.outcome]}</span> <span className="muted">{SOLUTION_TEXT[r.solution_match]}</span></div>{r.outcome_evidence && <div className="muted">{r.outcome_evidence}</div>}</td>
        </tr>
        <tr><th scope="row">Time to resolve</th><td></td><td>{duration(r.minutes_to_resolve)}{r.minutes_source === "logged_to_now" && <span className="muted"> from being logged in CrossSight</span>}</td></tr>
      </tbody>
    </table>
  );
}

function Choice<T extends string>({ name, legend, value, options, onChange }: {
  name: string; legend: string; value: T | null; options: [T, string][]; onChange: (v: T) => void;
}) {
  return (
    <fieldset className="choice">
      <legend>{legend}</legend>
      {options.map(([v, t]) => (
        <label key={v}><input type="radio" name={name} checked={value === v} onChange={() => onChange(v)} /> {t}</label>
      ))}
    </fieldset>
  );
}

/** What the real cause and fix were, next to what was suggested. Feeds the knowledge base. */
export function ResolutionPanel({ incident, rca, onSaved }: { incident: IncidentDetail; rca: Rca; onSaved: (r: Rca) => void }) {
  const { me } = useSession();
  const last = rca.resolution;
  const [open, setOpen] = useState(false);
  const [cause, setCause] = useState("");
  const [verified, setVerified] = useState<"yes" | "no" | null>(null);
  const [causeMatch, setCauseMatch] = useState<ResolutionBody["cause_match"]>(null);
  const [fix, setFix] = useState("");
  const [fixMatch, setFixMatch] = useState<ResolutionBody["solution_match"]>(null);
  const [outcome, setOutcome] = useState<ResolutionBody["outcome"] | null>(null);
  const [proof, setProof] = useState("");
  const [time, setTime] = useState("");
  const [unit, setUnit] = useState<"min" | "h">("h");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const suggestedCause = rca.inference?.statement ?? null;
  const suggestedFix = rca.fix.steps.map((s) => s.step);
  const needsProof = outcome === "worked" || outcome === "did_not_work";
  const ready = cause.trim() && verified && fix.trim() && outcome && (!suggestedCause || causeMatch) && (!suggestedFix.length || fixMatch) && (!needsProof || proof.trim());

  const start = () => {
    setCause(last?.confirmed_root_cause ?? ""); setFix(last?.applied_solution ?? "");
    setVerified(last ? (last.cause_verified ? "yes" : "no") : null);
    setCauseMatch(last && last.cause_match !== "no_suggestion" ? last.cause_match : null);
    setFixMatch(last && last.solution_match !== "no_suggestion" ? last.solution_match : null);
    setOutcome(null); setProof(""); setErr(null);
    setTime(last?.minutes_source === "engineer" && last.minutes_to_resolve != null ? String(last.minutes_to_resolve) : ""); setUnit(last ? "min" : "h");
    setOpen(true);
  };
  const save = async () => {
    if (!ready || !outcome) return;
    setBusy(true);
    setErr(null);
    try {
      const n = time.trim() ? Number(time) : NaN;
      onSaved(await api.recordResolution(incident.id, {
        confirmed_root_cause: cause, cause_verified: verified === "yes", cause_match: causeMatch, applied_solution: fix, solution_match: fixMatch,
        outcome, outcome_evidence: proof, minutes_to_resolve: Number.isFinite(n) ? Math.round(n * (unit === "h" ? 60 : 1)) : null,
      }));
      setOpen(false);
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  };

  return (
    <div className="panel" id="resolution">
      <h2>Resolution: what really happened</h2>
      {last ? <Recorded r={last} /> : incident.resolution_notes ? (
        <p><b>Resolved {incident.resolved_at ? new Date(incident.resolved_at).toLocaleString() : ""}:</b> {incident.resolution_notes}</p>
      ) : !open && <p className="muted" style={{ marginTop: 0 }}>Record the actual cause and fix. CrossSight compares them with its suggestion and uses them when this kind of failure comes back.</p>}
      {rca.earlier_resolutions.length > 0 && (
        <details><summary>Earlier records ({rca.earlier_resolutions.length})</summary>{rca.earlier_resolutions.map((r) => <Recorded key={r.id} r={r} />)}</details>
      )}
      {can(me, "incidents:resolve") && !open && incident.status !== "analyzing" && (
        <button type="button" className={last ? "secondary" : undefined} style={{ marginTop: 8 }} onClick={start}>{last ? "Update the resolution" : "Record the resolution"}</button>
      )}
      {open && (
        <div className="resolution-form">
          {suggestedCause && <p className="quote-soft"><span className="muted">CrossSight suggested this cause:</span> {suggestedCause}</p>}
          <label>Actual root cause
            <textarea className="plain" rows={2} value={cause} onChange={(e) => setCause(e.target.value)} placeholder="What really caused the failure?" />
          </label>
          <Choice name="verified" legend="Did someone verify this cause?" value={verified} onChange={setVerified}
            options={[["yes", "Yes, it was checked"], ["no", "No, it is what we believe"]]} />
          {suggestedCause && <Choice name="cm" legend="Was the suggested cause right?" value={causeMatch} onChange={setCauseMatch}
            options={[["correct", "Right"], ["partly_correct", "Partly"], ["incorrect", "Wrong"]]} />}
          {suggestedFix.length > 0 && <p className="quote-soft"><span className="muted">CrossSight recommended:</span> {suggestedFix.join(" · ")}</p>}
          <label>Solution applied
            <textarea className="plain" rows={2} value={fix} onChange={(e) => setFix(e.target.value)} placeholder="What did you change?" />
          </label>
          {suggestedFix.length > 0 && <Choice name="sm" legend="Compared with the recommendation" value={fixMatch} onChange={setFixMatch}
            options={[["as_recommended", "As recommended"], ["modified", "With changes"], ["different", "A different fix"]]} />}
          <Choice name="out" legend="Did it work?" value={outcome} onChange={setOutcome}
            options={[["worked", "Yes"], ["partly_worked", "Partly"], ["did_not_work", "No"], ["not_verified", "Not verified yet"]]} />
          {outcome && (
            <label>{needsProof ? "How do you know?" : "Details (optional)"}
              <textarea className="plain" rows={2} value={proof} onChange={(e) => setProof(e.target.value)} placeholder="For example the rerun's id, its status and row counts" />
            </label>
          )}
          {outcome && outcome !== "did_not_work" && (
            <label>Time to resolve (optional)
              <span className="row" style={{ gap: 6 }}>
                <input type="number" min={0} step="any" value={time} onChange={(e) => setTime(e.target.value)} style={{ width: 90 }} />
                <select aria-label="Unit" value={unit} onChange={(e) => setUnit(e.target.value as "min" | "h")}><option value="h">hours</option><option value="min">minutes</option></select>
                <span className="muted">Left empty, it is counted from when the incident was logged.</span>
              </span>
            </label>
          )}
          {outcome === "did_not_work" && <div className="banner info">The incident stays open. The next investigation is told that this fix failed.</div>}
          <div className="row" style={{ gap: 6 }}>
            <button type="button" disabled={!ready || busy} onClick={save}>{outcome === "did_not_work" ? "Save and keep open" : "Save and mark resolved"}</button>
            <button type="button" className="secondary" onClick={() => setOpen(false)}>Cancel</button>
          </div>
          {err && <div className="banner err" style={{ marginTop: 8 }}>{err}</div>}
        </div>
      )}
    </div>
  );
}

/** Loads the RCA view and reloads it whenever the incident changes. */
export function useRca(incident: IncidentDetail | null): [Rca | null, (r: Rca) => void, string | null] {
  const [rca, setRca] = useState<Rca | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const id = incident?.id;
  useEffect(() => {
    if (!id) return;
    let live = true;
    api.rca(id).then((r) => { if (live) { setRca(r); setErr(null); } }).catch((e) => { if (live) setErr((e as Error).message); });
    return () => { live = false; };
  }, [id, incident?.status, incident?.latest_analysis?.id, incident?.latest_analysis?.feedback.length, incident?.resolved_at]);
  return [rca, setRca, err];
}

