"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, AuthConfig } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [email, setEmail] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.authConfig().then(setConfig).catch((e) => setErr(`Cannot reach the CrossSight API: ${(e as Error).message}`));
  }, []);

  if (config && !config.password_reset) {
    return (
      <div className="panel login">
        <h1>Forgot password</h1>
        <div className="banner info">
          Password reset by e-mail is not available on this CrossSight yet. Ask your administrator to set a new password for you.
        </div>
        <Link href="/login">Back to sign in</Link>
      </div>
    );
  }

  if (done) {
    return (
      <div className="panel login">
        <h1>Check your e-mail</h1>
        <div className="banner info">{done}</div>
        <Link href="/login">Back to sign in</Link>
      </div>
    );
  }

  return (
    <div className="panel login">
      <h1>Forgot password</h1>
      <p className="muted">Enter the e-mail address you sign in with. We will e-mail you a link to choose a new password.</p>
      {err && <div className="banner err">{err}</div>}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setErr(null);
          try {
            const r = await api.forgotPassword(email.trim());
            setDone(r.message);
          } catch (ex) {
            setErr((ex as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label htmlFor="email">E-mail</label>
        <input id="email" type="email" required autoComplete="email" maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
        <button type="submit" disabled={busy}>{busy ? "Sending…" : "Send reset link"}</button>
      </form>
      <p className="muted" style={{ fontSize: 12, marginTop: 12 }}>
        Remembered it? <Link href="/login">Sign in</Link>
      </p>
    </div>
  );
}
