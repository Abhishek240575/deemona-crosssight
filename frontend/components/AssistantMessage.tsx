"use client";

import Link from "next/link";
import { Fragment, useState } from "react";
import { AssistantCitation, AssistantMessage } from "@/lib/api";

const BLOCKS: Record<string, string> = { INC: "this incident", SLA: "SLA and business impact", RUNS: "run history", PATTERN: "error code pattern" };

/** Show the answer as plain text, turning [I1]-style labels into links to the cited incident. */
function AnswerText({ text, citations }: { text: string; citations: AssistantCitation[] }) {
  const byRef = new Map(citations.filter((c) => c.incident_id).map((c) => [c.ref, c]));
  const parts = text.split(/(\[(?:I\d+|INC|SLA|RUNS|PATTERN)\])/g);
  return (
    <div className="as-text">
      {parts.map((p, i) => {
        const m = /^\[(I\d+)\]$/.exec(p);
        const c = m ? byRef.get(m[1]) : undefined;
        const block = /^\[(INC|SLA|RUNS|PATTERN)\]$/.exec(p);
        if (block) return <span key={i} className="chip" title={`From ${BLOCKS[block[1]]}`}>{block[1]}</span>;
        return c ? (
          <Link key={i} href={`/incidents/${c.incident_id}`} className="chip" title={c.title}>{m![1]}</Link>
        ) : (
          <Fragment key={i}>{p}</Fragment>
        );
      })}
    </div>
  );
}

export function Message({ m }: { m: AssistantMessage }) {
  if (m.role === "user") return <div className="as-msg as-user">{m.content}</div>;
  const incidents = m.citations.filter((c) => c.incident_id && !(c.ref in BLOCKS));
  const blocks = Array.from(new Set(m.citations.filter((c) => c.ref in BLOCKS).map((c) => c.ref)));
  const runs = m.run_history;
  const seen = new Set<string>();
  return (
    <div className="as-msg as-bot">
      {m.insufficient_evidence && <div className="banner warn">Your incident records do not answer this question.</div>}
      <AnswerText text={m.content} citations={m.citations} />
      {incidents.length > 0 && (
        <div className="as-cites">
          <div className="note">Evidence</div>
          <ul>
            {incidents.filter((c) => !seen.has(c.ref) && seen.add(c.ref)).map((c) => (
              <li key={c.ref}>
                <span className="chip">{c.ref}</span> <Link href={`/incidents/${c.incident_id}`}>{c.title}</Link>
                {c.claim && <span className="muted"> — {c.claim}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {blocks.length > 0 && <p className="note">Based on {blocks.map((b) => BLOCKS[b]).join(", ")} (CrossSight&apos;s records for this incident).</p>}
      {runs && (runs.last_successful_run ? (
        <p className="note">Last successful run, from {runs.source}: run {runs.last_successful_run.run_id ?? "?"}, ended {runs.last_successful_run.ended_at_utc ?? "?"} (UTC).</p>
      ) : runs.why_unknown ? (
        <p className="note">Last successful run: not known. {runs.why_unknown}</p>
      ) : null)}
      {m.citations.some((c) => c.ref === "STATS") && <p className="note">Counts come from your tenant&apos;s incident statistics.</p>}
      {m.warnings.map((w) => <p key={w} className="note as-warn">⚠ {w}</p>)}
      <div className="row" style={{ gap: 8 }}>
        {m.records_considered !== null && <span className="note">{m.records_considered} incident records were given to the assistant.</span>}
        <CopyButton text={m.content} />
      </div>
    </div>
  );
}


function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className="secondary" style={{ padding: "0 8px", fontSize: 12 }}
      onClick={async () => { try { await navigator.clipboard.writeText(text.replace(/\s?\[(?:I\d+|INC|SLA|RUNS|PATTERN|STATS)\]/g, "")); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* clipboard blocked */ } }}>
      {done ? "Copied" : "Copy text"}
    </button>
  );
}
