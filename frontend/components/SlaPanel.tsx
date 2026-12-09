"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { fmtMinutes } from "@/components/Period";
import { useSession } from "@/components/Session";
import { api, IncidentSla, label } from "@/lib/api";
import { can } from "@/lib/auth";

const SOURCE: Record<string, string> = {
  recorded: "recorded by an engineer",
  iics_activity: "IICS activity end time",
  log: "primary error's log timestamp",
  resolved: "time marked resolved (no recovery time recorded)",
};

// <input type="datetime-local"> works in the browser's time zone; the API stores UTC.
const toLocalInput = (iso: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const fromLocalInput = (v: string) => (v ? new Date(v).toISOString() : null);
const when = (s: string | null) => (s ? new Date(s).toLocaleString() : "—");

export function SlaPanel({ incidentId }: { incidentId: string }) {
  const { me } = useSession();
  const [d, setD] = useState<IncidentSla | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [failed, setFailed] = useState("");
  const [recovered, setRecovered] = useState("");

  useEffect(() => {
    api.incidentSla(incidentId).then(setD).catch((e) => setErr((e as Error).message));
  }, [incidentId]);

  if (err && !d) return <div className="panel"><h2>SLA &amp; business impact</h2><div className="banner err">{err}</div></div>;
  if (!d) return null;

  const run = async (fn: () => Promise<IncidentSla>) => {
    setBusy(true);
    setErr(null);
    try {
      setD(await fn());
      setEditing(false);
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  };

  const ex = d.impact_explanation;
  return (
    <div className="panel">
      <h2>SLA &amp; business impact</h2>
      {err && <div className="banner err">{err}</div>}
      {d.sla ? (
        <>
          <div className="row" style={{ gap: 8, marginBottom: 6 }}>
            <span className={`badge sla-${d.status}`}>{label(d.status)}</span>
            <span className={`badge sev-${d.sla.criticality}`}>{d.sla.criticality}</span>
            {d.repeat.is_repeat && <span className="badge">repeat failure ({d.repeat.previous_in_lookback} in {d.repeat.lookback_days} days)</span>}
          </div>
          <div style={{ fontSize: 13 }}>
            <div><b>Deadline:</b> {when(d.deadline)} <span className="note">({d.sla.deadline} {d.sla.timezone})</span></div>
            {d.status === "breached" && <div><b>Late by:</b> {fmtMinutes(d.minutes_late)}</div>}
            {(d.status === "at_risk" || d.status === "on_track") && <div><b>Time left:</b> {fmtMinutes(d.minutes_to_deadline)}</div>}
            {d.sla.business_owner && <div><b>Business owner:</b> {d.sla.business_owner}</div>}
            {d.sla.business_service && <div><b>Depends on it:</b> {d.sla.business_service}</div>}
            {d.escalations_due.length > 0 && (
              <div><b>Escalations due:</b> {d.escalations_due.map((e) => `L${e.level} ${e.notify}`).join("; ")}</div>
            )}
          </div>
        </>
      ) : (
        <p className="muted" style={{ fontSize: 13 }}>
          {d.pipeline ? <>No SLA is configured for <b>{d.pipeline}</b>. </> : "This incident names no pipeline, so no SLA applies. "}
          <Link href="/sla">SLA settings</Link>
        </p>
      )}

      <h3>Timeline</h3>
      <div style={{ fontSize: 13 }}>
        <div><b>Failed:</b> {when(d.failed_at)} {d.failed_at_source && <span className="note">({SOURCE[d.failed_at_source]})</span>}</div>
        <div><b>Detected (logged):</b> {when(d.detected_at)} {d.time_to_detect_minutes !== null && <span className="note">after {fmtMinutes(d.time_to_detect_minutes)}</span>}</div>
        <div><b>Recovered:</b> {when(d.recovered_at)} {d.recovered_at_source && <span className="note">({SOURCE[d.recovered_at_source]})</span>} {d.time_to_recover_minutes !== null && <span className="note">after {fmtMinutes(d.time_to_recover_minutes)}</span>}</div>
      </div>
      {can(me, "incidents:resolve") && !editing && (
        <button className="secondary" style={{ marginTop: 6 }} onClick={() => { setFailed(toLocalInput(d.failed_at_source === "recorded" ? d.failed_at : null)); setRecovered(toLocalInput(d.recovered_at_source === "recorded" ? d.recovered_at : null)); setEditing(true); }}>
          Record failure / recovery time
        </button>
      )}
      {editing && (
        <form
          style={{ marginTop: 8 }}
          onSubmit={(e) => { e.preventDefault(); run(() => api.setIncidentTimeline(incidentId, { failed_at: fromLocalInput(failed), recovered_at: fromLocalInput(recovered) })); }}
        >
          <label className="note">Failed at (your time zone; empty uses the source)</label>
          <input type="datetime-local" value={failed} onChange={(e) => setFailed(e.target.value)} />
          <label className="note">Data recovered at (empty uses the resolved time)</label>
          <input type="datetime-local" value={recovered} onChange={(e) => setRecovered(e.target.value)} />
          <div className="row" style={{ marginTop: 6 }}>
            <button type="submit" disabled={busy}>Save</button>
            <button type="button" className="secondary" onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </form>
      )}

      <h3>Impact explanation</h3>
      {ex ? (
        <div style={{ fontSize: 13 }}>
          <p>{ex.summary}</p>
          {ex.affected.length > 0 && <p><b>Affected:</b> {ex.affected.join(", ")}</p>}
          <p><b>Message for the business owner:</b> {ex.message_for_business_owner}</p>
          {ex.unknowns.length > 0 && <p><b>Not known:</b> {ex.unknowns.join("; ")}</p>}
          <p className="note">Written by {ex.model} on {new Date(ex.generated_at).toLocaleString()} from the calculated facts above. The status and deadline are not decided by AI.</p>
        </div>
      ) : (
        <p className="note">Claude can explain the impact in plain words for the business owner, using only the facts above.</p>
      )}
      {can(me, "incidents:analyze") && (
        <button className="secondary" disabled={busy} onClick={() => run(() => api.explainImpact(incidentId))}>
          {busy ? "Working..." : ex ? "Explain again" : "Explain business impact"}
        </button>
      )}
    </div>
  );
}
