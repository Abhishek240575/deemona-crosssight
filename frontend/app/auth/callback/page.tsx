"use client";

import { useEffect, useState } from "react";
import { setToken } from "@/lib/auth";

// Single sign-on lands here with the access token in the URL fragment (never sent to a server).
export default function SSOCallback() {
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
    history.replaceState(null, "", "/auth/callback");
    if (!token) {
      setErr("Single sign-on did not return a session. Please try again.");
      return;
    }
    setToken(token);
    window.location.replace("/");
  }, []);
  return <p className="muted">{err ?? "Signing you in…"}</p>;
}
