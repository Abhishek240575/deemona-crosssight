"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { fmtMinutes, int, PeriodPicker } from "@/components/Period";
import { useSession } from "@/components/Session";
import { api, browserTimeZone, Criticality, EscalationRule, label, SlaPolicy, SlaPolicyIn, SlaSummary } from "@/lib/api";
import { can } from "@/lib/auth";

const CRITICALITIES: Criticality[] = ["critical", "high", "medium", "low"];
const TRIGGER_LABEL: Record<EscalationRule["trigger"], string> = {
  minutes_after_failure: "minutes after the failure",
  minutes_before_deadline: "minutes before the deadline",
  on_breach: "when the SLA is breached",
};

const blank = (): SlaPolicyIn => ({
  platform: "powercenter",
  pipeline_name: "",
  criticality: "high",
  timezone: browserTimeZone(),
  window_start: "",
  window_end: "",
  deadline: "06:00",
  at_risk_minutes: 60,
  business_owner: "",
  business_owner_email: "",
  business_service: "",
  escalation_rules: [],
  enabled: true,
});

const when = (s: string | null) => (s ? new Date(s).toLocaleString() : "—");

function SlaBadge({ status }: { status: string | null }) {
  if (!status) return <span className="muted">no SLA</span>;
  return <span className={`badge sla-${status}`}>{label(status)}</span>;
}

function Tile({ k, v, s }: { k: string; v: React.ReactNode; s?: React.ReactNode }) {
  return (
    <div className="tile">
      <div className="k">{k}</div>
      <div className="v">{v}</div>
      {s && <div className="s">{s}</div>}
    </div>
  );
}

function PolicyForm({
  initial,
  pipelines,
  onSaved,
  onCancel,
}: {
  initial: SlaPolicyIn & { id?: string };
  pipelines: { name: string; platform: string }[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [f, setF] = useState<SlaPolicyIn>({ ...initial, window_start: initial.window_start ?? "", window_end: initial.window_end ?? "", business_owner_email: initial.business_owner_email ?? "" });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof SlaPolicyIn>(k: K, v: SlaPolicyIn[K]) => setF((x) => ({ ...x, [k]: v }));
  const setRule = (i: number, r: Partial<EscalationRule>) =>
    set("escalation_rules", f.escalation_rules.map((x, n) => (n === i ? { ...x, ...r } : x)));

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    const body: SlaPolicyIn = {
      ...f,
      window_start: f.window_start || null,
      window_end: f.window_end || null,
      business_owner_email: f.business_owner_email || null,
    };
    try {
      if (initial.id) await api.updateSlaPolicy(initial.id, body);
      else await api.createSlaPolicy(body);
      onSaved();
    } catch (x) {
      setErr((x as Error).message);
    }
    setBusy(false);
  };

  return (
    <form className="panel" style={{ borderColor: "var(--accent)" }} onSubmit={save}>
      <h2>{initial.id ? `Edit SLA: ${initial.pipeline_name}` : "Add an SLA"}</h2>
      {err && <div className="banner err">{err}</div>}
      <div className="form-grid">
        <label>Platform
          <select value={f.platform} onChange={(e) => set("platform", e.target.value as SlaPolicyIn["platform"])} disabled={!!initial.id}>
            <option value="powercenter">PowerCenter</option>
            <option value="iics">IICS / IDMC</option>
          </select>
        </label>
        <label>Pipeline (workflow, or session / task when there is no workflow)
          <input list="sla-pipelines" required value={f.pipeline_name} onChange={(e) => set("pipeline_name", e.target.value)} disabled={!!initial.id} />
          <datalist id="sla-pipelines">
            {pipelines.filter((p) => p.platform === f.platform).map((p) => <option key={p.name} value={p.name} />)}
          </datalist>
        </label>
        <label>Criticality
          <select value={f.criticality} onChange={(e) => set("criticality", e.target.value as Criticality)}>
            {CRITICALITIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label>Time zone (IANA)
          <input required value={f.timezone} onChange={(e) => set("timezone", e.target.value)} placeholder="Asia/Kolkata" />
        </label>
        <label>Expected window start
          <input type="time" value={f.window_start ?? ""} onChange={(e) => set("window_start", e.target.value)} />
        </label>
        <label>Expected window end
          <input type="time" value={f.window_end ?? ""} onChange={(e) => set("window_end", e.target.value)} />
        </label>
        <label>SLA deadline (data available by)
          <input type="time" required value={f.deadline} onChange={(e) => set("deadline", e.target.value)} />
        </label>
        <label>At risk when the deadline is within (minutes)
          <input type="number" min={0} max={1440} value={f.at_risk_minutes} onChange={(e) => set("at_risk_minutes", Number(e.target.value))} />
        </label>
        <label>Business owner
          <input value={f.business_owner} onChange={(e) => set("business_owner", e.target.value)} placeholder="Finance Operations" />
        </label>
        <label>Business owner email
          <input type="email" value={f.business_owner_email ?? ""} onChange={(e) => set("business_owner_email", e.target.value)} />
        </label>
        <label style={{ gridColumn: "1 / -1" }}>What depends on this data
          <input value={f.business_service} onChange={(e) => set("business_service", e.target.value)} placeholder="Daily revenue dashboard used by the CFO office at 08:00" />
        </label>
      </div>

      <h3>Escalation rules</h3>
      <p className="note">CrossSight shows which escalations are due for each open incident. It does not send anything itself.</p>
      {f.escalation_rules.map((r, i) => (
        <div key={i} className="inline-form" style={{ marginBottom: 6 }}>
          <span className="muted">Level {i + 1}: notify</span>
          <input required value={r.notify} onChange={(e) => setRule(i, { notify: e.target.value })} placeholder="ETL on-call" />
          {r.trigger !== "on_breach" && (
            <input type="number" min={0} style={{ width: 80 }} value={r.minutes} onChange={(e) => setRule(i, { minutes: Number(e.target.value) })} />
          )}
          <select value={r.trigger} onChange={(e) => setRule(i, { trigger: e.target.value as EscalationRule["trigger"] })}>
            {Object.entries(TRIGGER_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <button type="button" className="secondary" onClick={() => set("escalation_rules", f.escalation_rules.filter((_, n) => n !== i))}>Remove</button>
        </div>
      ))}
      <button type="button" className="secondary" onClick={() => set("escalation_rules", [...f.escalation_rules, { trigger: "minutes_after_failure", minutes: 30, notify: "" }])}>
        Add escalation level
      </button>

      <div className="row" style={{ marginTop: 12 }}>
        <label className="row" style={{ gap: 6 }}>
          <input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /> Enabled
        </label>
        <button type="submit" disabled={busy}>{initial.id ? "Save" : "Add SLA"}</button>
        <button type="button" className="secondary" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

export default function SlaPage() {
  const { me } = useSession();
  const manage = can(me, "sla:manage");
  const [days, setDays] = useState(30);
  const [data, setData] = useState<SlaSummary | null>(null);
  const [policies, setPolicies] = useState<SlaPolicy[]>([]);
  const [pipelines, setPipelines] = useState<{ name: string; platform: string }[]>([]);
  const [editing, setEditing] = useState<(SlaPolicyIn & { id?: string }) | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => {
    setErr(null);
    api.slaSummary(days).then(setData).catch((e) => setErr((e as Error).message));
    api.slaPolicies().then(setPolicies).catch((e) => setErr((e as Error).message));
  }, [days]);
  useEffect(load, [load]);
  useEffect(() => {
    api.pipelines(365, "").then((r) => setPipelines(r.items.map((p) => ({ name: p.name, platform: p.platform })))).catch(() => {});
  }, []);

  const remove = async (p: SlaPolicy) => {
    try {
      await api.deleteSlaPolicy(p.id);
      load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const c = data?.sla_status_counts;
  return (
    <div className="viz-root">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>SLA &amp; Business Impact</h1>
          <div className="muted">Whether data arrived on time for the people who depend on it. Every status is calculated from your SLAs and incident times; nothing is estimated by AI.</div>
        </div>
        <PeriodPicker days={days} onChange={setDays} />
      </div>
      {err && <div className="banner err">{err}</div>}

      {data && c && (
        <>
          {data.configured_slas === 0 && (
            <div className="banner info">
              No SLA is configured yet, so compliance and breaches are not measured.{" "}
              {manage ? "Add one below for each pipeline that has a delivery deadline." : "Ask a Tenant Administrator or Data Engineering Analyst to add one."}{" "}
              Detection, recovery and repeat-failure figures below do not need an SLA.
            </div>
          )}
          <div className="tiles">
            <Tile k="SLA compliance" v={data.sla_compliance_pct === null ? "—" : `${data.sla_compliance_pct}%`} s={`${int(c.met)} met · ${int(c.breached)} breached`} />
            <Tile k="Breached, still open" v={int(data.open_on_sla_pipelines.filter((x) => x.status === "breached").length)} s="any age" />
            <Tile k="At risk now" v={int(data.open_on_sla_pipelines.filter((x) => x.status === "at_risk").length)} />
            <Tile k="MTTD" v={fmtMinutes(data.mttd.mean_minutes)} s={`median ${fmtMinutes(data.mttd.median_minutes)} · ${data.mttd.n} incidents`} />
            <Tile
              k="MTTR"
              v={fmtMinutes(data.mttr.mean_minutes)}
              s={`median ${fmtMinutes(data.mttr.median_minutes)} · ${data.mttr.n} incidents${data.mttr.using_resolved_time ? ` (${data.mttr.using_resolved_time} by resolved time)` : ""}`}
            />
            <Tile
              k="Repeat failures"
              v={data.repeat_failures.rate_pct === null ? "—" : `${data.repeat_failures.rate_pct}%`}
              s={`${int(data.repeat_failures.n)} of ${int(data.incidents)} within ${data.repeat_failures.lookback_days} days`}
            />
          </div>
          {data.incidents_without_failure_time > 0 && (
            <p className="note">{data.incidents_without_failure_time} incident(s) in the period have no known failure time and are left out of MTTD, MTTR and SLA status. Record it on the incident page.</p>
          )}

          <div className="panel">
            <h2>Open incidents on SLA pipelines</h2>
            {data.open_on_sla_pipelines.length === 0 ? (
              <p className="muted">None.</p>
            ) : (
              <table>
                <thead><tr><th>Status</th><th>Pipeline</th><th>Criticality</th><th>Deadline</th><th>Time left / late</th><th>Escalations due</th><th>Business owner</th><th>Incident</th></tr></thead>
                <tbody>
                  {data.open_on_sla_pipelines.map((x) => (
                    <tr key={x.incident_id}>
                      <td><SlaBadge status={x.status} /></td>
                      <td>{x.pipeline}</td>
                      <td><span className={`badge sev-${x.criticality}`}>{x.criticality}</span></td>
                      <td className="muted">{when(x.deadline)}</td>
                      <td>{x.status === "breached" ? `late ${fmtMinutes(x.minutes_late)}` : x.minutes_to_deadline !== null ? `${fmtMinutes(x.minutes_to_deadline)} left` : "—"}</td>
                      <td>{x.escalations_due.length ? x.escalations_due.map((e) => `L${e.level} ${e.notify}`).join("; ") : <span className="muted">none</span>}</td>
                      <td>{x.business_owner || <span className="muted">—</span>}</td>
                      <td><Link href={`/incidents/${x.incident_id}`}>{x.title}</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>SLA breaches in the period</h2>
            {data.breaches.length === 0 ? (
              <p className="muted">{data.configured_slas ? "No breaches." : "No SLA configured."}</p>
            ) : (
              <table>
                <thead><tr><th>Pipeline</th><th>Criticality</th><th>Failed</th><th>Deadline</th><th>Recovered</th><th>Late by</th><th>Incident</th></tr></thead>
                <tbody>
                  {data.breaches.map((x) => (
                    <tr key={x.incident_id}>
                      <td>{x.pipeline}</td>
                      <td><span className={`badge sev-${x.criticality}`}>{x.criticality}</span></td>
                      <td className="muted">{when(x.failed_at)}</td>
                      <td className="muted">{when(x.deadline)}</td>
                      <td className="muted">{x.recovered_at ? when(x.recovered_at) : "not yet"}</td>
                      <td>{fmtMinutes(x.minutes_late)}</td>
                      <td><Link href={`/incidents/${x.incident_id}`}>{x.title}</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>By pipeline</h2>
            {data.pipelines.length === 0 ? (
              <p className="muted">No incidents in this period name a workflow, session or task.</p>
            ) : (
              <table>
                <thead><tr><th>Pipeline</th><th>Platform</th><th>SLA</th><th>Incidents</th><th>Breached</th><th>Compliance</th><th>MTTD</th><th>MTTR</th><th>Repeat failures</th></tr></thead>
                <tbody>
                  {data.pipelines.map((p) => (
                    <tr key={`${p.platform}-${p.pipeline}`}>
                      <td>{p.pipeline}</td>
                      <td>{p.platform}</td>
                      <td>
                        {p.has_sla ? (
                          <span className={`badge sev-${p.criticality}`}>{p.criticality}</span>
                        ) : manage ? (
                          <button className="link" style={{ color: "var(--accent)" }} onClick={() => setEditing({ ...blank(), platform: p.platform as SlaPolicyIn["platform"], pipeline_name: p.pipeline })}>add SLA</button>
                        ) : (
                          <span className="muted">none</span>
                        )}
                      </td>
                      <td>{p.incidents}</td>
                      <td>{p.has_sla ? p.breached : "—"}</td>
                      <td>{p.compliance_pct === null ? "—" : `${p.compliance_pct}%`}</td>
                      <td>{fmtMinutes(p.mttd_minutes)}</td>
                      <td>{fmtMinutes(p.mttr_minutes)}</td>
                      <td>{p.repeat_failures}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      )}

      {editing && (
        <PolicyForm
          key={editing.id ?? `${editing.platform}-${editing.pipeline_name}`}
          initial={editing}
          pipelines={pipelines}
          onCancel={() => setEditing(null)}
          onSaved={() => { setEditing(null); load(); }}
        />
      )}

      <div className="panel">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>Configured SLAs</h2>
          {manage && !editing && <button onClick={() => setEditing(blank())}>Add SLA</button>}
        </div>
        {policies.length === 0 ? (
          <p className="muted">None yet.</p>
        ) : (
          <table>
            <thead><tr><th>Pipeline</th><th>Criticality</th><th>Window</th><th>Deadline</th><th>Business owner</th><th>Depends on it</th><th>Escalation</th><th></th></tr></thead>
            <tbody>
              {policies.map((p) => (
                <tr key={p.id} style={p.enabled ? undefined : { opacity: 0.6 }}>
                  <td>{p.pipeline_name}<div className="note">{p.platform}{p.enabled ? "" : " · disabled"}</div></td>
                  <td><span className={`badge sev-${p.criticality}`}>{p.criticality}</span></td>
                  <td>{p.window_start ? `${p.window_start}${p.window_end ? `–${p.window_end}` : ""}` : <span className="muted">—</span>}</td>
                  <td>{p.deadline} <span className="note">{p.timezone}</span></td>
                  <td>{p.business_owner || <span className="muted">—</span>}{p.business_owner_email && <div className="note">{p.business_owner_email}</div>}</td>
                  <td>{p.business_service || <span className="muted">—</span>}</td>
                  <td>
                    {p.escalation_rules.length === 0 ? <span className="muted">none</span> : (
                      <ol style={{ margin: 0, paddingLeft: 18 }}>
                        {p.escalation_rules.map((r, i) => (
                          <li key={i}>{r.notify}: {r.trigger === "on_breach" ? TRIGGER_LABEL[r.trigger] : `${r.minutes} ${TRIGGER_LABEL[r.trigger]}`}</li>
                        ))}
                      </ol>
                    )}
                  </td>
                  <td>
                    {manage && (
                      <div className="row" style={{ gap: 6 }}>
                        <button className="secondary" onClick={() => setEditing(p)}>Edit</button>
                        <button className="secondary" onClick={() => remove(p)}>Delete</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {data && (
        <div className="panel">
          <h2>How these figures are calculated</h2>
          <ul>
            {Object.entries(data.definitions).map(([k, v]) => <li key={k}><strong>{label(k)}.</strong> {v}</li>)}
          </ul>
        </div>
      )}
    </div>
  );
}
