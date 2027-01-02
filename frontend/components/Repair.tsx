"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { REPAIR_TEXT } from "@/components/Rca";
import { useSession } from "@/components/Session";
import { api, RepairDecision, RepairStatus } from "@/lib/api";
import { can } from "@/lib/auth";

const STATUS: Record<RepairStatus, [string, string]> = {
  queued: ["waiting", "st-analyzing"], running: ["being worked on", "st-analyzing"], needs_information: ["needs an answer", "sev-medium"],
  proposed: ["proposed, not approved", "rm-proposed"], refused: ["no change made", ""], failed: ["failed", "st-analysis_failed"],
};

export function RepairBadge({ status }: { status: RepairStatus }) {
  return <span className={`badge ${STATUS[status][1]}`}>{STATUS[status][0]}</span>;
}

const PART = { port: "Port", link: "Link into", transformation: "Transformation" };

/** What was found, and why a repair fits or doesn't. */
export function Decision({ d }: { d: RepairDecision }) {
  return (
    <>
      <p><b>{REPAIR_TEXT[d.repair_type] ?? d.repair_type}.</b> {d.reason}</p>
      {(d.parts ?? []).length > 0 && (
        <>
          <h3>{d.status === "ready" ? "Will be put right from what is known" : "Known so far"}</h3>
          <ul>{d.parts!.map((p, i) => <li key={i}><b>{PART[p.kind]} {p.kind === "transformation" ? p.name : `${p.transformation}.${p.name}`}:</b> {p.before && <><code>{p.before}</code> to </>}<code>{p.after || "removed"}</code>. <span className="muted">{p.reason}</span></li>)}</ul>
        </>
      )}
      {d.faults.length > 0 && (<><h3>Can be corrected</h3><ul>{d.faults.map((f) => <li key={f.id}>{f.message} {f.line > 0 && <span className="muted">line {f.line}</span>}</li>)}</ul></>)}
      {d.left_out.length > 0 && (
        <><h3>{d.status === "needs_information" ? "What was found" : "Also found, but not something CrossSight can correct"}</h3><ul>{d.left_out.map((f, i) => <li key={i}>{f.message} {f.line > 0 && <span className="muted">line {f.line}</span>}</li>)}</ul></>
      )}
      {d.checklist.length > 0 && (<><h3>What to do instead</h3><ul>{d.checklist.map((c, i) => <li key={i}>{c}</li>)}</ul></>)}
    </>
  );
}

/** Choose what to repair, see the decision (free), then ask for a proposal (at most two Claude calls). */
export function RepairStart({ versionId, incidentId, transformations }: { versionId: string; incidentId: string | null; transformations: string[] }) {
  const { me } = useSession();
  const router = useRouter();
  const [transformation, setTransformation] = useState("");
  const [problem, setProblem] = useState("");
  const [facts, setFacts] = useState<Record<string, string>>({});
  const [d, setD] = useState<RepairDecision | null>(null);
  const [asked, setAsked] = useState<RepairDecision["needs"]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const body = { version_id: versionId, incident_id: incidentId, transformation, problem, facts };
  const key = JSON.stringify(body);

  useEffect(() => {
    let gone = false;
    const timer = setTimeout(() => {
      api.repairRecommendation(JSON.parse(key)).then((x) => {
        if (gone) return;
        setD(x); setErr(null);
        // Keep a question on screen once its answer is typed.
        setAsked((old) => [...old.map((o) => x.needs.find((n) => n.name === o.name) ?? o), ...x.needs.filter((n) => n.name !== "transformation" && n.name !== "export" && !old.some((o) => o.name === n.name))]);
      }).catch((e) => { if (!gone) setErr((e as Error).message); });
    }, 300);
    return () => { gone = true; clearTimeout(timer); };
  }, [key]);

  useEffect(() => { if (window.location.hash === "#repair") document.getElementById("repair")?.scrollIntoView(); }, []);

  const start = async () => {
    setBusy(true); setErr(null);
    try { router.push(`/repairs/${(await api.startRepair(body)).id}`); } catch (e) { setErr((e as Error).message); setBusy(false); }
  };

  return (
    <div className="panel" id="repair">
      <h2>Repair</h2>
      <p className="muted">
        CrossSight can propose small changes to expressions and conditions, and put back missing ports, links and transformations. It makes a new file for you to review; the original stays as it is, and nothing is sent to PowerCenter.
        {incidentId && <> This repair is for <Link href={`/incidents/${incidentId}`}>an incident</Link>.</>}
      </p>
      <div className="form-grid">
        <label>Where
          <select value={transformation} onChange={(e) => setTransformation(e.target.value)}>
            <option value="">{incidentId ? "Where the log says" : "Every fault found"}</option>
            {transformations.map((t) => <option key={t}>{t}</option>)}
          </select>
        </label>
        {asked.map((n) => (
          <label key={n.name} style={n.question.length > 120 ? { gridColumn: "1 / -1" } : undefined}>{n.question}
            <input value={facts[n.name] ?? ""} maxLength={500} onChange={(e) => setFacts({ ...facts, [n.name]: e.target.value })} />
          </label>
        ))}
      </div>
      <label style={{ display: "block", margin: "10px 0", fontSize: 13 }} className="muted">What is wrong, if the checks don&apos;t show it (optional)
        <textarea value={problem} maxLength={2000} rows={2} style={{ width: "100%" }} onChange={(e) => setProblem(e.target.value)} />
      </label>
      {d && <Decision d={d} />}
      {d?.needs.some((n) => n.name === "transformation") && <p>Choose the transformation above.</p>}
      {d?.needs.filter((n) => n.name === "export").map((n) => <p key={n.name}>{n.question} <Link href="/mappings">Upload an export</Link></p>)}
      {err && <div className="banner err">{err}</div>}
      {can(me, "mappings:repair")
        ? <button type="button" disabled={busy || d?.status !== "ready"} onClick={start}>{busy ? "Starting…" : d?.use_claude === false ? "Make the repaired file" : "Propose a repair with Claude"}</button>
        : <p className="muted">Your role can read repairs but not start one.</p>}
    </div>
  );
}
