"use client";

import { useEffect, useState } from "react";
import { DailyBars } from "@/components/Charts";
import { int, PeriodPicker, usd } from "@/components/Period";
import { useSession } from "@/components/Session";
import { AIUsage, api, AssistantUsage } from "@/lib/api";
import { can } from "@/lib/auth";

const PURPOSE_LABEL: Record<string, string> = {
  incident_analysis: "Incident root-cause analysis",
  auto_incident_analysis: "Automatic investigations (pushed logs)",
  feedback_reanalysis: "Re-investigations after engineer feedback",
  mapping_repair: "Mapping repair proposals",
  impact_explanation: "SLA impact explanations",
  assistant: "AI Assistant",
};

type LimitRow = AssistantUsage & { tenant_id: string; tenant_name: string };

/** Super Administrator: the AI Assistant's monthly token allowance per tenant. */
function AssistantLimits() {
  const [rows, setRows] = useState<LimitRow[] | null>(null);
  const [def, setDef] = useState(0);
  const [edit, setEdit] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const load = () => api.assistantLimits().then((r) => { setRows(r.tenants); setDef(r.default_monthly_tokens); }).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);
  const save = async (id: string, value: number | null) => {
    setErr(null);
    try { await api.setAssistantLimit(id, value); setEdit((e) => ({ ...e, [id]: "" })); load(); } catch (e) { setErr((e as Error).message); }
  };
  if (!rows) return err ? <div className="banner err">{err}</div> : null;
  return (
    <div className="panel">
      <h2>AI Assistant allowance per tenant</h2>
      <p className="muted">Tokens per calendar month (UTC). When a tenant reaches its allowance, the assistant stops answering until next month or until the limit is raised. Platform default: {int(def)} tokens. Set 0 to turn the assistant off for a tenant.</p>
      {err && <div className="banner err">{err}</div>}
      <table>
        <thead><tr><th>Tenant</th><th>Used this month</th><th>Limit</th><th>Change</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.tenant_id}>
              <td>{r.tenant_name}</td>
              <td>{int(r.tokens_used)}{r.exhausted && <span className="badge" style={{ marginLeft: 6 }}>used up</span>}</td>
              <td>{int(r.monthly_token_limit)} <span className="note">{r.limit_source === "default" ? "default" : "custom"}</span></td>
              <td className="row">
                <input type="number" min={0} style={{ width: 120 }} value={edit[r.tenant_id] ?? ""} placeholder="tokens"
                  onChange={(e) => setEdit((x) => ({ ...x, [r.tenant_id]: e.target.value }))} />
                <button className="secondary" disabled={!edit[r.tenant_id]} onClick={() => save(r.tenant_id, Number(edit[r.tenant_id]))}>Set</button>
                {r.limit_source === "tenant" && <button className="secondary" onClick={() => save(r.tenant_id, null)}>Use default</button>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function AIUsagePage() {
  const { me } = useSession();
  const [days, setDays] = useState(30);
  const [allTenants, setAllTenants] = useState(false);
  const [data, setData] = useState<AIUsage | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setErr(null);
    api.aiUsage(days, allTenants).then(setData).catch((e) => setErr((e as Error).message));
  }, [days, allTenants]);

  if (!can(me, "usage:read")) return <div className="banner err">Your role does not include the AI usage dashboard.</div>;
  const t = data?.totals;

  return (
    <div className="viz-root">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        <div>
          <h1>AI usage and cost</h1>
          <div className="muted">{allTenants ? "All tenants" : me?.tenant.name} · last {days} days · Claude calls made by CrossSight</div>
        </div>
        <div className="row">
          {can(me, "tenants:manage") && (
            <label><input type="checkbox" checked={allTenants} onChange={(e) => setAllTenants(e.target.checked)} /> All tenants</label>
          )}
          <PeriodPicker days={days} onChange={setDays} />
        </div>
      </div>
      {err && <div className="banner err">{err}</div>}
      {data && t && (
        <>
          <div className="tiles">
            <div className="tile"><div className="k">Estimated cost</div><div className="v">{usd(t.estimated_cost_usd)}</div><div className="s">USD at list price</div></div>
            <div className="tile"><div className="k">Claude calls</div><div className="v">{int(t.calls)}</div><div className="s">{int(t.succeeded ?? 0)} succeeded</div></div>
            <div className="tile"><div className="k">Input tokens</div><div className="v">{int(t.input_tokens)}</div></div>
            <div className="tile"><div className="k">Output tokens</div><div className="v">{int(t.output_tokens)}</div></div>
            <div className="tile"><div className="k">Per incident</div><div className="v">{usd(t.avg_cost_per_incident_usd, 3)}</div><div className="s">{int(t.incidents_analysed)} incidents analysed</div></div>
            <div className="tile"><div className="k">Per call</div><div className="v">{usd(t.avg_cost_per_call_usd, 3)}</div></div>
          </div>
          {(t.calls_without_usage ?? 0) > 0 && (
            <div className="banner warn">
              {t.calls_without_usage} call(s) failed before Claude reported token usage, so they have no cost recorded. A call that fails
              after Claude has started may still be billed by Anthropic.
            </div>
          )}
          {(t.unpriced_calls ?? 0) > 0 && (
            <div className="banner warn">{t.unpriced_calls} call(s) used a model with no known price and are not in the cost estimate. Set CROSSSIGHT_AI_PRICES to include it.</div>
          )}

          <div className="panel">
            <h2>Estimated cost per day (USD)</h2>
            <DailyBars rows={data.daily} series={[{ key: "estimated_cost_usd", label: "Cost", color: "var(--series-1)" }]} format={(n) => usd(n, n < 1 ? 3 : 2)} />
          </div>

          <div className="panel">
            <h2>Tokens per day</h2>
            <DailyBars
              rows={data.daily}
              series={[
                { key: "input_tokens", label: "Input", color: "var(--series-1)" },
                { key: "output_tokens", label: "Output", color: "var(--series-2)" },
              ]}
              format={(n) => (n >= 1000 ? `${Math.round(n / 1000)}k` : String(Math.round(n)))}
            />
          </div>

          <div className="panel">
            <h2>By feature</h2>
            {data.by_purpose.length === 0 ? <p className="muted">No Claude calls in this period.</p> : (
              <table>
                <thead><tr><th>Feature</th><th>Calls</th><th>Input</th><th>Output</th><th>Est. cost</th></tr></thead>
                <tbody>
                  {data.by_purpose.map((p) => (
                    <tr key={p.purpose}><td>{PURPOSE_LABEL[p.purpose] ?? p.purpose}</td><td>{int(p.calls)}</td><td>{int(p.input_tokens)}</td><td>{int(p.output_tokens)}</td>
                      <td>{p.unpriced_calls ? "no price" : usd(p.estimated_cost_usd, 3)}</td></tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="grid-2">
            <div className="panel">
              <h2>By model</h2>
              {data.by_model.length === 0 ? <p className="muted">No Claude calls in this period.</p> : (
                <table>
                  <thead><tr><th>Model</th><th>Calls</th><th>Input</th><th>Output</th><th>Est. cost</th></tr></thead>
                  <tbody>
                    {data.by_model.map((m) => (
                      <tr key={m.model}><td><code>{m.model}</code></td><td>{int(m.calls)}</td><td>{int(m.input_tokens)}</td><td>{int(m.output_tokens)}</td>
                        <td>{m.unpriced_calls ? "no price" : usd(m.estimated_cost_usd, 3)}</td></tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
            <div className="panel">
              <h2>By tenant</h2>
              {data.by_tenant.length === 0 ? <p className="muted">No Claude calls in this period.</p> : (
                <table>
                  <thead><tr><th>Tenant</th><th>Calls</th><th>Tokens</th><th>Est. cost</th></tr></thead>
                  <tbody>
                    {data.by_tenant.map((x) => (
                      <tr key={x.tenant_id}><td>{x.tenant_name}</td><td>{int(x.calls)}</td><td>{int(x.input_tokens + x.output_tokens)}</td><td>{usd(x.estimated_cost_usd, 3)}</td></tr>
                    ))}
                  </tbody>
                </table>
              )}
              {data.scope === "tenant" && can(me, "tenants:manage") && <p className="note">Tick “All tenants” to compare tenants.</p>}
            </div>
          </div>

          <div className="panel">
            <h2>Monthly budget for investigations started by people</h2>
            <p>
              {int(data.manual_budget.tokens_used)} of {int(data.manual_budget.monthly_token_limit)} tokens used this month by {me?.tenant.name}
              {data.manual_budget.exhausted && <span className="badge sev-high" style={{ marginLeft: 6 }}>{data.manual_budget.monthly_token_limit > 0 ? "used up" : "turned off"}</span>}
            </p>
            <p className="muted">Covers uploads, imports, re-runs and re-investigations from feedback. When it is used up, logs are still parsed and stored, but not sent to Claude until the 1st (UTC). Set CROSSSIGHT_MANUAL_ANALYSIS_MONTHLY_TOKENS to change it. Automatic investigations have their own budget under Automatic Ingestion.</p>
          </div>

          {can(me, "tenants:manage") && <AssistantLimits />}

          <div className="panel">
            <h2>How the estimate is calculated</h2>
            <p className="muted">{data.pricing.note}</p>
            {Object.keys(data.pricing.models).length > 0 && (
              <table>
                <thead><tr><th>Model</th><th>Input ($ per 1M tokens)</th><th>Output ($ per 1M tokens)</th></tr></thead>
                <tbody>
                  {Object.entries(data.pricing.models).map(([m, p]) => (
                    <tr key={m}><td><code>{m}</code></td><td>{p.input}</td><td>{p.output}</td></tr>
                  ))}
                </tbody>
              </table>
            )}
            <p className="note">List prices checked {data.pricing.checked}.</p>
          </div>
        </>
      )}
    </div>
  );
}
