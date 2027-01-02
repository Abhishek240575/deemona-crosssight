"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { api, DesignFinding, MappingDesign, MigrationFinding, RootCauseAnalysis } from "@/lib/api";
import { can } from "@/lib/auth";

export const BASIS_TEXT: Record<string, string> = {
  log: "shown by the log",
  mapping_definition: "shown by the mapping definition",
  general_knowledge: "general knowledge, not in this run",
  informatica_docs: "documented by Informatica",
};

const SEV_BADGE: Record<string, string> = { blocker: "sev-high", change: "sev-medium", check: "", info: "" };

function MigrationRow({ f, onPick }: { f: MigrationFinding; onPick: (id: string) => void }) {
  return (
    <tr>
      <td><b>{f.id}</b> <span className={`badge ${SEV_BADGE[f.severity] ?? ""}`}>{f.severity}</span><div className="muted" style={{ fontSize: 11 }}>{f.area}</div></td>
      <td><code>{f.object}</code><div style={{ fontSize: 12 }}>{f.item}</div></td>
      <td>{f.powercenter && <div><span className="muted">PowerCenter:</span> {f.powercenter}</div>}<div><span className="muted">IDMC:</span> {f.idmc}</div></td>
      <td>
        {f.replacement}
        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
          <span className="badge">{BASIS_TEXT[f.basis] ?? f.basis}</span> <Chips ids={f.evidence_ids} onPick={onPick} />
          {f.reference && <> <a href={f.reference} target="_blank" rel="noreferrer">reference</a></>}
        </div>
        {f.quote && <pre style={{ margin: "4px 0 0", fontSize: 11 }}>{f.quote}</pre>}
      </td>
    </tr>
  );
}

function Chips({ ids, onPick }: { ids: string[]; onPick: (id: string) => void }) {
  return <>{ids.map((id) => <button key={id} type="button" className="chip" onClick={() => onPick(id)}>{id}</button>)}</>;
}

function FindingRow({ f, onPick }: { f: DesignFinding; onPick: (id: string) => void }) {
  return (
    <tr>
      <td><b>{f.id}</b> <span className={`badge ${f.severity === "error" ? "sev-high" : f.severity === "warning" ? "sev-medium" : ""}`}>{f.severity}</span></td>
      <td><code>{f.object}{f.field ? `.${f.field}` : ""}</code><div className="muted" style={{ fontSize: 11 }}>{f.kind.replaceAll("_", " ")}</div></td>
      <td><code>{f.current}</code></td>
      <td>
        {f.recommended}
        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
          {f.reason}{" "}
          <span className="badge">{BASIS_TEXT[f.basis] ?? f.basis}</span>{" "}
          <Chips ids={f.evidence_ids} onPick={onPick} />
          {f.reference && <> <a href={f.reference} target="_blank" rel="noreferrer">Informatica docs</a></>}
        </div>
        {f.quote && <pre style={{ margin: "4px 0 0", fontSize: 11 }}>{f.quote}</pre>}
      </td>
    </tr>
  );
}

/** Deterministic datatype / precision / length checks from the log and the uploaded mapping
 * export, plus the upload control. No Claude call. */
export function MappingDesignPanel({ incidentId, onPick, refreshKey }: { incidentId: string; onPick: (id: string) => void; refreshKey: string }) {
  const { me } = useSession();
  const [d, setD] = useState<MappingDesign | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.mappingDesign(incidentId).then(setD).catch((e) => setErr((e as Error).message));
  }, [incidentId, refreshKey]);
  if (!d) return null;
  const canUpload = can(me, "incidents:create");

  const upload = async () => {
    if (!file) return;
    setBusy(true); setErr(null);
    const form = new FormData();
    form.append("file", file);
    try { setD(await api.uploadMappingDefinition(incidentId, form)); setFile(null); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };

  return (
    <div className="panel">
      <h2>Mapping design and migration checks</h2>
      {d.definition ? (
        <p className="muted" style={{ marginTop: 0 }}>
          Mapping definition: <b>{d.definition.name}</b> ({d.definition.folder}) from {d.definition.filename}: {d.definition.instances} objects,{" "}
          {d.definition.fields} fields, {d.definition.links} links{d.definition.high_precision ? `, high precision ${d.definition.high_precision}` : ""}.
          {d.definition.other_mappings.length > 0 && <> Other mappings in the file: {d.definition.other_mappings.join(", ")}.</>}
          {" "}{d.definition.mapping_id
            ? <><Link href={`/mappings/${d.definition.mapping_id}`}>Stored as version {d.definition.version_no}</Link>{". "}
              <Link href={`/mappings/${d.definition.mapping_id}/versions/${d.definition.version_id}?incident=${incidentId}#repair`}>Repair this mapping</Link></>
            : <>The uploaded file itself is not stored.</>}
          {canUpload && <> <button type="button" className="secondary" style={{ padding: "0 8px" }} onClick={async () => setD(await api.removeMappingDefinition(incidentId))}>Remove</button></>}
        </p>
      ) : (
        <p className="muted" style={{ marginTop: 0 }}>
          Checks below use the log only. Upload the PowerCenter export of the mapping (Repository Manager or Designer, Export Objects, XML)
          to check every field's datatype, precision and length along the mapping, and what will not carry over to IDMC. Re-run the
          analysis afterwards so Claude uses it.
        </p>
      )}
      {canUpload && (
        <div className="row" style={{ gap: 6, marginBottom: 8 }}>
          <input type="file" accept=".xml,text/xml" onChange={(e) => setFile(e.target.files?.[0] ?? null)} style={{ width: "auto" }} />
          <button type="button" disabled={!file || busy} onClick={upload}>{d.definition ? "Replace definition" : "Upload mapping export"}</button>
        </div>
      )}
      {err && <div className="banner err">{err}</div>}
      {d.not_stored && <div className="banner warn">The checks below use this export, but the file was not kept. {d.not_stored}</div>}
      {d.findings.length === 0 ? (
        <p className="muted">No datatype, precision or length problem found{d.definition ? " in the log or the definition" : " in the log"}.</p>
      ) : (
        <table className="timeline">
          <thead><tr><th>Finding</th><th>Field</th><th>Now</th><th>Recommended design</th></tr></thead>
          <tbody>{d.findings.map((f) => <FindingRow key={f.id} f={f} onPick={onPick} />)}</tbody>
        </table>
      )}
      {d.migration.length > 0 && (
        <>
          <h3 style={{ marginTop: 14 }}>PowerCenter to IDMC migration</h3>
          <p className="muted" style={{ marginTop: 0, fontSize: 12 }}>
            {d.migration.filter((f) => f.severity === "blocker").length} blockers, {d.migration.filter((f) => f.severity === "change").length} changes.
            Rules come from Informatica&apos;s PowerCenter to cloud conversion, datatype and function references; confirm against your IDMC release.
          </p>
          <table className="timeline">
            <thead><tr><th>Finding</th><th>Object</th><th>What happens</th><th>Replacement</th></tr></thead>
            <tbody>{d.migration.map((f) => <MigrationRow key={f.id} f={f} onPick={onPick} />)}</tbody>
          </table>
        </>
      )}
    </div>
  );
}

/** Claude's migration changes, shown inside the analysis. */
export function MigrationChanges({ a, onPick }: { a: RootCauseAnalysis; onPick: (id: string) => void }) {
  const m = a.migration;
  if (!m || !m.applies || (!m.changes.length && !m.notes)) return null;
  return (
    <div className="panel">
      <h2>PowerCenter to IDMC changes</h2>
      {m.changes.length > 0 && (
        <table className="timeline">
          <thead><tr><th>Object</th><th>PowerCenter</th><th>IDMC</th><th>Change</th></tr></thead>
          <tbody>
            {m.changes.map((c, i) => (
              <tr key={i}>
                <td><code>{c.object}</code><div style={{ fontSize: 12 }}>{c.item}</div></td>
                <td>{c.powercenter}</td>
                <td>{c.idmc}</td>
                <td>
                  {c.change}
                  <div style={{ fontSize: 12 }}>
                    <span className="badge">{BASIS_TEXT[c.basis] ?? c.basis}</span> <Chips ids={c.evidence_ids} onPick={onPick} />
                    {c.finding_ids.map((f) => <span key={f} className="badge">{f}</span>)}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {m.notes && <p>{m.notes}</p>}
    </div>
  );
}

/** Claude's field-by-field design, shown inside the analysis. */
export function DesignChanges({ a, onPick }: { a: RootCauseAnalysis; onPick: (id: string) => void }) {
  const m = a.mapping_design;
  if (!m || !m.applies || (!m.field_changes.length && !m.notes)) return null;
  return (
    <div className="panel">
      <h2>Recommended mapping design</h2>
      {m.field_changes.length > 0 && (
        <table className="timeline">
          <thead><tr><th>Field</th><th>Now</th><th>Recommended</th><th>Change</th></tr></thead>
          <tbody>
            {m.field_changes.map((c, i) => (
              <tr key={i}>
                <td><code>{c.object}{c.field ? `.${c.field}` : ""}</code></td>
                <td><code>{c.current}</code></td>
                <td><code>{c.recommended}</code></td>
                <td>
                  {c.change}
                  <div style={{ fontSize: 12 }}>
                    <span className="badge">{BASIS_TEXT[c.basis] ?? c.basis}</span> <Chips ids={c.evidence_ids} onPick={onPick} />
                    {c.finding_ids.map((f) => <span key={f} className="badge">{f}</span>)}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {m.notes && <p>{m.notes}</p>}
    </div>
  );
}
