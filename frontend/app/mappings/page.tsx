"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Checks } from "@/components/MappingChecks";
import { useSession } from "@/components/Session";
import { api, MappingList, MappingUpload } from "@/lib/api";
import { can } from "@/lib/auth";

const PAGE = 50;
const mb = (n: number) => (n / 1048576).toFixed(1);

export default function MappingsPage() {
  return <Suspense><Mappings /></Suspense>;
}

function Mappings() {
  const { me } = useSession();
  const [q, setQ] = useState("");
  const uses = useSearchParams().get("uses") ?? "";
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<MappingList | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<MappingUpload | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => {
    api.mappings({ limit: String(PAGE), offset: String(offset), ...(q ? { q } : {}), ...(uses ? { uses } : {}) }).then(setData).catch((e) => setErr((e as Error).message));
  }, [q, uses, offset]);
  useEffect(() => {
    const t = setTimeout(load, q ? 250 : 0);
    return () => clearTimeout(t);
  }, [load, q]);

  const upload = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!file) return;
    const formEl = e.currentTarget;
    setBusy(true); setErr(null); setDone(null);
    const form = new FormData();
    form.append("file", file);
    try { setDone(await api.uploadMapping(form)); setFile(null); formEl.reset(); load(); } catch (x) { setErr((x as Error).message); }
    setBusy(false);
  };

  return (
    <>
      <h1>Mappings</h1>
      <p className="muted">
        PowerCenter mapping exports, kept exactly as uploaded. Each changed export of the same mapping becomes a new version, and stored versions
        can&apos;t be edited or deleted. IDMC mappings are not supported yet.
      </p>
      {can(me, "mappings:upload") && (
        <form className="panel" onSubmit={upload}>
          <h2>Store an export</h2>
          <p className="muted">In Repository Manager or Designer, use Export Objects and choose the XML file. Up to 20 MB. It is not sent to Claude.</p>
          <div className="row" style={{ gap: 6 }}>
            <input type="file" aria-label="Mapping export" accept=".xml,text/xml" onChange={(e) => setFile(e.target.files?.[0] ?? null)} style={{ width: "auto" }} />
            <button type="submit" disabled={!file || busy}>{busy ? "Storing…" : "Store export"}</button>
          </div>
        </form>
      )}
      {err && <div className="banner err">{err}</div>}
      {done && (
        <div className="banner info">
          {done.mappings.map((m) => (
            <div key={m.version_id}>
              <Link href={`/mappings/${m.asset_id}/versions/${m.version_id}`}>{m.name}</Link>: {m.created ? `stored as version ${m.version_no}` : `this file is already stored as version ${m.version_no}`}
            </div>
          ))}
        </div>
      )}
      {data && (
        <div className="panel">
          <input placeholder="Mapping or folder name contains" aria-label="Search mappings" value={q} onChange={(e) => { setOffset(0); setQ(e.target.value); }} style={{ maxWidth: 320 }} />
          <p className="muted">{data.total} mapping{data.total === 1 ? "" : "s"}{uses && <> using <b>{uses}</b> in the latest version (<Link href="/mappings">show all</Link>)</>} · {mb(data.storage_used_bytes)} of {mb(data.storage_limit_bytes)} MB used</p>
          {data.items.length === 0 ? (
            <p className="muted">{q || uses ? "No mapping matches." : "No mapping stored yet. Exports added to an incident also appear here."}</p>
          ) : (
            <table>
              <thead><tr><th>Mapping</th><th>Folder</th><th>Repository</th><th>Versions</th><th>Structure checks</th><th>Latest upload</th></tr></thead>
              <tbody>
                {data.items.map((a) => (
                  <tr key={a.id}>
                    <td><Link href={`/mappings/${a.id}/versions/${a.latest.id}`}>{a.name}</Link></td>
                    <td>{a.folder}</td>
                    <td>{a.repository}</td>
                    <td><Link href={`/mappings/${a.id}`}>{a.versions}</Link></td>
                    <td><Checks v={a.latest} /></td>
                    <td className="muted">{new Date(a.latest.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {data.total > PAGE && (
            <div className="row" style={{ marginTop: 10 }}>
              <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</button>
              <button className="secondary" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Older</button>
            </div>
          )}
        </div>
      )}
    </>
  );
}
