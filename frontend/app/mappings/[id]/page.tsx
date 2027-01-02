"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Checks } from "@/components/MappingChecks";
import { api, MappingDetail } from "@/lib/api";

export default function MappingPage() {
  const { id } = useParams<{ id: string }>();
  const [d, setD] = useState<MappingDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.mapping(id).then(setD).catch((e) => setErr((e as Error).message)); }, [id]);

  return (
    <>
      <p><Link href="/mappings">Mappings</Link></p>
      {err && <div className="banner err">{err}</div>}
      {d && (
        <>
          <h1>{d.name}</h1>
          <p className="muted">PowerCenter · folder {d.folder || "not named"} · repository {d.repository || "not named"}</p>
          <div className="panel">
            <h2>Versions</h2>
            <p className="muted">The download is the uploaded file, byte for byte. Its SHA-256 is checked before it is sent.</p>
            <table>
              <thead><tr><th>Version</th><th>Uploaded</th><th>Structure checks</th><th>In the export</th><th>File</th><th></th></tr></thead>
              <tbody>
                {d.versions.map((v) => (
                  <tr key={v.id}>
                    <td><Link href={`/mappings/${d.id}/versions/${v.id}`}>Open version {v.version_no}</Link></td>
                    <td>{new Date(v.created_at).toLocaleString()}<div className="muted">{v.created_by_email}</div></td>
                    <td><Checks v={v} /></td>
                    <td>
                      {v.details.objects} objects, {v.details.links} links
                      <div className="muted">
                        {v.details.marked_valid ? `Marked ${v.details.marked_valid === "YES" ? "valid" : "not valid"} by PowerCenter` : "Validity not stated"}
                        {v.details.exported_at && ` · exported ${v.details.exported_at}`}
                      </div>
                      {v.details.sessions.length > 0 && <div className="muted">Sessions: {v.details.sessions.join(", ")}</div>}
                    </td>
                    <td>{v.filename}<div className="muted" title={v.sha256}>SHA-256 <code>{v.sha256.slice(0, 16)}…</code> · {v.size_bytes.toLocaleString()} bytes</div></td>
                    <td><button type="button" className="secondary" onClick={() => api.downloadMapping(v.id, `${d.name}_v${v.version_no}.xml`).catch((e) => setErr((e as Error).message))}>Download</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="panel">
            <h2>Incidents using this mapping</h2>
            {d.incidents.length === 0 ? <p className="muted">None. Add the export to an incident under Mapping design to link them.</p> : (
              <table>
                <thead><tr><th>Incident</th><th>Status</th><th>Version</th><th>Created</th></tr></thead>
                <tbody>
                  {d.incidents.map((i) => (
                    <tr key={i.id}>
                      <td><Link href={`/incidents/${i.id}`}>{i.title}</Link></td><td>{i.status}</td><td>{i.version_no}</td>
                      <td className="muted">{new Date(i.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      )}
    </>
  );
}
