"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { DeploymentBadge, target } from "@/components/Deployment";
import { useSession } from "@/components/Session";
import { LevelBadge, LEVELS, StateBadge } from "@/components/Validation";
import { api, Deployment, RollbackPlan } from "@/lib/api";
import { can } from "@/lib/auth";

const EVENT: Record<string, string> = {
  requested: "Approval asked for", approved: "Approved", rejected: "Rejected", invalidated: "Withdrawn", released: "Started", file_downloaded: "File downloaded",
  import_confirmed: "Import confirmed", import_failed: "Import failed", run_recorded: "Run recorded", cancelled: "Cancelled",
};

function Upload({ label, button, optional, send }: { label: string; button: string; optional?: boolean; send: (form: FormData) => Promise<void> }) {
  const [file, setFile] = useState<File | null>(null);
  const [zone, setZone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [busy, setBusy] = useState(false);
  const go = async () => {
    const form = new FormData();
    if (file) form.append("file", file);
    form.append("time_zone", zone);
    setBusy(true); await send(form); setBusy(false);
  };
  return (
    <>
      <div className="form-grid" style={{ margin: "10px 0" }}>
        <label>{label}<input type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label>Time zone of the PowerCenter server<input value={zone} maxLength={60} onChange={(e) => setZone(e.target.value)} /></label>
      </div>
      <button type="button" disabled={busy || (!file && !optional)} onClick={go}>{busy ? "Checking…" : button}</button>
    </>
  );
}

export default function DeploymentPage() {
  const { id } = useParams<{ id: string }>();
  const { me } = useSession();
  const router = useRouter();
  const [d, setD] = useState<Deployment | null>(null);
  const [plan, setPlan] = useState<RollbackPlan | null>(null);
  const [text, setText] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setD(null); api.deployment(id).then(setD).catch((e) => setErr((e as Error).message)); }, [id]);
  const status = d?.status;
  useEffect(() => { if (status) api.rollbackPlan(id).then(setPlan).catch(() => undefined); }, [id, status]);
  if (!d) return err ? <div className="banner err">{err}</div> : <p className="muted">Loading…</p>;

  const act = async (what: Promise<Deployment>) => {
    setErr(null);
    try { setD(await what); setText(""); } catch (e) { setErr((e as Error).message); api.deployment(id).then(setD).catch(() => undefined); }
  };
  const save = (which: "approved" | "backup" | "result") => api.downloadDeploymentFile(d.id, which, `${d.mapping}_${which}.xml`).then(() => api.deployment(id).then(setD)).catch((e) => setErr((e as Error).message));
  const may = can(me, "mappings:deploy"), decide = can(me, "mappings:approve"), production = d.environment_kind === "production";
  const left = d.approvals_needed - d.approved_by.length;
  const box = (label: string) => <label style={{ display: "block", margin: "10px 0", fontSize: 13 }} className="muted">{label}<textarea value={text} maxLength={2000} rows={2} style={{ width: "100%" }} onChange={(e) => setText(e.target.value)} /></label>;

  return (
    <>
      <p><Link href="/approvals">Approval Centre</Link> · <Link href="/deployments">Deployment History</Link></p>
      <div className="row"><h1 style={{ margin: 0 }}>{d.kind === "rollback" ? "Rollback" : "Deployment"} of {d.mapping}</h1><DeploymentBadge status={d.status} /></div>
      <p className="muted">To {target(d)}. Asked for {new Date(d.created_at).toLocaleString()} by {d.requested_by_email}.{d.rollback_of && <> Puts back what was there before <Link href={`/deployments/${d.rollback_of}`}>this deployment</Link>.</>}</p>
      {err && <div className="banner err">{err}</div>}
      {d.status_reason && <div className={`banner ${d.status === "succeeded" ? "info" : "warn"}`}>{d.status_reason}</div>}
      {d.rolled_back_by && <div className="banner warn">This deployment was <Link href={`/deployments/${d.rolled_back_by}`}>rolled back</Link>.</div>}

      <div className="panel">
        <h2>The file to deploy</h2>
        <table>
          <tbody>
            <tr><th>File</th><td>{d.kind === "rollback" ? "The backup taken before the deployment" : <>Version {d.proposed_version_no}, repaired from version {d.original_version_no}. <Link href={`/repairs/${d.repair_id}`}>See every change</Link></>}</td></tr>
            <tr><th>SHA-256</th><td><code style={{ overflowWrap: "anywhere" }}>{d.sha256}</code></td></tr>
            <tr><th>Why</th><td>{d.comment}</td></tr>
            {d.kind === "repair" && <tr><th>Repair</th><td>{d.repair_reason}{d.incident_id && <> For <Link href={`/incidents/${d.incident_id}`}>{d.incident_title}</Link>, with its root cause analysis.</>}</td></tr>}
            <tr><th>Risk</th><td>{d.high_risk ? <><b>High.</b><ul>{d.risks.map((r) => <li key={r}>{r}</li>)}</ul></> : "Nothing that counts as high risk by CrossSight's rules."}</td></tr>
          </tbody>
        </table>
      </div>
      {d.kind === "repair" && (
        <div className="panel">
          <div className="row"><h2 style={{ margin: 0 }}>Validation</h2><StateBadge state={d.validation_state} /></div>
          <p>{d.validation_summary} <Link href={`/validation/${d.repair_id}`}>Open the validation report</Link></p>
          <div className="row">{LEVELS.map(([k, t]) => <span key={k}>{t} <LevelBadge status={d.validation_levels[k]} /></span>)}</div>
        </div>
      )}
      <div className="panel">
        <h2>What it can affect</h2>
        <p><b>Changed:</b> {d.impact.changed.join(", ")}</p>
        <p><b>Target fields it reaches ({d.impact.target_fields.length}):</b> {d.impact.target_fields.join(", ") || "none found"}</p>
        {(["workflow", "session", "connection", "parameter_file"] as const).map((k) => d.impact[k].length > 0 && <p key={k}><b>{{ workflow: "Workflows", session: "Sessions", connection: "Connections", parameter_file: "Parameter files" }[k]}:</b> {d.impact[k].join(", ")}</p>)}
        <p className="muted">{d.impact.note} {d.proposed_version_id && <Link href={`/mappings/${d.mapping_id}/versions/${d.proposed_version_id}/insights`}>Full impact reports</Link>}</p>
      </div>

      <div className="panel">
        <h2>Approval</h2>
        <p>{d.approved_by.length} of {d.approvals_needed} needed.</p>
        {d.approvals.length > 0 && <ul>{d.approvals.map((a, i) => <li key={i}><b>{a.decision === "approved" ? "Approved" : "Rejected"}</b> by {a.user_email}, {new Date(a.created_at).toLocaleString()}: {a.comment}</li>)}</ul>}
        {d.status === "awaiting_approval" && decide && (
          d.cannot_approve ? <p className="muted">{d.cannot_approve}</p> : (
            <>
              {box("What you checked, or why you reject it")}
              <div className="row">
                <button type="button" disabled={!text.trim()} onClick={() => act(api.decideDeployment(d, "approve", text))}>Approve this file for {d.environment}</button>
                <button type="button" className="secondary" disabled={!text.trim()} onClick={() => act(api.decideDeployment(d, "reject", text))}>Reject</button>
              </div>
            </>
          )
        )}
        {d.status === "awaiting_approval" && !decide && <p className="muted">Your role can&apos;t approve deployments. {left} more {left === 1 ? "approval is" : "approvals are"} needed.</p>}
      </div>

      {may && ["awaiting_approval", "approved", "released", "succeeded"].includes(d.status) && (
        <div className="panel">
          <h2>{d.status === "succeeded" ? "Run after the import" : "Next step"}</h2>
          {d.status === "approved" && (
            <>
              <p>Export {d.mapping} from {d.repository} / {d.folder} now, before importing anything. {production ? "CrossSight keeps it as the backup and checks that nobody changed the mapping in the meantime." : "It becomes the backup. Outside production you can go on without one, but then there is no rollback."}</p>
              <Upload key="start" label="Export of what is there now (XML)" button="Start the deployment" optional={!production} send={(f) => act(api.startDeployment(d.id, f))} />
            </>
          )}
          {d.status === "released" && (
            <>
              <ol>
                <li><button type="button" className="secondary" onClick={() => save("approved")}>Download the approved file</button></li>
                <li>Import it into folder {d.folder} of {d.repository} with the Repository Manager. Choose Replace for {d.mapping}.</li>
                <li>Validate the mapping in Designer, refresh the sessions that use it, and save.</li>
                <li>Export the mapping again and upload that export. This is what confirms the deployment.</li>
              </ol>
              <Upload key="export" label="Export made after the import (XML)" button="Confirm the import" send={(f) => { f.append("kind", "export"); return act(api.addDeploymentResult(d.id, f)); }} />
              <details style={{ marginTop: 12 }}><summary>The import did not work</summary>{box("What happened")}<button type="button" className="secondary" disabled={!text.trim()} onClick={() => act(api.failDeployment(d.id, text))}>Record as failed</button></details>
            </>
          )}
          {d.status === "succeeded" && (
            <>
              {d.execution.status && <><div className="row"><LevelBadge status={d.execution.status} /><span>{d.execution.summary}</span></div><ul>{d.execution.items!.filter((i) => i.kind !== "checked").map((i, n) => <li key={n}>{i.text}</li>)}</ul></>}
              <p className="muted">Upload the log of a run made after the import. The newest one counts.</p>
              <Upload key="run" label="Session log (text)" button="Check this run" send={(f) => { f.append("kind", "run"); return act(api.addDeploymentResult(d.id, f)); }} />
              {d.incident_id && d.execution.status === "passed" && <p>The run passed. You can now resolve <Link href={`/incidents/${d.incident_id}`}>the incident</Link>.</p>}
            </>
          )}
          {(d.status === "awaiting_approval" || d.status === "approved") && (
            <details style={{ marginTop: 12 }}><summary>Cancel this deployment</summary><label className="muted" style={{ fontSize: 13 }}>Reason<input style={{ display: "block", margin: "6px 0" }} value={text} maxLength={2000} onChange={(e) => setText(e.target.value)} /></label><button type="button" className="secondary" disabled={!text.trim()} onClick={() => act(api.cancelDeployment(d.id, text))}>Cancel it</button></details>
          )}
        </div>
      )}

      {plan && !["rejected", "cancelled", "invalidated"].includes(d.status) && (
        <div className="panel">
          <h2>Going back</h2>
          {!plan.available ? <p className="muted">{plan.why}</p> : (
            <>
              <p>Nothing is rolled back by itself. These are the steps:</p>
              <ol>{plan.steps.map((s) => <li key={s} style={{ overflowWrap: "anywhere" }}>{s}</li>)}</ol>
              {may && (
                <div className="row">
                  <button type="button" className="secondary" onClick={() => save("backup")}>Download the backup</button>
                  {(d.status === "succeeded" || d.status === "failed") && !d.rolled_back_by && <details><summary>Ask for a rollback</summary>{box("Why")}<button type="button" disabled={!text.trim()} onClick={() => api.requestDeployment({ rollback_of: d.id, comment: text }).then((x) => { setText(""); router.push(`/deployments/${x.id}`); }).catch((e) => setErr((e as Error).message))}>Ask for approval</button></details>}
                </div>
              )}
            </>
          )}
        </div>
      )}
      <div className="panel" style={{ overflowX: "auto" }}>
        <h2>History</h2>
        <table>
          <thead><tr><th>When</th><th>What</th><th>Who</th></tr></thead>
          <tbody>{d.history.map((h, i) => <tr key={i}><td>{new Date(h.created_at).toLocaleString()}</td><td>{EVENT[h.event] ?? h.event}{typeof h.details.file === "string" && ` (${h.details.file})`}{typeof h.details.reason === "string" && `: ${h.details.reason}`}</td><td>{h.user_email}</td></tr>)}</tbody>
        </table>
      </div>
    </>
  );
}
