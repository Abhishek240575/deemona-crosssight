"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { PasswordRules } from "@/components/PasswordRules";
import { SsoSettings } from "@/components/SsoSettings";
import { api, EmailStatus, RegistrationRequest, Tenant, User } from "@/lib/api";
import { can, ROLE_LABELS } from "@/lib/auth";

const fmt = (s: string | null) => (s ? new Date(s).toLocaleString() : "never");

function Users() {
  const { me } = useSession();
  const manage = can(me, "users:manage");
  const roles = Object.keys(ROLE_LABELS).filter((r) => r !== "super_admin" || can(me, "tenants:manage"));
  const [users, setUsers] = useState<User[]>([]);
  const [form, setForm] = useState({ email: "", full_name: "", role: "read_only_auditor", password: "" });
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const load = () => api.listUsers().then(setUsers).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setErr(null);
    setMsg(null);
    try { await fn(); if (ok) setMsg(ok); load(); } catch (e) { setErr((e as Error).message); }
  };

  return (
    <div className="panel">
      <h2>Users in {me?.tenant.name}</h2>
      {err && <div className="banner err">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}
      <table>
        <thead><tr><th>User</th><th>Role</th><th>Sign-in</th><th>Last sign-in</th><th>Status</th><th></th></tr></thead>
        <tbody>
          {users.map((u) => {
            const self = u.id === me?.user.id;
            const locked = !manage || self || (u.role === "super_admin" && !can(me, "tenants:manage"));
            return (
              <tr key={u.id}>
                <td>{u.full_name || "—"}<div className="muted" style={{ fontSize: 12 }}>{u.email}</div></td>
                <td>
                  {locked ? ROLE_LABELS[u.role] : (
                    <select value={u.role} onChange={(e) => run(() => api.updateUser(u.id, { role: e.target.value }), `Role of ${u.email} changed.`)}>
                      {roles.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
                    </select>
                  )}
                </td>
                <td className="muted">{[u.has_password && "password", u.sso_linked && "SSO linked"].filter(Boolean).join(", ") || "SSO (not yet used)"}</td>
                <td className="muted">{fmt(u.last_login_at)}</td>
                <td>{u.is_active ? <span className="badge st-resolved">active</span> : <span className="badge">deactivated</span>}</td>
                <td>
                  {!locked && (
                    <div className="row">
                      <button className="secondary" onClick={() => run(() => api.updateUser(u.id, { is_active: !u.is_active }))}>
                        {u.is_active ? "Deactivate" : "Reactivate"}
                      </button>
                      <button className="secondary" onClick={() => {
                        const p = window.prompt(`New password for ${u.email} (at least 12 characters, with a letter, a number and a symbol):`);
                        if (p) run(() => api.setUserPassword(u.id, p), `Password set for ${u.email}. Their sessions were signed out.`);
                      }}>Set password</button>
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {manage && (
        <form style={{ marginTop: 16 }} onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            await api.createUser({ ...form, password: form.password || undefined });
            setForm({ email: "", full_name: "", role: form.role, password: "" });
          }, "User added.");
        }}>
          <h3>Add user</h3>
          <div className="inline-form">
            <input required type="email" placeholder="E-mail" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
            <input placeholder="Full name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} />
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
              {roles.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
            </select>
            <input type="password" autoComplete="new-password" placeholder="Password (blank = SSO only)" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
            <button type="submit">Add</button>
          </div>
        </form>
      )}
    </div>
  );
}

function Tenants() {
  const [tenants, setTenants] = useState<Tenant[]>([]);
  const [form, setForm] = useState({ name: "", slug: "" });
  const [err, setErr] = useState<string | null>(null);
  const load = () => api.listTenants().then(setTenants).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);
  const run = async (fn: () => Promise<unknown>) => {
    setErr(null);
    try { await fn(); load(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="panel">
      <h2>Tenants</h2>
      <p className="muted">Each tenant&apos;s incidents, connectors, users and audit trail are isolated. Use the tenant picker in the top bar to act in a tenant (for example, to add its first administrator).</p>
      {err && <div className="banner err">{err}</div>}
      <table>
        <thead><tr><th>Name</th><th>Short name</th><th>Created</th><th>Status</th><th></th></tr></thead>
        <tbody>
          {tenants.map((t) => (
            <tr key={t.id}>
              <td>{t.name}</td>
              <td><code>{t.slug}</code></td>
              <td className="muted">{fmt(t.created_at)}</td>
              <td>{t.is_active ? <span className="badge st-resolved">active</span> : <span className="badge">suspended</span>}</td>
              <td><button className="secondary" onClick={() => run(() => api.updateTenant(t.id, { is_active: !t.is_active }))}>{t.is_active ? "Suspend" : "Reactivate"}</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <form style={{ marginTop: 16 }} onSubmit={(e) => {
        e.preventDefault();
        run(async () => { await api.createTenant(form); setForm({ name: "", slug: "" }); });
      }}>
        <h3>Add tenant</h3>
        <div className="inline-form">
          <input required placeholder="Organisation name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <input required placeholder="short-name" pattern="[a-z0-9][a-z0-9\\-]*" value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value.toLowerCase() })} />
          <button type="submit">Add</button>
        </div>
      </form>
    </div>
  );
}

const slugify = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 63);

function Registrations() {
  const [rows, setRows] = useState<RegistrationRequest[]>([]);
  const [tenants, setTenants] = useState<Tenant[]>([]);
  // Per request: where the person goes ("new" or a tenant id) and which role they get.
  const [choice, setChoice] = useState<Record<string, { tenant: string; name: string; slug: string; role: string }>>({});
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const load = () => {
    api.listRegistrations().then(setRows).catch((e) => setErr((e as Error).message));
    api.listTenants().then(setTenants).catch(() => {});
  };
  useEffect(() => { load(); }, []);

  const pick = (r: RegistrationRequest) =>
    choice[r.id] ?? { tenant: "", name: r.organisation, slug: slugify(r.organisation), role: "read_only_auditor" };
  const update = (r: RegistrationRequest, patch: Partial<ReturnType<typeof pick>>) => setChoice({ ...choice, [r.id]: { ...pick(r), ...patch } });
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(null);
    setMsg(null);
    try { await fn(); setMsg(ok); load(); } catch (e) { setErr((e as Error).message); }
  };

  return (
    <div className="panel">
      <h2>Registration requests</h2>
      <p className="muted">
        People who signed up on the registration page. They cannot sign in or see any data until you approve them.
        Choose the tenant they belong to (or create a new, empty one for them) and the least role they need.
      </p>
      {err && <div className="banner err">{err}</div>}
      {msg && <div className="banner info">{msg}</div>}
      {rows.length === 0 ? <p className="muted">No requests are waiting.</p> : (
        <table>
          <thead><tr><th>Person</th><th>Organisation</th><th>Requested</th><th>Tenant</th><th>Role</th><th></th></tr></thead>
          <tbody>
            {rows.map((r) => {
              const c = pick(r);
              return (
                <tr key={r.id}>
                  <td>{r.full_name || "—"}<div className="muted" style={{ fontSize: 12 }}>{r.email}</div></td>
                  <td>{r.organisation || <span className="muted">not given</span>}</td>
                  <td className="muted">{fmt(r.created_at)}{r.ip && <div style={{ fontSize: 12 }}>from {r.ip}</div>}</td>
                  <td>
                    <select value={c.tenant} onChange={(e) => update(r, { tenant: e.target.value })}>
                      <option value="">Choose…</option>
                      <option value="new">New tenant…</option>
                      {tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                    </select>
                    {c.tenant === "new" && (
                      <div className="inline-form" style={{ marginTop: 6 }}>
                        <input placeholder="Organisation name" value={c.name} onChange={(e) => update(r, { name: e.target.value })} />
                        <input placeholder="short-name" value={c.slug} onChange={(e) => update(r, { slug: e.target.value.toLowerCase() })} />
                      </div>
                    )}
                  </td>
                  <td>
                    <select value={c.role} onChange={(e) => update(r, { role: e.target.value })}>
                      {Object.keys(ROLE_LABELS).filter((k) => k !== "super_admin").map((k) => <option key={k} value={k}>{ROLE_LABELS[k]}</option>)}
                    </select>
                  </td>
                  <td>
                    <div className="row">
                      <button disabled={!c.tenant} onClick={() => run(() => api.approveRegistration(r.id, c.tenant === "new"
                        ? { role: c.role, new_tenant: { name: c.name, slug: c.slug } }
                        : { role: c.role, tenant_id: c.tenant }), `${r.email} can now sign in.`)}>Approve</button>
                      <button className="secondary" onClick={() => {
                        if (window.confirm(`Reject the request from ${r.email}?`)) run(() => api.rejectRegistration(r.id), `Request from ${r.email} rejected.`);
                      }}>Reject</button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

function MyPassword() {
  const { me } = useSession();
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  if (!me?.user.has_password) return null;
  return (
    <form className="panel" onSubmit={async (e) => {
      e.preventDefault();
      try {
        await api.changePassword(cur, next);
        setMsg({ ok: true, text: "Password changed. Signing you out of every session…" });
        setTimeout(() => window.location.assign("/login"), 1500);
      } catch (ex) { setMsg({ ok: false, text: (ex as Error).message }); }
    }}>
      <h2>My password</h2>
      {msg && <div className={`banner ${msg.ok ? "info" : "err"}`}>{msg.text}</div>}
      <div className="inline-form">
        <input type="password" required autoComplete="current-password" placeholder="Current password" value={cur} onChange={(e) => setCur(e.target.value)} />
        <input type="password" required autoComplete="new-password" placeholder="New password" value={next} onChange={(e) => setNext(e.target.value)} />
        <button type="submit">Change</button>
      </div>
      {next && <div style={{ marginTop: 12 }}><PasswordRules password={next} /></div>}
    </form>
  );
}

function EmailSettings() {
  const { me } = useSession();
  const [st, setSt] = useState<EmailStatus | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.emailStatus().then(setSt).catch((e) => setMsg({ ok: false, text: (e as Error).message })); }, []);
  if (!st && !msg) return null;
  return (
    <div className="panel">
      <h2>E-mail for password resets</h2>
      {st && (st.configured ? (
        <p>
          <span className="badge st-resolved">set up</span>{" "}
          Reset links are sent through <b>{st.provider === "resend" ? "Resend" : "SMTP"}</b> from <b>{st.sender}</b> and expire after {st.reset_link_minutes} minutes. Use the test button to confirm that {st.provider === "resend" ? "Resend" : "the server"} accepts the settings.
        </p>
      ) : (
        <div className="banner err">
          {st.problem} Until then, &quot;Forgot password&quot; tells people to ask an administrator, and you can set a new password for them above.
        </div>
      ))}
      {st?.warning && <div className="banner err">{st.warning}</div>}
      {msg && <div className={`banner ${msg.ok ? "info" : "err"}`}>{msg.text}</div>}
      {st?.configured && can(me, "tenants:manage") && (
        <button className="secondary" disabled={busy} onClick={async () => {
          setBusy(true);
          setMsg(null);
          try {
            await api.sendTestEmail();
            setMsg({ ok: true, text: `${st.provider === "resend" ? "Resend accepted" : "Sent"} a test e-mail to ${me?.user.email}. Check the inbox and the spam folder${st.provider === "resend" ? "; Resend's Logs page shows whether it was delivered" : ""}.` });
          } catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
          setBusy(false);
        }}>{busy ? "Sending…" : "Send me a test e-mail"}</button>
      )}
    </div>
  );
}

export default function AdminPage() {
  const { me } = useSession();
  return (
    <>
      <h1>Administration</h1>
      <p className="muted">Signed in as {me?.user.email} ({me?.role_label}).</p>
      {can(me, "usage:read") && (
        <div className="panel"><a href="/admin/ai-usage">AI usage and cost dashboard →</a> <span className="muted">Claude tokens and estimated cost, per model and per tenant.</span></div>
      )}
      {can(me, "users:read") && <Users />}
      {can(me, "users:manage") && <EmailSettings />}
      {can(me, "sso:manage") && <SsoSettings />}
      {can(me, "tenants:manage") && <Registrations />}
      {can(me, "tenants:manage") && <Tenants />}
      <MyPassword />
    </>
  );
}
