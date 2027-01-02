"use client";

import { useEffect, useState } from "react";
import { api, SsoSettings as Settings } from "@/lib/api";
import { ROLE_LABELS } from "@/lib/auth";

type Provider = "okta" | "entra" | "oidc";

const HELP: Record<Provider, { issuer: string; groups: string; note: string }> = {
  okta: {
    issuer: "https://<your-org>.okta.com/oauth2/default (custom authorization server) or https://<your-org>.okta.com",
    groups: "Names of Okta groups, e.g. CrossSight-Analysts",
    note: "In Okta, create an OIDC Web Application, add the redirect URI shown above, assign the groups, and add a \"groups\" claim to the ID token with a filter (e.g. starts with CrossSight).",
  },
  entra: {
    issuer: "https://login.microsoftonline.com/<directory (tenant) id>/v2.0",
    groups: "Group object ids (or app role values if the groups claim is \"roles\")",
    note: "In Microsoft Entra ID, register an application (single tenant), add the redirect URI shown above as a Web redirect, create a client secret, and under Token configuration add the groups claim (security groups, ID token). Users with more than 200 groups should be mapped with app roles instead. Microsoft Authenticator MFA is enforced by your Conditional Access policies, not by CrossSight.",
  },
  oidc: { issuer: "The provider's issuer URL (https)", groups: "Group values as they appear in the ID token", note: "Any OpenID Connect provider that supports the authorization code flow with PKCE." },
};

const ROLES = ["tenant_admin", "data_engineering_analyst", "etl_operations_operator", "change_approver", "read_only_auditor"];

export function SsoSettings() {
  const [cur, setCur] = useState<Settings | null>(null);
  const [f, setF] = useState({
    provider: "okta" as Provider, display_name: "", issuer: "", client_id: "", client_secret: "", scopes: "",
    email_domains: "", groups_claim: "groups", mapping: [] as { group: string; role: string }[],
    auto_provision: false, sso_only: false, enabled: true,
  });
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () =>
    api.getSso().then((s) => {
      setCur(s);
      if (s.configured) {
        setF({
          provider: s.provider, display_name: s.display_name, issuer: s.issuer, client_id: s.client_id, client_secret: "",
          scopes: s.scopes, email_domains: s.email_domains.join(", "), groups_claim: s.groups_claim,
          mapping: Object.entries(s.role_mapping).map(([group, role]) => ({ group, role })),
          auto_provision: s.auto_provision, sso_only: s.sso_only, enabled: s.enabled,
        });
      }
    }).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);

  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }));
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setErr(null); setMsg(null);
    try { await fn(); setMsg(ok); await load(); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  if (!cur) return null;
  const help = HELP[f.provider];

  return (
    <div className="panel">
      <h2>Single sign-on</h2>
      <p className="muted">Let your users sign in with your own Okta or Microsoft Entra ID. People are sent to it by the domain of their work e-mail. Password sign-in stays available unless you turn on “SSO only”.</p>
      {err && <div className="banner err">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}
      <div className="banner info" style={{ fontSize: 13 }}>
        <strong>Redirect URI to register with your provider:</strong> <code>{cur.redirect_uri}</code>
        <div style={{ marginTop: 4 }}>{help.note}</div>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          run(() => api.putSso({
            provider: f.provider, display_name: f.display_name, issuer: f.issuer, client_id: f.client_id,
            client_secret: f.client_secret || null, scopes: f.scopes || null,
            email_domains: f.email_domains.split(/[\s,]+/).filter(Boolean), groups_claim: f.groups_claim,
            role_mapping: Object.fromEntries(f.mapping.filter((m) => m.group.trim()).map((m) => [m.group.trim(), m.role])),
            auto_provision: f.auto_provision, sso_only: f.sso_only, enabled: f.enabled,
          }), "Single sign-on settings saved.");
        }}
      >
        <div className="form-grid">
          <label>Provider
            <select value={f.provider} onChange={(e) => set("provider", e.target.value as Provider)}>
              <option value="okta">Okta</option>
              <option value="entra">Microsoft Entra ID</option>
              <option value="oidc">Other OpenID Connect</option>
            </select>
          </label>
          <label style={{ gridColumn: "span 2" }}>Issuer
            <input required value={f.issuer} onChange={(e) => set("issuer", e.target.value)} placeholder={help.issuer} />
          </label>
          <label>Client id
            <input required value={f.client_id} onChange={(e) => set("client_id", e.target.value)} />
          </label>
          <label>Client secret {cur.configured && cur.client_secret_set && <span className="note">(stored; leave empty to keep)</span>}
            <input type="password" autoComplete="new-password" value={f.client_secret} onChange={(e) => set("client_secret", e.target.value)} required={!cur.configured} />
          </label>
          <label>E-mail domains
            <input required value={f.email_domains} onChange={(e) => set("email_domains", e.target.value)} placeholder="acme.com, acme.co.uk" />
          </label>
          <label>Button text
            <input value={f.display_name} onChange={(e) => set("display_name", e.target.value)} placeholder="Sign in with Okta" />
          </label>
          <label>Scopes <span className="note">(empty uses the provider default)</span>
            <input value={f.scopes} onChange={(e) => set("scopes", e.target.value)} />
          </label>
          <label>Groups claim
            <input value={f.groups_claim} onChange={(e) => set("groups_claim", e.target.value)} />
          </label>
        </div>

        <h3>Group to role mapping</h3>
        <p className="note">{help.groups}. When any mapping is set, each sign-in sets the user's role from their groups (most privileged wins) and refuses users in none of them. Leave empty to manage roles here instead. Super Administrator is never granted through SSO.</p>
        {f.mapping.map((m, i) => (
          <div key={i} className="inline-form" style={{ marginBottom: 6 }}>
            <input value={m.group} onChange={(e) => set("mapping", f.mapping.map((x, n) => (n === i ? { ...x, group: e.target.value } : x)))} placeholder="Group" style={{ minWidth: 280 }} />
            <select value={m.role} onChange={(e) => set("mapping", f.mapping.map((x, n) => (n === i ? { ...x, role: e.target.value } : x)))}>
              {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
            </select>
            <button type="button" className="secondary" onClick={() => set("mapping", f.mapping.filter((_, n) => n !== i))}>Remove</button>
          </div>
        ))}
        <button type="button" className="secondary" onClick={() => set("mapping", [...f.mapping, { group: "", role: "read_only_auditor" }])}>Add group</button>

        <div className="row" style={{ marginTop: 12 }}>
          <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={f.auto_provision} onChange={(e) => set("auto_provision", e.target.checked)} /> Create accounts on first sign-in for people in a mapped group</label>
          <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={f.sso_only} onChange={(e) => set("sso_only", e.target.checked)} /> SSO only (no passwords, except Super Administrators)</label>
          <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /> Enabled</label>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button type="submit" disabled={busy}>Save</button>
          {cur.configured && (
            <>
              <button type="button" className="secondary" disabled={busy} onClick={() => run(async () => {
                const r = await api.testSso();
                if (!r.ok) throw new Error(r.error ?? "The provider could not be reached.");
              }, "The provider's configuration was read successfully. Try a real sign-in to check the client id and secret.")}>Test connection</button>
              <button type="button" className="secondary" disabled={busy} onClick={() => run(() => api.deleteSso(), "Single sign-on removed.")}>Remove</button>
            </>
          )}
        </div>
      </form>
    </div>
  );
}
