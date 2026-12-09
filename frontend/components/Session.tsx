"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, Tenant } from "@/lib/api";
import { can, clearSession, getTenantOverride, getToken, goToLogin, Me, setTenantOverride } from "@/lib/auth";

const PUBLIC = ["/login", "/auth/callback"];

const SessionContext = createContext<{ me: Me | null; refresh: () => Promise<void> }>({
  me: null,
  refresh: async () => {},
});

export const useSession = () => useContext(SessionContext);

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isPublic = PUBLIC.some((p) => pathname.startsWith(p));
  const [me, setMe] = useState<Me | null>(null);
  const [checked, setChecked] = useState(false);

  const refresh = useCallback(async () => {
    if (!getToken()) {
      setMe(null);
      setChecked(true);
      return;
    }
    try {
      setMe(await api.me());
    } catch {
      setMe(null);
    }
    setChecked(true);
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, pathname]);

  useEffect(() => {
    if (checked && !isPublic && !getToken()) goToLogin();
  }, [checked, isPublic]);

  if (isPublic) return <SessionContext.Provider value={{ me, refresh }}>{children}</SessionContext.Provider>;
  if (!checked || !me) return <p className="muted">Loading…</p>;
  return <SessionContext.Provider value={{ me, refresh }}>{children}</SessionContext.Provider>;
}

function TenantSwitcher({ me }: { me: Me }) {
  const [tenants, setTenants] = useState<Tenant[]>([]);
  useEffect(() => {
    api.listTenants().then(setTenants).catch(() => setTenants([]));
  }, []);
  if (tenants.length < 2) return <span className="badge">{me.tenant.name}</span>;
  return (
    <select
      aria-label="Tenant"
      value={getTenantOverride() ?? me.home_tenant_id}
      onChange={(e) => {
        setTenantOverride(e.target.value === me.home_tenant_id ? null : e.target.value);
        window.location.assign("/");
      }}
    >
      {tenants.map((t) => (
        <option key={t.id} value={t.id}>
          {t.name}
          {t.is_active ? "" : " (suspended)"}
        </option>
      ))}
    </select>
  );
}

export function TopNav() {
  const { me } = useSession();
  if (!me) {
    return (
      <header className="top">
        <span className="brand">CrossSight</span>
      </header>
    );
  }
  return (
    <header className="top">
      <Link href="/" className="brand">CrossSight</Link>
      <Link href="/">Incidents</Link>
      {can(me, "incidents:create") && <Link href="/new">Investigate a log</Link>}
      <Link href="/connectors">IICS connectors</Link>
      {can(me, "users:read") && <Link href="/admin">Administration</Link>}
      {can(me, "audit:read") && <Link href="/audit">Audit log</Link>}
      <span style={{ flex: 1 }} />
      {can(me, "tenants:manage") ? <TenantSwitcher me={me} /> : <span className="muted-dark">{me.tenant.name}</span>}
      <span className="muted-dark" title={me.user.email}>
        {me.user.full_name || me.user.email} · {me.role_label}
      </span>
      <button
        className="link"
        onClick={async () => {
          try {
            await api.logout();
          } catch {
            /* signing out locally is what matters */
          }
          clearSession();
          window.location.assign("/login");
        }}
      >
        Sign out
      </button>
    </header>
  );
}
