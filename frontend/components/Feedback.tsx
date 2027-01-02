"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { Analysis, api, FeedbackVerdict, IncidentDetail, RootCauseAnalysis } from "@/lib/api";
import { can } from "@/lib/auth";

export const VERDICT_TEXT: Record<FeedbackVerdict, string> = {
  worked: "Fixed it",
  partly_right: "Partly right",
  wrong: "Wrong",
  not_helpful: "Not helpful",
};

const VERDICT_BADGE: Record<FeedbackVerdict, string> = {
  worked: "cause-confirmed",
  partly_right: "sev-medium",
  wrong: "sev-high",
  not_helpful: "sev-high",
};

/** Did the proposed root cause and fix hold up? A rejection with a reason starts a new
 * investigation that is given every rejected attempt, the reasons and what was tried. */
export function FeedbackPanel({ incident, analysis, onChange }: {
  incident: IncidentDetail;
  analysis: Analysis;
  onChange: (i: IncidentDetail) => void;
}) {
  const { me } = useSession();
  const [verdict, setVerdict] = useState<FeedbackVerdict | null>(null);
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState("");
  const [rerun, setRerun] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  if (!can(me, "incidents:resolve")) return null;
  const canRerun = can(me, "incidents:analyze");
  const left = incident.reinvestigations_limit - incident.reinvestigations_used;
  const rejecting = verdict !== null && verdict !== "worked";
  const willRerun = rejecting && rerun && canRerun && left > 0;

  const submit = async () => {
    if (!verdict) return;
    setBusy(true);
    setErr(null);
    try {
      onChange(await api.giveFeedback(incident.id, analysis.id, { verdict, reason, tried, reinvestigate: willRerun }));
      setVerdict(null); setReason(""); setTried("");
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  };

  return (
    <div className="panel">
      <h2>Feedback on this analysis</h2>
      <p className="muted" style={{ marginTop: 0 }}>Wrong or only partly right? Say why, and CrossSight investigates again with that in mind.</p>
      {analysis.feedback.length > 0 && (
        <ul style={{ margin: "0 0 8px" }}>
          {analysis.feedback.map((f) => (
            <li key={f.id} style={{ fontSize: 13 }}>
              <span className={`badge ${VERDICT_BADGE[f.verdict]}`}>{VERDICT_TEXT[f.verdict]}</span>{" "}
              {f.reason}{f.tried && <span className="muted"> · tried: {f.tried}</span>}
              <span className="muted"> · {f.user_email ?? "someone"}, {new Date(f.created_at).toLocaleString()}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="row" style={{ gap: 6 }}>
        {(Object.keys(VERDICT_TEXT) as FeedbackVerdict[]).map((v) => (
          <button key={v} type="button" className={verdict === v ? undefined : "secondary"} onClick={() => setVerdict(v)} disabled={busy}>
            {VERDICT_TEXT[v]}
          </button>
        ))}
      </div>
      {verdict && (
        <div style={{ marginTop: 8 }}>
          <textarea
            rows={3}
            placeholder={rejecting ? "Why is it wrong or not helpful? For example what you checked and found (required)" : "Anything worth noting (optional)"}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            style={{ fontFamily: "inherit", fontSize: 14 }}
          />
          {rejecting && (
            <textarea
              rows={2}
              placeholder="What did you try, and what happened? (optional)"
              value={tried}
              onChange={(e) => setTried(e.target.value)}
              style={{ fontFamily: "inherit", fontSize: 14, marginTop: 6 }}
            />
          )}
          {rejecting && canRerun && (
            <label className="row" style={{ gap: 6, marginTop: 6, fontSize: 13 }}>
              <input type="checkbox" checked={rerun && left > 0} disabled={left <= 0} onChange={(e) => setRerun(e.target.checked)} style={{ width: "auto" }} />
              {left > 0
                ? `Investigate again with this feedback (${left} of ${incident.reinvestigations_limit} left for this incident)`
                : "No re-investigations left for this incident; the feedback is still saved and used by the next run."}
            </label>
          )}
          <button style={{ marginTop: 8 }} disabled={busy || (rejecting && !reason.trim())} onClick={submit}>
            {willRerun ? "Send feedback and investigate again" : "Save feedback"}
          </button>
          {err && <div className="banner err" style={{ marginTop: 8 }}>{err}</div>}
        </div>
      )}
    </div>
  );
}

/** Every investigation of this incident, newest first, with the feedback each one got. */
export function AttemptHistory({ incident }: { incident: IncidentDetail }) {
  const [rows, setRows] = useState<Analysis[] | null>(null);
  const latestId = incident.latest_analysis?.id;
  const feedbackCount = incident.latest_analysis?.feedback.length ?? 0;
  useEffect(() => {
    api.listAnalyses(incident.id).then(setRows).catch(() => setRows([]));
  }, [incident.id, latestId, feedbackCount, incident.status]);
  if (!rows || rows.length < 2) return null;
  return (
    <details className="panel">
      <summary><b>Investigation attempts ({rows.length})</b></summary>
      {rows.map((a) => {
        const r = a.result && "root_cause" in a.result ? (a.result as RootCauseAnalysis) : null;
        return (
          <div key={a.id} style={{ marginTop: 10, fontSize: 13 }}>
            <div className="row" style={{ gap: 6 }}>
              <b>Attempt {a.attempt}</b>
              {a.id === latestId && <span className="badge">current</span>}
              {a.feedback_id && <span className="badge">after feedback</span>}
              {a.status === "failed" && <span className="badge st-analysis_failed">failed</span>}
              <span className="muted">{new Date(a.created_at).toLocaleString()}</span>
            </div>
            {r && <div>Root cause: {r.root_cause.statement}</div>}
            {r && r.remediation[0] && <div className="muted">Fix: {r.remediation.map((s) => s.step).join(" · ")}</div>}
            {a.error && <div className="muted">{a.error}</div>}
            {a.feedback.map((f) => (
              <div key={f.id}>
                <span className={`badge ${VERDICT_BADGE[f.verdict]}`}>{VERDICT_TEXT[f.verdict]}</span> {f.reason}
                {f.tried && <span className="muted"> · tried: {f.tried}</span>}
              </div>
            ))}
          </div>
        );
      })}
    </details>
  );
}
