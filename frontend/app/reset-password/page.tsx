"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { PasswordRules, passwordOk } from "@/components/PasswordRules";
import { api } from "@/lib/api";
import { clearSession } from "@/lib/auth";

export default function ResetPasswordPage() {
  // The token arrives in the URL fragment (#token=...), which browsers never send to a server.
  const [token, setToken] = useState<string | null | undefined>(undefined);
  const [min, setMin] = useState(12);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);

  useEffect(() => {
    const t = new URLSearchParams(window.location.hash.slice(1)).get("token");
    setToken(t);
    // Keep the link out of the browser history once it has been read.
    if (t) window.history.replaceState(null, "", window.location.pathname);
    api.authConfig().then((c) => setMin(c.password_min_length)).catch(() => undefined);
  }, []);

  const ready = passwordOk(password, min) && password === confirm;

  if (token === undefined) return <p className="muted">Loading…</p>;
  if (!token) {
    return (
      <div className="panel login">
        <h1>Choose a new password</h1>
        <div className="banner err">This page needs the link from your password reset e-mail. Open the link again, or ask for a new one.</div>
        <Link href="/forgot-password">Ask for a new link</Link>
      </div>
    );
  }

  return (
    <div className="panel login">
      <h1>Choose a new password</h1>
      <p className="muted">After the change you will be signed out everywhere and asked to sign in with the new password.</p>
      {err && (
        <div className="banner err">
          {err} {err.includes("not valid any more") && <Link href="/forgot-password">Ask for a new link</Link>}
        </div>
      )}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setTouched(true);
          if (!ready) return;
          setBusy(true);
          setErr(null);
          try {
            await api.resetPassword(token, password, confirm);
            clearSession();
            window.location.assign("/login?reset=1");
          } catch (ex) {
            setErr((ex as Error).message);
            setBusy(false);
          }
        }}
      >
        <label htmlFor="password">New password</label>
        <input id="password" type="password" required autoComplete="new-password" maxLength={256} aria-describedby="pw-rules"
          value={password} onChange={(e) => setPassword(e.target.value)} />
        <label htmlFor="confirm_password">Confirm new password</label>
        <input id="confirm_password" type="password" required autoComplete="new-password" maxLength={256}
          value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        <div id="pw-rules">
          <PasswordRules password={password} confirm={confirm} minLength={min} />
        </div>
        {touched && !ready && <div className="banner err">The password does not meet every rule above yet.</div>}
        <button type="submit" disabled={busy}>{busy ? "Saving…" : "Set new password"}</button>
      </form>
      <p className="muted" style={{ fontSize: 12, marginTop: 12 }}>
        <Link href="/login">Back to sign in</Link>
      </p>
    </div>
  );
}
