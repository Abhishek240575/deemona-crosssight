"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { DeploymentRequest } from "@/components/Deployment";
import { Decision, RepairBadge } from "@/components/Repair";
import { api, Repair, RepairChange } from "@/lib/api";

const FIELD: Record<string, string> = {
  expression: "Expression", default: "Default value", datatype: "Datatype", precision: "Precision", scale: "Scale", property: "Property", group_condition: "Group condition",
  port: "Port put back", link: "Link into this port", transformation: "Transformation put back",
};
const BASIS: Record<string, string> = {
  mapping: "rests on the mapping's own definitions", log: "rests on the log", earlier_version: "comes from another stored version", engineer: "rests on what you entered", general_knowledge: "rests on general knowledge only",
};
const CHECK: Record<string, [string, string]> = { passed: ["passed", "st-resolved"], failed: ["failed", "sev-high"], not_run: ["not run", ""] };

/** The text with the part that differs from `other` marked. */
function Marked({ text, other, color }: { text: string; other: string; color: string }) {
  let a = 0, b = 0;
  const most = Math.min(text.length, other.length);
  while (a < most && text[a] === other[a]) a++;
  while (b < most - a && text[text.length - 1 - b] === other[other.length - 1 - b]) b++;
  return <pre>{text.slice(0, a)}<mark style={{ background: color }}>{text.slice(a, text.length - b)}</mark>{text.slice(text.length - b)}</pre>;
}

function Change({ c }: { c: RepairChange }) {
  return (
    <div className="hyp">
      <b>{c.field === "transformation" ? c.name : `${c.transformation}.${c.name}`}</b> <span className="muted">{FIELD[c.field] ?? c.field}{c.line > 0 && ` · line ${c.line} of the file`}</span>
      <div className="grid-2" style={{ margin: "8px 0" }}>
        <div><div className="muted">Before</div>{c.before ? <Marked text={c.before} other={c.after} color="#fecaca" /> : <pre className="muted">Nothing</pre>}</div>
        <div><div className="muted">After</div>{c.after ? <Marked text={c.after} other={c.before} color="#bbf7d0" /> : <pre className="muted">Removed</pre>}</div>
      </div>
      <p style={{ margin: 0 }}>{c.reason} <span className="muted">This {BASIS[c.basis] ?? c.basis}{c.evidence_ids.length > 0 && ` (${c.evidence_ids.join(", ")})`}.</span></p>
    </div>
  );
}

export default function RepairPage() {
  const { id } = useParams<{ id: string }>();
  const [d, setD] = useState<Repair | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>, gone = false;
    const load = () => api.repair(id).then((r) => {
      if (gone) return;
      setD(r);
      if (r.status === "queued" || r.status === "running") timer = setTimeout(load, 3000);
    }).catch((e) => { if (!gone) setErr((e as Error).message); });
    load();
    return () => { gone = true; clearTimeout(timer); };
  }, [id]);

  if (err) return <div className="banner err">{err}</div>;
  if (!d) return <p className="muted">Loading…</p>;
  const save = (v: NonNullable<Repair["proposed"]>, name: string) => api.downloadMapping(v.id, name).catch((e) => setErr((e as Error).message));
  const working = d.status === "queued" || d.status === "running";
  const startAgain = `/mappings/${d.mapping_id}/versions/${d.original.id}${d.incident_id ? `?incident=${d.incident_id}` : ""}#repair`;

  return (
    <>
      <p><Link href="/repairs">Repair Centre</Link></p>
      <div className="row"><h1 style={{ margin: 0 }}>Repair of {d.mapping}</h1><RepairBadge status={d.status} /></div>
      <p className="muted">
        Started {new Date(d.created_at).toLocaleString()}{d.created_by_email && ` by ${d.created_by_email}`}
        {d.incident_id && <> for <Link href={`/incidents/${d.incident_id}`}>{d.incident_title}</Link></>}
      </p>
      {working && <div className="banner info">The repair is being worked on. With Claude this can take a minute or two. The page updates by itself.</div>}
      {d.status === "proposed" && <div className="banner warn"><b>This is a proposal.</b> Review each change, then see how far it has been checked and add your test results in the <Link href={`/validation/${d.id}`}>Validation Centre</Link>.</div>}
      {d.status === "needs_information" && (
        <div className="banner warn">
          <b>{d.reason}</b>
          <ul>{[...d.decision.needs.map((n) => n.question), ...(d.result.questions ?? [])].map((q, i) => <li key={i}>{q}</li>)}</ul>
          <Link href={startAgain}>Answer and start again</Link>
        </div>
      )}
      {(d.status === "failed" || d.status === "refused") && <div className={`banner ${d.status === "failed" ? "err" : "info"}`}>{d.reason} The original is unchanged. <Link href={startAgain}>Start again</Link></div>}

      {d.changes.length > 0 && (
        <div className="panel">
          <h2>{d.status === "proposed" ? "Proposed changes" : "Changes that were refused"}</h2>
          {d.result.summary && <p>{d.result.summary}</p>}
          {d.changes.map((c, i) => <Change key={i} c={c} />)}
          {d.result.behaviour_change && <p><b>What will come out differently:</b> {d.result.behaviour_change}</p>}
        </div>
      )}
      {d.checks.length > 0 && (
        <div className="panel">
          <h2>Checks made with the repair</h2>
          <p className="muted">Done by CrossSight&apos;s own code, not by Claude.</p>
          <table>
            <thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
            <tbody>{d.checks.map((c, i) => <tr key={i}><td>{c.check}</td><td><span className={`badge ${CHECK[c.status][1]}`}>{CHECK[c.status][0]}</span></td><td>{c.detail}</td></tr>)}</tbody>
          </table>
        </div>
      )}
      <div className="panel">
        <h2>Files</h2>
        <table>
          <thead><tr><th></th><th>Mapping</th><th>SHA-256</th><th></th></tr></thead>
          <tbody>
            {([["Original", d.original, ""], ["Proposed", d.proposed, "_proposed"]] as const).map(([label, v, suffix]) => v && (
              <tr key={label}>
                <td>{label}</td>
                <td><Link href={`/mappings/${d.mapping_id}/versions/${v.id}`}>Open version {v.version_no}</Link></td>
                <td title={v.sha256}><code>{v.sha256.slice(0, 16)}…</code></td>
                <td><button type="button" className="secondary" onClick={() => save(v, `${d.mapping}_v${v.version_no}${suffix}.xml`)}>Download</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {d.proposed && d.proposed.version_no < d.original.version_no && <p>The repaired file is the same, byte for byte, as version {d.proposed.version_no}, which is already stored.</p>}
        {d.proposed && (
          <p>
            <button type="button" className="secondary" onClick={() => api.downloadRepairPackage(d.id, `${d.mapping}_repair_v${d.original.version_no}.zip`).catch((e) => setErr((e as Error).message))}>Download repair package</button>{" "}
            <span className="muted">A ZIP with both files, the changes, the validation report and a SHA-256 for each file.</span>
          </p>
        )}
      </div>
      {d.status === "proposed" && <DeploymentRequest repair={d} />}
      <div className="panel">
        <h2>Why</h2>
        {!d.model && d.status === "proposed" && <p>Every piece came from the mapping, another stored version or your answers, so Claude was not used.</p>}
        <Decision d={d.status === "needs_information" ? { ...d.decision, reason: "" } : d.decision} />
        {d.problem && <p><b>You wrote:</b> {d.problem}</p>}
        {Object.keys(d.facts).length > 0 && <p><b>Values you gave:</b> {Object.entries(d.facts).map(([k, v]) => `${k} = ${v}`).join("; ")}</p>}
        {d.model && <p className="muted">{d.model} · instructions {d.prompt_version} · {((d.input_tokens ?? 0) + (d.output_tokens ?? 0)).toLocaleString()} tokens</p>}
      </div>
    </>
  );
}
