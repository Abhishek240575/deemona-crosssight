// The access token lives in this browser tab's storage and is sent as a Bearer header.
// (The UI and API are on different hosts on Render, where cross-site cookies are unreliable.)
const TOKEN_KEY = "crosssight.token";
const TENANT_KEY = "crosssight.tenant"; // Super Administrator's selected tenant

export type Me = {
  user: {
    id: string;
    tenant_id: string;
    email: string;
    full_name: string;
    role: string;
    is_active: boolean;
    has_password: boolean;
    sso_linked: boolean;
    last_login_at: string | null;
    created_at: string;
  };
  tenant: { id: string; name: string; slug: string; is_active: boolean; created_at: string };
  home_tenant_id: string;
  role_label: string;
  permissions: string[];
};

const hasWindow = () => typeof window !== "undefined";

export const getToken = () => (hasWindow() ? window.localStorage.getItem(TOKEN_KEY) : null);
export const setToken = (t: string) => window.localStorage.setItem(TOKEN_KEY, t);
export const getTenantOverride = () => (hasWindow() ? window.localStorage.getItem(TENANT_KEY) : null);
export const setTenantOverride = (id: string | null) =>
  id ? window.localStorage.setItem(TENANT_KEY, id) : window.localStorage.removeItem(TENANT_KEY);

export function clearSession() {
  if (!hasWindow()) return;
  window.localStorage.removeItem(TOKEN_KEY);
  window.localStorage.removeItem(TENANT_KEY);
}

// Pages anyone can open without signing in. An expired session never sends them to sign-in
// (that would lose, for example, the token of a password reset link).
export const PUBLIC_PATHS = ["/login", "/register", "/forgot-password", "/reset-password", "/auth/callback"];

export function goToLogin() {
  if (!hasWindow() || PUBLIC_PATHS.some((p) => window.location.pathname.startsWith(p))) return;
  const next = window.location.pathname + window.location.search;
  window.location.assign(`/login?next=${encodeURIComponent(next)}`);
}

export const can = (me: Me | null, perm: string) => !!me && me.permissions.includes(perm);

export const ROLE_LABELS: Record<string, string> = {
  super_admin: "Super Administrator",
  tenant_admin: "Tenant Administrator",
  data_engineering_analyst: "Data Engineering Analyst",
  etl_operations_operator: "ETL Operations Operator",
  change_approver: "Change Approver",
  read_only_auditor: "Read-only Auditor",
};
