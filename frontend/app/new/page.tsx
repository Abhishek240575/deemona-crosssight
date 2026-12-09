"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";

export default function NewIncidentPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"upload" | "paste">("upload");
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState("");
  const [platform, setPlatform] = useState("auto");
  const [workflow, setWorkflow] = useState("");
  const [session, setSession] = useState("");
  const [folder, setFolder] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      let incident;
      if (mode === "upload") {
        if (!file) throw new Error("Choose a log file first.");
        const form = new FormData();
        form.append("file", file);
        form.append("platform", platform);
        if (workflow) form.append("workflow", workflow);
        if (session) form.append("session", session);
        if (folder) form.append("folder", folder);
        incident = await api.upload(form);
      } else {
        if (!text.trim()) throw new Error("Paste some log text first.");
        incident = await api.paste({
          text,
          platform: platform === "auto" ? undefined : platform,
          workflow: workflow || undefined,
          session: session || undefined,
          folder: folder || undefined,
        });
      }
      router.push(`/incidents/${incident.id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Investigate a log</h1>
      <p className="muted">
        Upload a PowerCenter session or workflow log (text, or exported from the Log Viewer) or an IICS / IDMC session log.
        CrossSight parses it, picks the primary error, looks for similar past incidents and asks Claude for a root-cause analysis.
        To pull failed IICS jobs directly, use <a href="/connectors">IICS connectors</a>.
      </p>
      <form className="panel" onSubmit={submit}>
        <div className="row" style={{ marginBottom: 12 }}>
          <label><input type="radio" checked={mode === "upload"} onChange={() => setMode("upload")} /> Upload file</label>
          <label><input type="radio" checked={mode === "paste"} onChange={() => setMode("paste")} /> Paste text</label>
        </div>
        {mode === "upload" ? (
          <input type="file" accept=".log,.txt,.out,text/plain" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        ) : (
          <textarea rows={14} value={text} onChange={(e) => setText(e.target.value)} placeholder="Paste log lines or an error message" />
        )}
        <div className="row" style={{ marginTop: 12 }}>
          <label>Platform{" "}
            <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
              <option value="auto">Detect automatically</option>
              <option value="powercenter">PowerCenter</option>
              <option value="iics">IICS / IDMC</option>
            </select>
          </label>
          <input placeholder="Folder (optional)" value={folder} onChange={(e) => setFolder(e.target.value)} />
          <input placeholder="Workflow (optional)" value={workflow} onChange={(e) => setWorkflow(e.target.value)} />
          <input placeholder="Session / task (optional)" value={session} onChange={(e) => setSession(e.target.value)} />
        </div>
        {error && <div className="banner err" style={{ marginTop: 12 }}>{error}</div>}
        <div style={{ marginTop: 12 }}>
          <button type="submit" disabled={busy}>{busy ? "Parsing..." : "Investigate"}</button>
        </div>
      </form>
    </>
  );
}
