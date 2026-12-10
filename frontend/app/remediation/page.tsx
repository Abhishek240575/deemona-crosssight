"use client";

import { useCallback, useEffect, useState } from "react";
import { ActionCard } from "@/components/Remediation";
import { useSession } from "@/components/Session";
import { api, label, RemediationAction, RemediationSettings } from "@/lib/api";
import { can } from "@/lib/auth";

const FILTERS: { key: string; label: string; status: string }[] = [
  { key: "pending", label: "Waiting for approval", status: "proposed" },
  { key: "followup", label: "Needs verification or failed", status: "executed,failed,verification_failed" },
  { key: "done", label: "Done", status: "verified,rejected,cancelled" },
  { key: "all", label: "All", status: "" },
];

const CHANNELS = [
  { key: "support", label: "Support team", help: "Used by “Notify the support team”." },
  { key: "escalation", label: "Escalation", help: "Used by “Escalate the incident” (falls back to the support webhook)." },
  { key: "ticket", label: "Ticketing", help: "Optional. Tickets are always numbered in CrossSight (CS-1, CS-2…); with a webhook they are also sent, e.g. to a ServiceNow or Jira inbound webhook." },
] as const;

function Settings() {
  const [s, setS] = useState<RemediationSettings | null>(null);
  const [fmt, setFmt] = useState("generic");
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.remediationSettings().then((r) => { setS(r); setFmt(r.webhook_format); }).catch((e) => setErr((e as Error).message));
  }, []);
  if (!s) return err ? <div className="banner err">{err}</div> : null;

  const save = async (extra: Record<string, string | boolean> = {}) => {
    setMsg(null); setErr(null);
    try {
      const body: Record<string, unknown> = { webhook_format: fmt, ...extra };
      for (const c of CHANNELS) if (urls[c.key]) body[`${c.key}_webhook_url`] = urls[c.key];
      setS(await api.saveRemediationSettings(body));
      setUrls({});
      setMsg("Saved.");
    } catch (e) { setErr((e as Error).message); }
  };

  return (
    <div className="panel">
      <h2>Delivery settings</h2>
      <p className="muted">Where approved actions are sent. Webhook URLs are stored encrypted and never shown again. Only public https endpoints are accepted.</p>
      {msg && <div className="banner info">{msg}</div>}
      {err && <div className="banner err">{err}</div>}
      <label className="note">Message format{" "}
        <select value={fmt} onChange={(e) => setFmt(e.target.value)}>
          <option value="slack">Slack incoming webhook</option>
          <option value="teams">Microsoft Teams workflow webhook</option>
          <option value="generic">Generic JSON</option>
        </select>
      </label>
      <table style={{ marginTop: 8 }}>
        <tbody>
          {CHANNELS.map((c) => {
            const set = s[`${c.key}_webhook_set` as keyof RemediationSettings] as boolean;
            return (
              <tr key={c.key}>
                <td style={{ width: 160 }}><b>{c.label}</b><div className="note">{set ? "configured" : "not set"}</div></td>
                <td>
                  <input type="url" placeholder={set ? "Enter a new URL to replace it" : "https://…"} value={urls[c.key] ?? ""}
                         onChange={(e) => setUrls({ ...urls, [c.key]: e.target.value })} style={{ width: "100%" }} />
                  <div className="note">{c.help}</div>
                </td>
                <td style={{ width: 170 }}>
                  {set && (
                    <div className="row" style={{ gap: 6 }}>
                      <button className="secondary" onClick={async () => {
                        setMsg(null); setErr(null);
                        try { const r = await api.testRemediationWebhook(c.key); if (r.ok) setMsg(`Test message sent to the ${c.label.toLowerCase()} webhook.`); else setErr(r.error); } catch (e) { setErr((e as Error).message); }
                      }}>Test</button>
                      <button className="secondary" onClick={() => save({ [`${c.key}_webhook_url`]: "" })}>Remove</button>
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <button style={{ marginTop: 8 }} onClick={() => save()}>Save</button>
      <h3 style={{ marginTop: 16 }}>Automatic investigations</h3>
      <p className="note">Post what CrossSight found to the support webhook when a log pushed by an ETL server, or a failed IICS run
        found by automatic import, has been investigated: the quoted log line, the root cause with its evidence status, and the first step.</p>
      <label className="row" style={{ gap: 6 }}>
        <input type="checkbox" checked={s.notify_auto_investigations} disabled={!s.support_webhook_set}
               onChange={(e) => save({ notify_auto_investigations: e.target.checked })} />
        Notify the support webhook after each automatic investigation{!s.support_webhook_set && <span className="note"> (set a support webhook first)</span>}
      </label>
      <label className="row" style={{ gap: 6 }}>
        <input type="checkbox" checked={s.notify_repeats} disabled={!s.notify_auto_investigations}
               onChange={(e) => save({ notify_repeats: e.target.checked })} />
        Also notify when the same error repeats within 24 hours (not analysed again)
      </label>
    </div>
  );
}

export default function RemediationPage() {
  const { me } = useSession();
  const [filter, setFilter] = useState("pending");
  const [data, setData] = useState<{ items: RemediationAction[]; counts: Record<string, number> } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => {
    const f = FILTERS.find((x) => x.key === filter)!;
    api.remediationActions(f.status ? { status: f.status } : {}).then(setData).catch((e) => setErr((e as Error).message));
  }, [filter]);
  useEffect(load, [load]);

  const count = (status: string) => status.split(",").filter(Boolean).reduce((n, s) => n + (data?.counts[s] ?? 0), 0);

  return (
    <>
      <h1>Remediation</h1>
      <p className="muted">
        Actions proposed for incidents, their approvals, what ran and whether it worked. Only five kinds of action exist: notify the support
        team, create a ticket, escalate, verify the configuration, and retry a failed IICS task where the IICS API supports it. Nothing runs
        without an approval, a production retry needs a second person, and every step is in the audit log. CrossSight never runs SQL, shell
        commands or configuration changes.
      </p>
      {err && <div className="banner err">{err}</div>}
      <div className="seg" role="group" aria-label="Filter" style={{ marginBottom: 12 }}>
        {FILTERS.map((f) => (
          <button key={f.key} className={f.key === filter ? "on" : ""} onClick={() => setFilter(f.key)}>
            {f.label}{f.status && data ? ` (${count(f.status)})` : ""}
          </button>
        ))}
      </div>
      <div className="panel">
        {data && data.items.length === 0 && <p className="muted">No actions here. Propose one from an incident's Remediation panel.</p>}
        {data?.items.map((a) => <ActionCard key={a.id} a={a} showIncident onChange={() => load()} />)}
        {data && Object.keys(data.counts).length > 0 && (
          <p className="note">All time: {Object.entries(data.counts).map(([k, v]) => `${v} ${label(k)}`).join(" · ")}</p>
        )}
      </div>
      {can(me, "remediation:settings") && <Settings />}
    </>
  );
}
