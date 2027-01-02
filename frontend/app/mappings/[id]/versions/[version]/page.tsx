"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { MappingGraph } from "@/components/MappingGraph";
import { RepairStart } from "@/components/Repair";
import { api, MappingLineage, MappingModel, MappingPort, MappingTransformation } from "@/lib/api";

const SEVERITY: Record<string, string> = { error: "sev-high", warning: "sev-medium", info: "" };
const RULE: Record<string, string> = {
  filter: "Filter condition", join: "Join condition", lookup: "Lookup condition", router_group: "Group condition", update_strategy: "Update strategy",
  transaction_control: "Transaction control", source_filter: "Source filter or join", sql: "SQL",
};
const DEPENDENCY: Record<string, string> = {
  source: "Source", target: "Target", lookup_object: "Lookup table", reusable: "Reusable transformation", mapplet: "Mapplet", session: "Session",
  workflow: "Workflow", connection: "Connection", parameter_file: "Parameter file",
};

const type = (p: MappingPort) => `${p.datatype}${p.precision ? `(${p.precision}${p.scale ? `,${p.scale}` : ""})` : ""}`;
const use = (p: MappingPort) => (p.is_variable ? "variable" : p.is_input && p.is_output ? "in, out" : p.is_input ? "in" : p.is_output ? "out" : "");

function Traced({ title, rows }: { title: string; rows: MappingLineage["upstream"] }) {
  return (
    <div style={{ flex: 1, minWidth: 260 }}>
      <h3>{title}</h3>
      {rows.length === 0 ? <p className="muted">Nothing.</p> : (
        <ul>{rows.map((r) => <li key={`${r.transformation}.${r.port}`}><code>{r.transformation}.{r.port}</code>{!r.certain && <span className="badge" style={{ marginLeft: 6 }}>possible</span>}</li>)}</ul>
      )}
    </div>
  );
}

function Details({ t, port, lineage, onPort }: { t: MappingTransformation; port: string | null; lineage: MappingLineage | null; onPort: (p: string) => void }) {
  return (
    <div className="panel">
      <h2>{t.name}</h2>
      <p className="muted">
        {t.native_type}{t.definition && t.definition !== t.name && ` · uses ${t.definition}`} · line {t.line} of the file
        {!t.defined && " · its definition is not in this export"}
      </p>
      {t.rules.map((r, i) => (
        <div key={i} style={{ marginBottom: 8 }}>
          <b>{RULE[r.kind] ?? r.kind}{r.kind === "router_group" && ` of ${r.group}`}</b> <span className="muted">line {r.line}</span>
          <pre style={{ margin: "2px 0 0", whiteSpace: "pre-wrap" }}>{r.text}</pre>
        </div>
      ))}
      {t.ports.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <p className="muted">Choose a port to see where its value comes from and where it goes.</p>
          <table>
            <thead><tr><th>Port</th><th>Use</th><th>Type</th><th>Expression</th><th>Default</th><th>Line</th></tr></thead>
            <tbody>
              {t.ports.map((p, i) => (
                <tr key={i} style={p.name === port ? { background: "#eff6ff" } : undefined}>
                  <td>
                    <button type="button" className="link" style={{ color: "#1d4ed8", padding: 0 }} aria-pressed={p.name === port} onClick={() => onPort(p.name)}>{p.name}</button>
                    {p.group && <div className="muted">{p.group}</div>}
                  </td>
                  <td>{use(p)}{!p.nullable && <div className="muted">not null</div>}</td>
                  <td>{type(p)}</td>
                  <td><code style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{p.expression !== p.name ? p.expression : ""}</code></td>
                  <td><code>{p.default}</code></td>
                  <td className="muted">{p.line}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {port && lineage && (
        <div className="row" style={{ alignItems: "flex-start", gap: 24, flexWrap: "wrap", marginTop: 12 }}>
          <Traced title={`${port} comes from`} rows={lineage.upstream} />
          <Traced title={`${port} goes to`} rows={lineage.downstream} />
        </div>
      )}
      {Object.keys(t.properties).length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary>Properties ({Object.keys(t.properties).length})</summary>
          <table><tbody>{Object.entries(t.properties).map(([k, v]) => <tr key={k}><td>{k}</td><td><code style={{ overflowWrap: "anywhere" }}>{v}</code></td></tr>)}</tbody></table>
        </details>
      )}
    </div>
  );
}

function Version() {
  const { id, version } = useParams<{ id: string; version: string }>();
  const incident = useSearchParams().get("incident");
  const [d, setD] = useState<MappingModel | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [port, setPort] = useState<string | null>(null);
  const [lineage, setLineage] = useState<MappingLineage | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>, gone = false;
    const load = () => api.mappingModel(version).then((m) => {
      if (gone) return;
      setD(m);
      if (m.status === "pending") timer = setTimeout(load, 5000);
    }).catch((e) => setErr((e as Error).message));
    load();
    return () => { gone = true; clearTimeout(timer); };
  }, [version]);
  useEffect(() => {
    setLineage(null);
    if (!selected || !port) return;
    let gone = false;
    api.mappingLineage(version, selected, port).then((l) => { if (!gone) setLineage(l); }).catch((e) => setErr((e as Error).message));
    return () => { gone = true; };
  }, [version, selected, port]);

  const select = useCallback((name: string, p: string | null = null) => { setSelected(name); setPort(p); }, []);
  const traced = useMemo(
    () => (lineage && selected ? new Set([selected, ...lineage.upstream.map((r) => r.transformation), ...lineage.downstream.map((r) => r.transformation)]) : null),
    [lineage, selected],
  );
  const chosen = d?.transformations.find((t) => t.name === selected);

  return (
    <>
      <p><Link href="/mappings">Mappings</Link> / <Link href={`/mappings/${id}`}>{d?.name ?? "Mapping"}</Link></p>
      {err && <div className="banner err">{err}</div>}
      {!d && !err && <p className="muted">Loading…</p>}
      {d && (
        <>
          <h1>{d.name}, version {d.version.version_no}</h1>
          <p className="muted">PowerCenter · folder {d.folder || "not named"} · {d.transformations.length} transformations, {d.links.length} links{d.status === "ready" && <> · <Link href={`/mappings/${id}/versions/${version}/insights`}>Performance and impact</Link></>}</p>
          {d.version.origin === "proposed" && (
            <div className="banner warn">This version was proposed by <Link href={`/repairs/${d.version.details.repair_id}`}>a repair of version {d.version.details.based_on}</Link>. It is not approved and has not been run.</div>
          )}
          {d.status === "pending" && <div className="banner info">This export is large and is being read in the background. The page updates by itself.</div>}
          {d.status === "failed" && <div className="banner err">This version could not be read: {d.error} The stored original is unaffected.</div>}
          {d.status === "ready" && (
            <>
              <div className="panel">
                <h2>Checks</h2>
                <p className="muted">
                  Read from the export only. They cover structure, expressions, conditions and datatypes. They don&apos;t check SQL, and they don&apos;t show that the mapping runs.
                  {d.version.details.marked_valid && ` PowerCenter marked this mapping ${d.version.details.marked_valid === "YES" ? "valid" : "not valid"} when it was exported.`}
                </p>
                {d.findings.length === 0 ? <p>No problem found.</p> : (
                  <table>
                    <thead><tr><th>Level</th><th>Finding</th><th>Where</th></tr></thead>
                    <tbody>
                      {d.findings.map((f, i) => (
                        <tr key={i}>
                          <td><span className={`badge ${SEVERITY[f.severity]}`}>{f.severity}</span></td>
                          <td>{f.message}</td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            {f.transformation && <button type="button" className="link" style={{ color: "#1d4ed8", padding: 0 }} onClick={() => select(f.transformation)}>{f.transformation}</button>}
                            {f.line > 0 && <div className="muted">line {f.line}</div>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
              <RepairStart versionId={version} incidentId={incident} transformations={d.transformations.filter((t) => t.kind !== "source" && t.kind !== "target").map((t) => t.name)} />
              <div className="panel">
                <h2>Transformation graph</h2>
                <MappingGraph transformations={d.transformations} links={d.links} findings={d.findings} selected={selected} traced={traced} onSelect={select} />
              </div>
              {chosen && <Details t={chosen} port={port} lineage={lineage} onPort={setPort} />}
              <div className="panel">
                <h2>Parameters</h2>
                <p className="muted">Names only. Values are left out on purpose and stay in the stored file.</p>
                {d.parameters.length === 0 ? <p className="muted">None.</p> : (
                  <table>
                    <thead><tr><th>Name</th><th>Kind</th><th>Declared in the mapping</th><th>Used in</th></tr></thead>
                    <tbody>{d.parameters.map((p) => (
                      <tr key={p.name}><td><code>{p.name}</code></td><td>{p.kind}</td>
                        <td>{p.kind !== "mapping" ? "not applicable" : p.declared ? `yes${p.has_default ? ", with a default" : ", no default"}` : "no"}</td>
                        <td style={{ overflowWrap: "anywhere" }}>{p.used_in.join(", ") || "nowhere"}</td></tr>
                    ))}</tbody>
                  </table>
                )}
              </div>
              <div className="panel">
                <h2>Dependencies</h2>
                <p className="muted">What this export shows. Things outside the file, such as other workflows that run the same session, are not known. Choose a name to find other stored mappings that use it.</p>
                <table>
                  <thead><tr><th>Kind</th><th>Name</th><th>Through</th></tr></thead>
                  <tbody>{d.dependencies.map((x, i) => (
                    <tr key={i}><td>{DEPENDENCY[x.kind] ?? x.kind}</td><td><Link href={`/mappings?uses=${encodeURIComponent(x.name)}`}>{x.name}</Link></td><td>{x.via}</td></tr>
                  ))}</tbody>
                </table>
              </div>
              {Object.keys(d.settings).length > 0 && (
                <details className="panel">
                  <summary>Session settings ({Object.keys(d.settings).length})</summary>
                  <table><tbody>{Object.entries(d.settings).map(([k, v]) => <tr key={k}><td>{k}</td><td><code style={{ overflowWrap: "anywhere" }}>{v}</code></td></tr>)}</tbody></table>
                </details>
              )}
              {Object.keys(d.not_modelled).length > 0 && (
                <p className="muted">In the file but not shown here: {Object.entries(d.not_modelled).map(([k, n]) => `${k} (${n})`).join(", ")}.</p>
              )}
            </>
          )}
        </>
      )}
    </>
  );
}

export default function MappingVersionPage() {
  return <Suspense><Version /></Suspense>;
}
