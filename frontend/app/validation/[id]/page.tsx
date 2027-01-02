"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { LevelBadge, LEVELS, StateBadge } from "@/components/Validation";
import { api, MappingTransformation, RegressionCase, Repair, ValidationLevel, ValidationReport } from "@/lib/api";
import { can } from "@/lib/auth";

const KIND: Record<string, string> = { problem: "Problems", not_checked: "Could not be checked", known: "Already in the original", checked: "What was looked at" };

function Level({ x }: { x: ValidationLevel }) {
  return (
    <div className="hyp">
      <div className="row"><b>{x.title}</b><LevelBadge status={x.status} />{x.at && <span className="muted">{new Date(x.at).toLocaleString()}{x.by && ` by ${x.by}`}</span>}</div>
      <p style={{ margin: "6px 0" }}>{x.summary}</p>
      {x.evidence && <p className="muted" style={{ margin: "6px 0" }}>Evidence: {x.evidence}, from {x.environment}, SHA-256 <code title={x.evidence_sha256 ?? ""}>{x.evidence_sha256?.slice(0, 16)}…</code></p>}
      {Object.entries(KIND).map(([k, title]) => {
        const items = x.items.filter((i) => i.kind === k);
        return items.length > 0 && (
          <details key={k} open={k === "problem" || k === "not_checked"}>
            <summary>{title} ({items.length})</summary>
            <ul>{items.map((i, n) => <li key={n} style={{ overflowWrap: "anywhere" }}>{i.text}</li>)}</ul>
          </details>
        );
      })}
    </div>
  );
}

/** Upload what PowerCenter gave back. */
function Evidence({ id, kind, disabled, done }: { id: string; kind: "import" | "run"; disabled: boolean; done: (r: ValidationReport) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [environment, setEnvironment] = useState("");
  const [zone, setZone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [sure, setSure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const send = async () => {
    setBusy(true); setErr(null);
    const form = new FormData();
    form.append("file", file!); form.append("kind", kind); form.append("environment", environment); form.append("not_production", String(sure)); form.append("time_zone", zone);
    try { done(await api.addTestEvidence(id, form)); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  return (
    <div className="hyp">
      <b>{kind === "import" ? "1. Export made after the import" : "2. Session log of the test run"}</b>
      <p className="muted" style={{ margin: "6px 0" }}>
        {kind === "import" ? "Import the proposed file into a folder outside production, validate the mapping in Designer, then export it again and upload that export."
          : disabled ? "Record a successful import first." : "Run the session outside production and upload its complete log."}
      </p>
      <div className="form-grid">
        <label>{kind === "import" ? "PowerCenter export (XML)" : "Session log (text)"}<input type="file" disabled={disabled} accept={kind === "import" ? ".xml" : undefined} onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label>Where it was done<input value={environment} disabled={disabled} maxLength={200} placeholder="Repository and folder" onChange={(e) => setEnvironment(e.target.value)} /></label>
        <label>Time zone of the PowerCenter server<input value={zone} disabled={disabled} maxLength={60} onChange={(e) => setZone(e.target.value)} /></label>
      </div>
      <label style={{ display: "block", margin: "10px 0" }}><input type="checkbox" checked={sure} disabled={disabled} onChange={(e) => setSure(e.target.checked)} /> This was not production{kind === "run" && ", and the run used the proposed file"}</label>
      {err && <div className="banner err">{err}</div>}
      <button type="button" disabled={disabled || busy || !file || !environment.trim() || !sure} onClick={send}>{busy ? "Checking…" : kind === "import" ? "Check this export" : "Check this log"}</button>
    </div>
  );
}

function Cases({ repair, may, changed }: { repair: Repair; may: boolean; changed: () => void }) {
  const [cases, setCases] = useState<RegressionCase[]>([]);
  const [ts, setTs] = useState<MappingTransformation[]>([]);
  const [t, setT] = useState("");
  const [port, setPort] = useState("");
  const [name, setName] = useState("");
  const [inputs, setInputs] = useState<Record<string, string | null>>({});
  const [kind, setKind] = useState<RegressionCase["expected_kind"]>("value");
  const [expected, setExpected] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const asset = repair.mapping_id, version = repair.proposed!.id;
  useEffect(() => {
    api.regressionCases(asset).then(setCases).catch((e) => setErr((e as Error).message));
    api.mappingModel(version).then((m) => setTs(m.transformations.filter((x) => x.kind === "expression"))).catch(() => undefined);
  }, [asset, version]);
  const ports = ts.find((x) => x.name === t)?.ports ?? [];
  const act = async (what: Promise<unknown>) => {
    setErr(null);
    try { await what; setCases(await api.regressionCases(asset)); setName(""); setExpected(""); changed(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="panel" style={{ overflowX: "auto" }}>
      <h2>Regression cases</h2>
      <p className="muted">Say what a port has to give for some input values. The cases stay with this mapping and every later repair is checked against them. CrossSight works the expression out itself, for the functions it knows; this is not a PowerCenter run.</p>
      {cases.length > 0 && (
        <table>
          <thead><tr><th>Case</th><th>Port</th><th>Inputs</th><th>Has to give</th><th></th></tr></thead>
          <tbody>{cases.map((c) => (
            <tr key={c.id}>
              <td>{c.name}</td><td>{c.transformation}.{c.port}</td>
              <td>{Object.entries(c.inputs).map(([k, v]) => `${k} = ${v ?? "NULL"}`).join("; ")}</td>
              <td>{c.expected_kind === "value" ? <code>{c.expected}</code> : c.expected_kind === "null" ? "NULL" : "a row error"}</td>
              <td>{may && <button type="button" className="secondary" aria-label={`Remove case ${c.name}`} onClick={() => act(api.removeRegressionCase(asset, c.id))}>Remove</button>}</td>
            </tr>))}
          </tbody>
        </table>
      )}
      {may && ts.length > 0 && (
        <details>
          <summary>Add a case</summary>
          <div className="form-grid" style={{ marginTop: 10 }}>
            <label>Name<input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} /></label>
            <label>Expression transformation
              <select value={t} onChange={(e) => { setT(e.target.value); setPort(""); setInputs({}); }}><option value="">Choose</option>{ts.map((x) => <option key={x.name}>{x.name}</option>)}</select>
            </label>
            <label>Port to check
              <select value={port} onChange={(e) => setPort(e.target.value)}><option value="">Choose</option>{ports.filter((p) => !p.is_input && p.expression).map((p) => <option key={p.name}>{p.name}</option>)}</select>
            </label>
          </div>
          {t && port && (
            <>
              <h3>Input values</h3>
              <p className="muted">Fill in the ports this one depends on. An empty field is not used. Don&apos;t enter customer data.</p>
              <div className="form-grid">
                {ports.filter((p) => p.is_input).map((p) => (
                  <div key={p.name}>
                    <label>{p.name} ({p.datatype})<input value={inputs[p.name] ?? ""} disabled={inputs[p.name] === null} onChange={(e) => { const next = { ...inputs, [p.name]: e.target.value }; if (!e.target.value) delete next[p.name]; setInputs(next); }} /></label>
                    <label style={{ display: "block" }}><input type="checkbox" checked={inputs[p.name] === null} onChange={(e) => { const next = { ...inputs, [p.name]: null }; if (!e.target.checked) delete next[p.name]; setInputs(next); }} /> NULL</label>
                  </div>
                ))}
              </div>
              <h3>{port} has to give</h3>
              <div className="inline-form">
                <select aria-label="Kind of result" value={kind} onChange={(e) => setKind(e.target.value as RegressionCase["expected_kind"])}><option value="value">this value</option><option value="null">NULL</option><option value="error">a row error</option></select>
                {kind === "value" && <input aria-label="Expected value" value={expected} placeholder="Dates as 2026-12-31 23:59:00" onChange={(e) => setExpected(e.target.value)} />}
                <button type="button" disabled={!name.trim()} onClick={() => act(api.addRegressionCase(asset, { name: name.trim(), transformation: t, port, inputs, expected_kind: kind, expected: kind === "value" ? expected : null }))}>Add and check</button>
              </div>
            </>
          )}
        </details>
      )}
      {err && <div className="banner err">{err}</div>}
    </div>
  );
}

export default function ValidationDetail() {
  const { id } = useParams<{ id: string }>();
  const { me } = useSession();
  const [r, setR] = useState<Repair | null>(null);
  const [v, setV] = useState<ValidationReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    Promise.all([api.repair(id), api.validation(id)]).then(([a, b]) => { setR(a); setV(b); }).catch((e) => setErr((e as Error).message));
  }, [id]);
  if (!r || !v) return err ? <div className="banner err">{err}</div> : <p className="muted">Loading…</p>;
  const may = can(me, "mappings:repair");
  const run = async () => {
    setBusy(true); setErr(null);
    try { setV(await api.validateRepair(id)); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  const levels = LEVELS.map(([k]) => v.levels.find((x) => x.level === k)!);
  const color = { failed: "err", validated: "info" }[v.state as string] ?? "warn";

  return (
    <>
      <p><Link href="/validation">Validation Centre</Link></p>
      <div className="row"><h1 style={{ margin: 0 }}>Validation of {r.mapping}</h1><StateBadge state={v.state} /></div>
      <p className="muted"><Link href={`/repairs/${r.id}`}>The repair and its changes</Link> · made from version {r.original.version_no}{r.proposed && `, proposed as version ${r.proposed.version_no}`}</p>
      {err && <div className="banner err">{err}</div>}
      {!r.proposed ? <div className="banner info">This repair has no proposed file, so there is nothing to validate.</div> : (
        <>
          <div className={`banner ${color}`}><b>{v.summary}</b> {v.state === "validated" && <>Deploying it still <Link href={`/repairs/${r.id}`}>needs approval</Link>.</>}</div>
          <div className="panel">
            <div className="row"><h2 style={{ margin: 0 }}>Results</h2>{may && <button type="button" className="secondary" disabled={busy} onClick={run}>{busy ? "Checking…" : "Run CrossSight's checks again"}</button>}</div>
            <p className="muted">Structure, expressions, metadata and regression are checked by CrossSight&apos;s own code. The import and the test run are only judged from files you bring back from PowerCenter.</p>
            {levels.map((x) => <Level key={x.level} x={x} />)}
          </div>
          {may && (
            <div className="panel">
              <h2>Add evidence from PowerCenter</h2>
              <p className="muted">CrossSight has no connection to PowerCenter. Download the proposed file from <Link href={`/repairs/${r.id}`}>the repair</Link>, and bring back what PowerCenter produced.</p>
              <Evidence id={id} kind="import" disabled={false} done={setV} />
              <Evidence id={id} kind="run" disabled={v.levels.find((x) => x.level === "V4")?.status !== "passed"} done={setV} />
            </div>
          )}
          <Cases repair={r} may={may} changed={run} />
          {v.history.length > 0 && (
            <div className="panel" style={{ overflowX: "auto" }}>
              <h2>Evidence added</h2>
              <table>
                <thead><tr><th>When</th><th>What</th><th>Where</th><th>File</th></tr></thead>
                <tbody>{v.history.map((h, i) => <tr key={i}><td>{new Date(h.at).toLocaleString()}<div className="muted">{h.by}</div></td><td>{h.kind === "import" ? "Import" : "Test run"}</td><td>{h.environment}</td><td>{h.filename}</td></tr>)}</tbody>
              </table>
            </div>
          )}
        </>
      )}
    </>
  );
}
