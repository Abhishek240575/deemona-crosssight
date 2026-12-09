"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { int } from "@/components/Period";
import { useSession } from "@/components/Session";
import { api, AssistantCitation, AssistantConversation, AssistantMessage, AssistantUsage } from "@/lib/api";
import { can } from "@/lib/auth";

const EXAMPLES = [
  "Which failures keep coming back, and what fixed them last time?",
  "How did we fix the last unique constraint error?",
  "What is still open on IICS?",
];

/** Show the answer as plain text, turning [I1]-style labels into links to the cited incident. */
function AnswerText({ text, citations }: { text: string; citations: AssistantCitation[] }) {
  const byRef = new Map(citations.filter((c) => c.incident_id).map((c) => [c.ref, c]));
  const parts = text.split(/(\[I\d+\])/g);
  return (
    <div className="as-text">
      {parts.map((p, i) => {
        const m = /^\[(I\d+)\]$/.exec(p);
        const c = m ? byRef.get(m[1]) : undefined;
        return c ? (
          <Link key={i} href={`/incidents/${c.incident_id}`} className="chip" title={c.title}>{m![1]}</Link>
        ) : (
          <Fragment key={i}>{p}</Fragment>
        );
      })}
    </div>
  );
}

function Message({ m }: { m: AssistantMessage }) {
  if (m.role === "user") return <div className="as-msg as-user">{m.content}</div>;
  const incidents = m.citations.filter((c) => c.incident_id);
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
      {m.citations.some((c) => c.ref === "STATS") && <p className="note">Counts come from your tenant&apos;s incident statistics.</p>}
      {m.warnings.map((w) => <p key={w} className="note as-warn">⚠ {w}</p>)}
      {m.records_considered !== null && <p className="note">{m.records_considered} incident records were given to the assistant.</p>}
    </div>
  );
}

function UsageMeter({ u }: { u: AssistantUsage }) {
  const pct = u.monthly_token_limit ? Math.min(100, (u.tokens_used / u.monthly_token_limit) * 100) : 100;
  return (
    <div className="as-usage" title="Tokens used by the AI Assistant this month (UTC), across your organisation">
      <div className="note">This month: {int(u.tokens_used)} of {int(u.monthly_token_limit)} tokens</div>
      <div className="as-bar"><div style={{ width: `${pct}%` }} className={u.exhausted ? "full" : ""} /></div>
    </div>
  );
}

export default function AssistantPage() {
  const { me } = useSession();
  const [convs, setConvs] = useState<AssistantConversation[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [usage, setUsage] = useState<AssistantUsage | null>(null);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const reload = useCallback(async () => {
    try {
      const [c, u] = await Promise.all([api.assistantConversations(), api.assistantUsage()]);
      setConvs(c);
      setUsage(u);
    } catch (e) { setErr((e as Error).message); }
  }, []);
  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [messages, busy]);

  const open = async (id: string | null) => {
    setErr(null);
    setActive(id);
    if (!id) { setMessages([]); return; }
    try { setMessages((await api.assistantConversation(id)).messages); } catch (e) { setErr((e as Error).message); }
  };

  const ask = async (question: string) => {
    const text = question.trim();
    if (!text || busy) return;
    setBusy(true); setErr(null);
    const pending: AssistantMessage = { id: -1, role: "user", content: text, citations: [], warnings: [], insufficient_evidence: false, records_considered: null, created_at: "" };
    setMessages((m) => [...m, pending]);
    setQ("");
    try {
      const r = await api.askAssistant(text, active);
      setMessages((m) => [...m, r.message]);
      setUsage(r.usage);
      if (r.conversation.id !== active) setActive(r.conversation.id);
      setConvs((cs) => [r.conversation, ...cs.filter((c) => c.id !== r.conversation.id)]);
    } catch (e) {
      setMessages((m) => m.filter((x) => x !== pending));
      setQ(text);
      setErr((e as Error).message);
    } finally { setBusy(false); }
  };

  const remove = async (id: string) => {
    try {
      await api.deleteAssistantConversation(id);
      if (active === id) open(null);
      setConvs((cs) => cs.filter((c) => c.id !== id));
    } catch (e) { setErr((e as Error).message); }
  };

  if (me && !can(me, "assistant:use")) return <div className="banner err">Your role does not include the AI Assistant.</div>;

  return (
    <div>
      <h1>AI Assistant</h1>
      <p className="muted">
        Answers come only from your organisation&apos;s incident records, with each statement linked to the incident it is based on.
        The assistant cannot run queries, retries or changes; use Remediation for actions.
      </p>
      <div className="as-layout">
        <aside className="panel as-side">
          <button onClick={() => open(null)} disabled={busy}>New conversation</button>
          {convs.length === 0 ? <p className="note">No conversations yet.</p> : (
            <ul className="as-convs">
              {convs.map((c) => (
                <li key={c.id} className={c.id === active ? "active" : ""}>
                  <button className="as-link" onClick={() => open(c.id)} title={c.title}>{c.title}</button>
                  <button className="as-link as-del" aria-label="Delete conversation" onClick={() => remove(c.id)}>×</button>
                </li>
              ))}
            </ul>
          )}
          <p className="note">Only you can see your conversations.</p>
          {usage && <UsageMeter u={usage} />}
        </aside>

        <section className="panel as-main">
          {messages.length === 0 && !busy && (
            <div className="as-empty">
              <p className="muted">Try a question:</p>
              {EXAMPLES.map((e) => <button key={e} className="secondary" onClick={() => ask(e)}>{e}</button>)}
            </div>
          )}
          {messages.map((m, i) => <Message key={`${m.id}-${i}`} m={m} />)}
          {busy && <div className="as-msg as-bot muted">Reading your incident records…</div>}
          <div ref={end} />
          {err && <div className="banner err">{err}</div>}
          <form className="as-ask" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
            <textarea
              value={q}
              maxLength={2000}
              rows={2}
              placeholder={usage?.exhausted ? "This month's assistant allowance is used up." : "Ask about your incidents…"}
              disabled={busy || usage?.exhausted}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(q); } }}
            />
            <button disabled={busy || !q.trim() || usage?.exhausted}>Ask</button>
          </form>
        </section>
      </div>
    </div>
  );
}
