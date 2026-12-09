"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { api, label, RemediationAction, RemediationRecommendation } from "@/lib/api";
import { can } from "@/lib/auth";

const when = (s: string | null) => (s ? new Date(s).toLocaleString() : "");

function describe(a: { action_type: string; params: Record<string, unknown> }) {
  const p = a.params;
  switch (a.action_type) {
    case "create_ticket": return `${p.priority ?? ""} · ${p.summary ?? ""}`;
    case "escalate": return `Level ${p.level}${p.contact ? ` · ${p.contact}` : ""}`;
    case "retry_job": return `IICS task ${p.task_id} (${p.task_type})`;
    case "verify_configuration": return `${(p.checks as string[] | undefined)?.length ?? 0} checks`;
    default: return (p.message as string) || "";
  }
}

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge rm-${status}`}>{label(status)}</span>;
}

export function ActionCard({ a, onChange, showIncident }: { a: RemediationAction; onChange: (a: RemediationAction) => void; showIncident?: boolean }) {
  const { me } = useSession();
  const [note, setNote] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const approver = can(me, "remediation:approve");
  const proposer = can(me, "remediation:propose");
  const ownRetry = a.requires_second_person && a.requested_by === me?.user.email;

  const step = async (s: "approve" | "reject" | "cancel" | "rerun" | "verify", body: Record<string, unknown> = {}) => {
    setBusy(true);
    setErr(null);
    try {
      onChange(await api.remediationStep(a.id, s, body));
      setNote("");
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  };

  return (
    <div className="event" style={{ marginBottom: 8 }}>
      <div className="row" style={{ gap: 8 }}>
        <StatusBadge status={a.status} />
        <b>{a.label}</b>
        <span className="muted" style={{ fontSize: 13 }}>{describe(a)}</span>
        {a.ticket && <span className="badge">{a.ticket}</span>}
        {a.requires_second_person && <span className="badge sev-high">production action</span>}
        <button type="button" className="link" style={{ marginLeft: "auto", fontSize: 12 }} onClick={() => setOpen(!open)}>{open ? "hide trail" : "trail"}</button>
      </div>
      {showIncident && <div style={{ fontSize: 13 }}><Link href={`/incidents/${a.incident_id}`}>{a.incident_title}</Link></div>}
      <div className="note">Proposed by {a.requested_by} on {when(a.created_at)}{a.reason ? ` · ${a.reason}` : ""}{a.decided_by ? ` · ${a.status === "rejected" ? "rejected" : "approved"} by ${a.decided_by}` : ""}{a.decision_note ? `: ${a.decision_note}` : ""}</div>
      {a.action_type === "verify_configuration" && (
        <ul style={{ margin: "4px 0", fontSize: 13 }}>{((a.params.checks as string[]) ?? []).map((c) => <li key={c}>{c}</li>)}</ul>
      )}
      {a.error && <div className="banner err" style={{ marginTop: 6 }}>Attempt {a.attempts} failed: {a.error}</div>}
      {a.status === "executed" && a.action_type === "retry_job" && <div className="note">Run {String(a.result.run_id)} started. Check its result in IICS with “Check result”.</div>}
      {a.status === "verified" && <div className="note">Verified ({label(String(a.verification.method))}) {when(a.verified_at)}{a.verification.external_reference ? ` · ${a.verification.external_reference}` : ""}</div>}
      {a.status === "verification_failed" && <div className="banner err" style={{ marginTop: 6 }}>Verification failed{a.verification.error ? `: ${a.verification.error}` : ""}{a.verification.note ? `: ${a.verification.note}` : ""}</div>}
      {err && <div className="banner err" style={{ marginTop: 6 }}>{err}</div>}

      {a.status === "proposed" && (approver || proposer) && (
        <div className="inline-form" style={{ marginTop: 6 }}>
          <input placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} style={{ minWidth: 220 }} />
          {approver && (
            <button disabled={busy || ownRetry} title={ownRetry ? "Someone else must approve a production retry you proposed." : undefined} onClick={() => step("approve", { note })}>
              Approve and run
            </button>
          )}
          {approver && <button className="secondary" disabled={busy} onClick={() => step("reject", { note })}>Reject</button>}
          {(a.requested_by === me?.user.email || approver) && <button className="secondary" disabled={busy} onClick={() => step("cancel")}>Cancel</button>}
          {ownRetry && <span className="note">Needs a second approver.</span>}
        </div>
      )}
      {a.status === "failed" && approver && a.attempts < 3 && (
        <button className="secondary" style={{ marginTop: 6 }} disabled={busy || ownRetry} onClick={() => step("rerun")}>Run again (attempt {a.attempts + 1} of 3)</button>
      )}
      {a.status === "executed" && proposer && a.action_type === "retry_job" && (
        <button className="secondary" style={{ marginTop: 6 }} disabled={busy} onClick={() => step("verify")}>Check result</button>
      )}
      {a.status === "executed" && proposer && a.action_type === "verify_configuration" && (
        <div className="inline-form" style={{ marginTop: 6 }}>
          <input placeholder="What did you find?" value={note} onChange={(e) => setNote(e.target.value)} style={{ minWidth: 220 }} />
          <button disabled={busy} onClick={() => step("verify", { outcome: "passed", note })}>Checks passed</button>
          <button className="secondary" disabled={busy} onClick={() => step("verify", { outcome: "failed", note })}>Checks failed</button>
        </div>
      )}
      {open && (
        <ul className="timeline">
          {a.events.map((e, i) => (
            <li key={i}>{when(e.at)} · <b>{label(e.kind)}</b>{e.actor ? ` · ${e.actor}` : ""}{Object.keys(e.details).length ? ` · ${JSON.stringify(e.details)}` : ""}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function RemediationPanel({ incidentId }: { incidentId: string }) {
  const { me } = useSession();
  const [recs, setRecs] = useState<{ items: RemediationRecommendation[]; note: string } | null>(null);
  const [actions, setActions] = useState<RemediationAction[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const propose = can(me, "remediation:propose");

  const load = useCallback(() => {
    api.remediationRecommendations(incidentId).then(setRecs).catch((e) => setErr((e as Error).message));
    api.remediationActions({ incident_id: incidentId }).then((r) => setActions(r.items)).catch((e) => setErr((e as Error).message));
  }, [incidentId]);
  useEffect(load, [load]);

  const submit = async (r: RemediationRecommendation) => {
    setErr(null);
    try {
      await api.proposeRemediation({ incident_id: incidentId, action_type: r.action_type, params: r.params, reason: r.reason, source: "recommendation" });
      load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  return (
    <div className="panel">
      <h2>Remediation</h2>
      {err && <div className="banner err">{err}</div>}
      {actions.map((a) => <ActionCard key={a.id} a={a} onChange={() => load()} />)}
      {recs && (
        <>
          <h3>Suggested actions</h3>
          <table style={{ fontSize: 13 }}>
            <tbody>
              {recs.items.map((r) => (
                <tr key={r.action_type}>
                  <td>
                    <b>{r.label}</b> {r.recommended && r.available && <span className="badge st-resolved">suggested</span>}
                    <div className="note">{r.available ? r.reason : r.unavailable_reason}</div>
                  </td>
                  <td style={{ width: 110, textAlign: "right" }}>
                    {propose && r.available && !r.already_active && (
                      <button className="secondary" onClick={() => submit(r)}>Propose</button>
                    )}
                    {r.already_active && <span className="note">already proposed</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="note">{recs.note} Nothing runs until someone with approval rights approves it.</p>
        </>
      )}
    </div>
  );
}
