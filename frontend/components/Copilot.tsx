"use client";

import { useEffect, useRef, useState } from "react";
import { Message } from "@/components/AssistantMessage";
import { useSession } from "@/components/Session";
import { api, AssistantConversation, AssistantMessage } from "@/lib/api";
import { can } from "@/lib/auth";

const SUGGESTED = [
  "Why did this job fail?",
  "Show me similar failures.",
  "What was the last successful run?",
  "Generate a ticket update for the business team.",
];

/** Incident Copilot: a conversation about this incident only. Each question is one Claude call on
 * the AI Assistant's monthly allowance; answers cite this incident's own records. */
export function CopilotPanel({ incidentId }: { incidentId: string }) {
  const { me } = useSession();
  const [convs, setConvs] = useState<AssistantConversation[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const allowed = can(me, "assistant:use");

  useEffect(() => {
    if (!allowed) return;
    api.copilotConversations(incidentId).then((cs) => {
      setConvs(cs);
      if (cs[0]) {
        setActive(cs[0].id);
        api.assistantConversation(cs[0].id).then((c) => setMessages(c.messages)).catch(() => undefined);
      }
    }).catch((e) => setErr((e as Error).message));
  }, [incidentId, allowed]);

  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [messages.length]);

  if (!allowed) return null;

  const send = async (question: string) => {
    if (!question.trim() || busy) return;
    setBusy(true);
    setErr(null);
    setMessages((m) => [...m, { id: -Date.now(), role: "user", content: question, citations: [], warnings: [], insufficient_evidence: false, records_considered: null, created_at: new Date().toISOString() }]);
    setQ("");
    try {
      const r = await api.askAssistant(question, active, active ? null : incidentId);
      if (!active) setConvs((c) => [r.conversation, ...c]);
      setActive(r.conversation.id);
      setMessages((m) => [...m, r.message]);
    } catch (e) {
      setErr((e as Error).message);
      setMessages((m) => m.slice(0, -1));
      setQ(question);
    }
    setBusy(false);
  };

  return (
    <div className="panel copilot">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>Incident Copilot</h2>
        <div className="row" style={{ gap: 6 }}>
          {convs.length > 1 && (
            <select value={active ?? ""} aria-label="Conversation" onChange={async (e) => {
              setActive(e.target.value);
              setMessages((await api.assistantConversation(e.target.value)).messages);
            }}>
              {convs.map((c) => <option key={c.id} value={c.id}>{new Date(c.updated_at).toLocaleString()}</option>)}
            </select>
          )}
          {active && <button type="button" className="secondary" onClick={() => { setActive(null); setMessages([]); }}>New conversation</button>}
        </div>
      </div>
      <p className="note">Ask about this incident. Answers use only its log evidence, investigation, SLA, run history and similar past incidents, and cite them. Each question uses your organisation&apos;s AI Assistant allowance.</p>
      <div className="copilot-msgs">
        {messages.map((m) => <Message key={m.id} m={m} />)}
        {busy && <div className="note">Thinking...</div>}
        <div ref={end} />
      </div>
      <div className="row" style={{ gap: 6, flexWrap: "wrap", margin: "8px 0" }}>
        {SUGGESTED.map((s) => <button key={s} type="button" className="secondary" disabled={busy} onClick={() => send(s)} style={{ fontSize: 12 }}>{s}</button>)}
      </div>
      {err && <div className="banner err">{err}</div>}
      <form onSubmit={(e) => { e.preventDefault(); send(q); }} className="row" style={{ gap: 6 }}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask a follow-up question" style={{ flex: 1 }} maxLength={2000} aria-label="Question" />
        <button type="submit" disabled={busy || !q.trim()}>Ask</button>
      </form>
    </div>
  );
}
