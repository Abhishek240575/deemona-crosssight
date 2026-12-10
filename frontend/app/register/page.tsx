"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { PasswordRules, passwordOk } from "@/components/PasswordRules";
import { api, AuthConfig } from "@/lib/api";

export default function RegisterPage() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [form, setForm] = useState({ email: "", full_name: "", organisation: "", password: "", confirm_password: "" });
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);

  useEffect(() => {
    api.authConfig().then(setConfig).catch((e) => setErr(`Cannot reach the CrossSight API: ${(e as Error).message}`));
  }, []);

  const min = config?.password_min_length ?? 12;
  const ready = passwordOk(form.password, min) && form.password === form.confirm_password;
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  if (config && !config.self_registration) {
    return (
      <div className="panel login">
        <h1>Create an account</h1>
        <div className="banner info">Self-registration is turned off. Ask your administrator for an account.</div>
        <Link href="/login">Back to sign in</Link>
      </div>
    );
  }

  if (done) {
    return (
      <div className="panel login">
        <h1>Request received</h1>
        <div className="banner info">{done}</div>
        <Link href="/login">Go to sign in</Link>
      </div>
    );
  }

  return (
    <div className="panel login">
      <h1>Create an account</h1>
      <p className="muted">An administrator reviews every new account before it can see any data.</p>
      {err && <div className="banner err">{err}</div>}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setTouched(true);
          if (!ready) return;
          setBusy(true);
          setErr(null);
          try {
            const r = await api.register({ ...form, email: form.email.trim() });
            setDone(r.message);
          } catch (ex) {
            setErr((ex as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label htmlFor="full_name">Full name</label>
        <input id="full_name" required autoComplete="name" maxLength={200} value={form.full_name} onChange={set("full_name")} />
        <label htmlFor="email">Work e-mail</label>
        <input id="email" type="email" required autoComplete="email" maxLength={320} value={form.email} onChange={set("email")} />
        <label htmlFor="organisation">Organisation (optional)</label>
        <input id="organisation" autoComplete="organization" maxLength={200} value={form.organisation} onChange={set("organisation")} />
        <label htmlFor="password">Password</label>
        <input id="password" type="password" required autoComplete="new-password" maxLength={256} aria-describedby="pw-rules"
          value={form.password} onChange={set("password")} />
        <label htmlFor="confirm_password">Confirm password</label>
        <input id="confirm_password" type="password" required autoComplete="new-password" maxLength={256}
          value={form.confirm_password} onChange={set("confirm_password")} />
        <div id="pw-rules">
          <PasswordRules password={form.password} confirm={form.confirm_password} minLength={min} />
        </div>
        {touched && !ready && <div className="banner err">The password does not meet every rule above yet.</div>}
        <button type="submit" disabled={busy}>{busy ? "Sending…" : "Create account"}</button>
      </form>
      <p className="muted" style={{ fontSize: 12, marginTop: 12 }}>
        Already have an account? <Link href="/login">Sign in</Link>
      </p>
    </div>
  );
}
