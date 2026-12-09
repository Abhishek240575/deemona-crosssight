"use client";

import { useEffect, useState } from "react";
import { DailyBars } from "@/components/Charts";
import { int, PeriodPicker, usd } from "@/components/Period";
import { useSession } from "@/components/Session";
import { AIUsage, api } from "@/lib/api";
import { can } from "@/lib/auth";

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
