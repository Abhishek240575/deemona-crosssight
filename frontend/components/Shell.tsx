"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { TenantSwitcher, useSession } from "@/components/Session";
import { api } from "@/lib/api";
import { can, clearSession } from "@/lib/auth";

type Status = "live" | "next" | "later";

// The sections. `status` is shown in the sidebar so nobody mistakes a placeholder for a feature.
export const SECTIONS: { href: string; label: string; status: Status; perm?: string }[] = [
  { href: "/", label: "Overview", status: "live" },
  { href: "/executive", label: "Executive Dashboards", status: "live" },
  { href: "/incidents", label: "Incidents", status: "live" },
  { href: "/investigations", label: "Investigations", status: "live" },
  { href: "/pipelines", label: "Pipelines", status: "live" },
  { href: "/mappings", label: "Mappings", status: "live", perm: "mappings:read" },
  { href: "/repairs", label: "Repair Centre", status: "live", perm: "mappings:read" },
  { href: "/validation", label: "Validation Centre", status: "live", perm: "mappings:read" },
  { href: "/approvals", label: "Approval Centre", status: "live", perm: "mappings:read" },
  { href: "/deployments", label: "Deployment History", status: "live", perm: "mappings:read" },
  { href: "/integrations", label: "Integrations", status: "live" },
  { href: "/ingestion", label: "Automatic Ingestion", status: "live", perm: "incidents:read" },
  { href: "/intelligence", label: "Incident Intelligence", status: "live" },
  { href: "/sla", label: "SLA & Business Impact", status: "live" },
  { href: "/remediation", label: "Remediation", status: "live" },
  { href: "/reports", label: "Reports", status: "live" },
  { href: "/assistant", label: "AI Assistant", status: "live", perm: "assistant:use" },
  { href: "/admin", label: "Administration", status: "live", perm: "users:read" },
  { href: "/audit", label: "Audit Logs", status: "live", perm: "audit:read" },
];

const STATUS_LABEL: Record<Status, string> = { live: "", next: "soon", later: "later" };

function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const { me } = useSession();
  const pathname = usePathname();
  if (!me) return <main className="public">{children}</main>;
  return (
    <div className="shell">
      <header className="top">
        <Link href="/" className="brand">CrossSight</Link>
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
      <nav className="side" aria-label="Sections">
        {SECTIONS.filter((s) => !s.perm || can(me, s.perm)).map((s) => (
          <Link key={s.href} href={s.href} className={isActive(pathname, s.href) ? "active" : ""}>
            <span>{s.label}</span>
            {s.status !== "live" && <span className={`tag tag-${s.status}`}>{STATUS_LABEL[s.status]}</span>}
          </Link>
        ))}
      </nav>
      <main>{children}</main>
    </div>
  );
}
