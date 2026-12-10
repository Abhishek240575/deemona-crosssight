"use client";

import Link from "next/link";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { api, AuthConfig } from "@/lib/api";
import { setToken } from "@/lib/auth";

function safeNext(next: string | null) {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
}

function LoginForm() {
  const params = useSearchParams();
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [email, setEmail] = useState("");
  const [ssoEmail, setSsoEmail] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState<string | null>(params.get("error"));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.authConfig().then(setConfig).catch((e) => setErr(`Cannot reach the CrossSight API: ${(e as Error).message}`));
  }, []);

  return (
    <div className="panel login">
      <h1>Sign in to CrossSight</h1>
      <p className="muted">ETL incident investigation for Informatica PowerCenter and IICS.</p>
      {params.get("reset") === "1" && !err && (
        <div className="banner info">Your password has been changed. Sign in with your new password.</div>
      )}
      {err && <div className="banner err">{err}</div>}
      {config?.sso_enabled && (
        <>
          {config.sso_by_email ? (
            <form onSubmit={(e) => { e.preventDefault(); window.location.assign(api.ssoLoginUrl(ssoEmail.trim())); }}>
              <input type="email" required autoComplete="username" placeholder="Work e-mail" value={ssoEmail} onChange={(e) => setSsoEmail(e.target.value)} />
              <button type="submit">Continue with single sign-on</button>
            </form>
          ) : (
            <button onClick={() => window.location.assign(api.ssoLoginUrl())}>{config.sso_label}</button>
          )}
          {config.local_login && <div className="divider">or with a password</div>}
        </>
      )}
      {(!config || config.local_login) && (
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setErr(null);
            try {
              const r = await api.login(email, password);
              setToken(r.access_token);
              window.location.assign(safeNext(params.get("next")));
            } catch (ex) {
              setErr((ex as Error).message);
              setBusy(false);
            }
          }}
        >
          <input type="email" required autoComplete="username" placeholder="E-mail" value={email} onChange={(e) => setEmail(e.target.value)} />
          <input type="password" required autoComplete="current-password" placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} />
          <button type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
          <p style={{ fontSize: 13, margin: "8px 0 0" }}><Link href="/forgot-password">Forgot password?</Link></p>
        </form>
      )}
      <p className="muted" style={{ fontSize: 12, marginTop: 12 }}>
        {config?.self_registration
          ? <>New to CrossSight? <Link href="/register">Create an account</Link></>
          : "Accounts are created by your administrator."}
      </p>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}
