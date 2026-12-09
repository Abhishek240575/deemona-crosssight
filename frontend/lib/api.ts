const RAW_API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
// A bare hostname (as Render provides) is treated as https.
export const API_URL = (RAW_API_URL.includes("://") ? RAW_API_URL : `https://${RAW_API_URL}`).replace(/\/$/, "");

export type EvidenceEvent = {
  evidence_id: string;
  line_start: number;
  line_end: number;
  severity: string;
  code: string | null;
  timestamp: string | null;
  thread: string | null;
  message: string;
  external_codes: string[];
};

export type EvidenceStatus = "confirmed" | "probable" | "possible" | "insufficient_evidence";

export type Alternative = {
  title: string;
  explanation: string;
  evidence_strength: "strong" | "moderate" | "weak";
  supporting_evidence_ids: string[];
  contradicting_evidence_ids: string[];
};

export type RootCauseAnalysis = {
  summary: string;
  severity: "critical" | "high" | "medium" | "low";
  severity_rationale: string;
  category: string;
  primary_error: { code: string; message: string; evidence_ids: string[] };
  consequences: { evidence_ids: string[]; explanation: string }[];
  root_cause: {
    statement: string;
    evidence_status: EvidenceStatus;
    evidence_ids: string[];
    reasoning: { statement: string; basis: "log" | "general_knowledge"; evidence_ids: string[] }[];
  };
  alternatives: Alternative[];
  verification_checks: { applies_to: number; check: string; how: string; expected_if_confirmed: string }[];
  remediation: { step: string; risk: "low" | "medium" | "high"; requires_approval: boolean }[];
  prevention: string[];
  missing_information: string[];
  similar_incident_notes: string;
  human_review: { required: boolean; reasons: string[] };
};

export type Analysis = {
  id: string;
  status: "succeeded" | "failed";
  model: string;
  result: RootCauseAnalysis | null;
  validation_warnings: string[];
  error: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  created_at: string;
};

export type IncidentSummary = {
  id: string;
  title: string;
  platform: string;
  source: string;
  status: string;
  workflow: string | null;
  session: string | null;
  folder: string | null;
  primary_error_code: string | null;
  preliminary_category: string;
  category: string | null;
  severity: string | null;
  fingerprint: string | null;
  occurred_at: string | null;
  created_at: string;
};

export type SimilarIncident = {
  id: string;
  title: string;
  status: string;
  platform: string;
  category: string | null;
  primary_error_code: string | null;
  resolution_notes: string | null;
  created_at: string;
  similarity: number;
  exact_match: boolean;
};

export type IncidentDetail = IncidentSummary & {
  mapping: string | null;
  run_id: string | null;
  external_ref: string | null;
  facts: Record<string, string>;
  log_filename: string | null;
  log_format: string;
  total_lines: number;
  primary_evidence_id: string | null;
  primary_error_message: string | null;
  external_codes: string[];
  analysis_error: string | null;
  resolution_notes: string | null;
  resolved_at: string | null;
  events: EvidenceEvent[];
  latest_analysis: Analysis | null;
  similar: SimilarIncident[];
  recurrence_count: number;
};

export type Connector = {
  id: string;
  name: string;
  platform: string;
  config: { login_url: string; username: string };
  secret_env: string;
  enabled: boolean;
  created_at: string;
};

export type ActivityEntry = {
  id: string;
  object_name: string;
  task_type: string | null;
  run_id: string | null;
  state: number | null;
  start_time_utc: string | null;
  end_time_utc: string | null;
  error_msg: string | null;
  imported_incident_id: string | null;
};

export type ImportResult = {
  log_id: string;
  incident_id: string | null;
  status: "imported" | "already_imported" | "failed";
  error: string | null;
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  listIncidents: (params: Record<string, string>) =>
    request<{ items: IncidentSummary[]; total: number }>(`/api/incidents?${new URLSearchParams(params)}`),
  getIncident: (id: string) => request<IncidentDetail>(`/api/incidents/${id}`),
  getLog: (id: string, start: number, end: number) =>
    request<{ start: number; end: number; total_lines: number; lines: string[] }>(
      `/api/incidents/${id}/log?start=${start}&end=${end}`,
    ),
  upload: (form: FormData) => request<IncidentDetail>(`/api/incidents/upload`, { method: "POST", body: form }),
  paste: (body: { text: string; platform?: string; workflow?: string; session?: string; folder?: string }) =>
    request<IncidentDetail>(`/api/incidents/paste`, json(body)),
  reanalyze: (id: string) => request<IncidentDetail>(`/api/incidents/${id}/analyze`, { method: "POST" }),
  resolve: (id: string, notes: string) => request<IncidentDetail>(`/api/incidents/${id}/resolve`, json({ notes })),
  listConnectors: () => request<Connector[]>(`/api/connectors`),
  createConnector: (body: { name: string; login_url: string; username: string; secret_env: string }) =>
    request<Connector>(`/api/connectors`, json(body)),
  deleteConnector: (id: string) => request<void>(`/api/connectors/${id}`, { method: "DELETE" }),
  testConnector: (id: string) =>
    request<{ ok: boolean; server_url?: string; error?: string }>(`/api/connectors/${id}/test`, { method: "POST" }),
  listActivity: (id: string) => request<ActivityEntry[]>(`/api/connectors/${id}/activity`),
  importJobs: (id: string, log_ids: string[]) => request<ImportResult[]>(`/api/connectors/${id}/import`, json({ log_ids })),
};

export const label = (s: string | null | undefined) => (s ? s.replaceAll("_", " ") : "");
