import { clearSession, getTenantOverride, getToken, goToLogin, Me } from "./auth";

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
  kind: "log" | "transcribed" | "note";
};

export type EvidenceStatus = "confirmed" | "probable" | "possible" | "insufficient_evidence";

/** The stored "confirmed" means the log states the cause; nobody has checked it, so it is not called confirmed. */
export const evidenceLabel = (s: string | null | undefined) => (s === "confirmed" ? "stated by the log" : label(s));

export type CauseState = "stated_by_log" | "probable" | "possible" | "insufficient_evidence" | "confirmed" | "partly_right" | "refuted";
export type ValidationOutcome = "confirmed" | "refuted" | "inconclusive";

export type RcaCheck = {
  key: string; kind: "test" | "collect"; applies_to: number; check: string; how: string; expected_if_confirmed: string;
  source: "rule" | "analysis"; alternative?: string | null;
  result: { outcome: ValidationOutcome; finding: string; user_email: string | null; created_at: string; counts: boolean } | null;
};

export type ResolutionRecord = {
  id: string; analysis_id: string | null; user_email: string | null;
  suggested_root_cause: string | null; suggested_evidence_status: EvidenceStatus | null; recommended_solution: string[];
  confirmed_root_cause: string; cause_verified: boolean; cause_match: "correct" | "partly_correct" | "incorrect" | "no_suggestion";
  applied_solution: string; solution_match: "as_recommended" | "modified" | "different" | "no_suggestion";
  outcome: "worked" | "partly_worked" | "did_not_work" | "not_verified"; outcome_evidence: string;
  minutes_to_resolve: number | null; minutes_source: "engineer" | "logged_to_now" | null; created_at: string;
};

export type ResolutionBody = {
  confirmed_root_cause: string; cause_verified: boolean; cause_match: "correct" | "partly_correct" | "incorrect" | null;
  applied_solution: string; solution_match: "as_recommended" | "modified" | "different" | null;
  outcome: ResolutionRecord["outcome"]; outcome_evidence: string; minutes_to_resolve: number | null;
};

export type Rca = {
  incident_id: string; analysis_id: string | null; attempt: number | null; generated_by: "analysis" | "rules" | "none";
  evidence: {
    quality: "strong" | "moderate" | "weak"; quality_reason: string; source_type: "log" | "transcription" | "screenshot_transcription";
    observations: { statement: string; evidence_ids: string[]; source: "rule" | "analysis" }[];
    extracted: { error_codes: string[]; files: string[]; parameters: string[]; expressions: string[]; os_errors: string[] };
    unverified_fields: string[]; notes: { evidence_id: string; message: string; line_start: number }[]; not_established: string[];
  };
  inference: {
    source: "analysis" | "rule"; statement: string; evidence_ids: string[]; state: CauseState; state_reason: string;
    alternatives: { title: string; explanation: string; evidence_strength: string | null }[];
  } | null;
  validation: {
    checks: RcaCheck[]; earlier_results: { check: string; outcome: ValidationOutcome; finding: string }[];
    missing_information: string[]; done: number; total: number; required: boolean;
  };
  fix: {
    state: "recommended" | "applied_not_verified" | "verified" | "partly_worked" | "did_not_work" | "not_used";
    steps: { step: string; risk: "low" | "medium" | "high" | null; requires_approval: boolean; after_validation?: boolean }[];
    prevention: string[]; checklist: string[]; on_hold: boolean;
  };
  mapping_repair: { type: string; rationale: string; evidence_ids: string[] } | null;
  impact: {
    technical: { severity: string | null; reason: string | null };
    business: { assessed: boolean; reason?: string; sla_status?: string; criticality?: string; business_service?: string };
  };
  related: { incident_id: string; note: string }[];
  resolution: ResolutionRecord | null;
  earlier_resolutions: ResolutionRecord[];
};

export type KnowledgeBase = {
  entries: (Omit<ResolutionRecord, "id" | "analysis_id"> & {
    incident_id: string; title: string; platform: string; category: string; primary_error_code: string | null; seen_since: number;
  })[];
  stats: {
    recorded: number; causes_verified: number; causes_judged: number; causes_correct: number; causes_partly: number;
    fixes_judged: number; fixes_worked: number; not_verified: number; median_minutes: number | null;
  };
  accuracy_by_status: { status: CauseState; judged: number; correct: number }[];
};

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
    reasoning: { statement: string; basis: "log" | "general_knowledge" | "engineer_feedback"; evidence_ids: string[] }[];
  };
  alternatives: Alternative[];
  verification_checks: { applies_to: number; check: string; how: string; expected_if_confirmed: string }[];
  remediation: { step: string; risk: "low" | "medium" | "high"; requires_approval: boolean }[];
  prevention: string[];
  missing_information: string[];
  similar_incident_notes: string;
  human_review: { required: boolean; reasons: string[] };
  feedback_review?: string;
  business_summary?: string;
  mapping_design?: {
    applies: boolean;
    field_changes: {
      object: string; field: string; current: string; recommended: string; change: string;
      basis: "log" | "mapping_definition" | "general_knowledge"; evidence_ids: string[]; finding_ids: string[];
    }[];
    notes: string;
  };
  migration?: {
    applies: boolean;
    changes: {
      object: string; item: string; powercenter: string; idmc: string; change: string;
      basis: "log" | "mapping_definition" | "informatica_docs" | "general_knowledge"; evidence_ids: string[]; finding_ids: string[];
    }[];
    notes: string;
  };
};

export type MigrationFinding = {
  id: string;
  severity: "blocker" | "change" | "check" | "info";
  area: string;
  object: string;
  item: string;
  powercenter: string;
  idmc: string;
  replacement: string;
  basis: "log" | "informatica_docs" | "general_knowledge";
  reference: string;
  evidence_ids: string[];
  quote: string;
};

export type DesignFinding = {
  id: string;
  severity: "error" | "warning" | "info";
  kind: string;
  basis: "log" | "mapping_definition" | "general_knowledge";
  object: string;
  field: string;
  current: string;
  recommended: string;
  reason: string;
  evidence_ids: string[];
  quote: string;
  reference: string;
};

export type MappingDesign = {
  definition: {
    name: string; folder: string; platform: string; filename: string | null; instances: number; fields: number;
    links: number; other_mappings: string[]; high_precision: string | null;
    mapping_id: string | null; version_id: string | null; version_no: number | null;
  } | null;
  not_stored: string | null;
  findings: DesignFinding[];
  migration: MigrationFinding[];
};

export type MappingVersion = {
  id: string; version_no: number; origin: string; filename: string; sha256: string; size_bytes: number;
  details: {
    exported_at: string | null; repository_version: string | null; native_version: string | null; marked_valid: string | null;
    description: string | null; objects: number; links: number; sessions: string[];
    repair_id?: string; based_on?: number; // only on a version proposed by a repair
  };
  created_by_email: string | null; created_at: string;
  status: "ready" | "failed" | null; errors: number | null; warnings: number | null; // null: not read yet
};
export type MappingPort = {
  name: string; is_input: boolean; is_output: boolean; is_variable: boolean; datatype: string; precision: number; scale: number; nullable: boolean;
  default: string; expression: string; group: string; role: string; fed_by: string[]; line: number;
};
export type MappingTransformation = {
  name: string; kind: string; native_type: string; definition: string; defined: boolean; ports: MappingPort[]; groups: string[];
  rules: { kind: string; text: string; group: string; line: number }[]; properties: Record<string, string>; line: number;
};
export type MappingLinkRow = { from_transformation: string; from_port: string; to_transformation: string; to_port: string; line: number };
export type MappingFinding = { code: string; severity: "error" | "warning" | "info"; message: string; transformation: string; port: string; line: number };
export type MappingModel = {
  version: MappingVersion; asset_id: string; name: string; folder: string; repository: string; platform: string;
  status: "pending" | "ready" | "failed"; error: string | null;
  transformations: MappingTransformation[]; links: MappingLinkRow[]; findings: MappingFinding[];
  parameters: { name: string; kind: string; declared: boolean; datatype: string; has_default: boolean; used_in: string[] }[];
  dependencies: { kind: string; name: string; via: string }[];
  settings: Record<string, string>; not_modelled: Record<string, number>;
};
type TracedPort = { transformation: string; port: string; certain: boolean };
export type MappingLineage = { upstream: TracedPort[]; downstream: TracedPort[] };
type MappingIdentity = { id: string; platform: string; repository: string; folder: string; name: string };
export type MappingList = {
  items: (MappingIdentity & { versions: number; latest: MappingVersion })[];
  total: number; storage_used_bytes: number; storage_limit_bytes: number;
};
export type MappingDetail = MappingIdentity & {
  versions: MappingVersion[];
  incidents: { id: string; title: string; status: string; version_no: number; created_at: string }[];
};
export type RepairStatus = "queued" | "running" | "needs_information" | "proposed" | "refused" | "failed";
export type RepairDecision = {
  repair_type: string; status: "ready" | "needs_information" | "refused"; reason: string; scope: string[];
  faults: (MappingFinding & { id: string })[]; left_out: MappingFinding[]; needs: { name: string; question: string }[]; checklist: string[];
  // Missing on repairs made before mappings could be rebuilt.
  parts?: { kind: "port" | "link" | "transformation"; transformation: string; name: string; before: string; after: string; source: string; version: number; reason: string }[];
  use_claude?: boolean;
};
export type RepairChange = {
  transformation: string; field: string; name: string; before: string; after: string; reason: string; basis: string;
  fault_ids: string[]; evidence_ids: string[]; line: number;
};
type VersionRef = { id: string; version_no: number; sha256: string; size_bytes: number };
export type RepairSummary = {
  id: string; status: RepairStatus; repair_type: string; reason: string; mapping_id: string; mapping: string; folder: string; version_no: number;
  incident_id: string | null; created_by_email: string | null; created_at: string; completed_at: string | null;
};
export type Repair = RepairSummary & {
  incident_title: string | null; transformation: string; problem: string; facts: Record<string, string>; decision: RepairDecision;
  result: { summary?: string; behaviour_change?: string; questions?: string[]; cannot_repair?: string; problems?: string[] };
  checks: { check: string; status: "passed" | "failed" | "not_run"; detail: string }[];
  original: VersionRef; proposed: VersionRef | null; changes: RepairChange[];
  model: string | null; prompt_version: string | null; input_tokens: number | null; output_tokens: number | null;
};
export type LevelStatus = "passed" | "failed" | "incomplete" | "not_run";
export type ValidationState = "not_run" | "failed" | "static" | "imported" | "incomplete" | "validated";
export type ValidationLevel = {
  level: string; title: string; status: LevelStatus; summary: string; items: { kind: string; text: string }[];
  at: string | null; by: string | null; environment: string | null; evidence: string | null; evidence_sha256: string | null;
};
export type ValidationReport = {
  state: ValidationState; summary: string; levels: ValidationLevel[]; validator_version: string;
  history: { kind: "import" | "run"; environment: string; filename: string; sha256: string; facts: Record<string, string | number>; at: string; by: string | null }[];
};
export type ValidationList = { items: { repair: RepairSummary; state: ValidationState; summary: string; levels: Record<string, LevelStatus> }[]; total: number };
export type DeploymentStatus = "awaiting_approval" | "approved" | "released" | "succeeded" | "failed" | "rejected" | "cancelled" | "invalidated";
export type DeploymentRow = {
  id: string; kind: "repair" | "rollback"; repair_id: string; mapping_id: string; mapping: string; environment_kind: "production" | "non_production"; environment: string;
  repository: string; folder: string; sha256: string; high_risk: boolean; approvals_needed: number; approved_by: string[]; status: DeploymentStatus; status_reason: string;
  execution_status: LevelStatus; rollback_of: string | null; rolled_back_by: string | null; requested_by_email: string | null; created_at: string; completed_at: string | null;
};
export type Deployment = DeploymentRow & {
  comment: string; risks: string[]; original_version_no: number; proposed_version_no: number | null; proposed_version_id: string | null; incident_id: string | null; incident_title: string | null; repair_reason: string;
  impact: { changed: string[]; target_fields: string[]; session: string[]; workflow: string[]; connection: string[]; parameter_file: string[]; note: string };
  validation_state: ValidationState; validation_summary: string; validation_levels: Record<string, LevelStatus>; cannot_approve: string | null;
  approvals: { decision: "approved" | "rejected"; sha256: string; environment: string; comment: string; user_email: string | null; created_at: string }[];
  approved_at: string | null; released_at: string | null; backup_sha256: string | null;
  execution: { status?: LevelStatus; summary?: string; items?: { kind: string; text: string }[] };
  history: { event: string; status: string; details: Record<string, unknown>; user_email: string | null; created_at: string }[];
};
export type RollbackPlan = { available: boolean; why: string; backup_sha256: string | null; backup_filename: string | null; deployed_sha256: string; steps: string[] };
type ThreadFigures = { thread: string; stage: string; point: string; run_seconds?: number; idle_seconds?: number; busy_percent: number };
export type PerformanceReport = {
  mapping: string; version_no: number; transformations: number; not_seen: string[];
  findings: { rule: string; transformation: string; title: string; current: string; proposed: string; reasoning: string; benefit: string; side_effects: string; validation: string; source: string; line: number }[];
  run: { origin: string; incident_id: string | null; threads: ThreadFigures[]; busiest: ThreadFigures | null; source: string } | null;
};
export type ImpactReports = {
  mapping: string; version_no: number; transformation: string; transformations: string[]; unread_versions: number;
  reports: { key: string; title: string; not_seen: string[]; rows: { kind: string; name: string; through: string; fields: string[]; others: { mapping_id: string; version_id: string; mapping: string; folder: string; as: string }[] }[] }[];
};
export type RegressionCaseIn = {
  name: string; transformation: string; port: string; inputs: Record<string, string | null>; expected_kind: "value" | "null" | "error"; expected: string | null;
};
export type RegressionCase = RegressionCaseIn & { id: string; created_by_email: string | null; created_at: string };
export type RepairList = { items: RepairSummary[]; total: number };
export type RepairRequest = { version_id: string; incident_id: string | null; transformation: string; problem: string; facts: Record<string, string> };
export type MappingUpload = {
  sha256: string;
  mappings: { asset_id: string; version_id: string; name: string; folder: string; version_no: number; created: boolean }[];
};

export type FeedbackVerdict = "worked" | "partly_right" | "wrong" | "not_helpful";

export type Feedback = {
  id: string;
  analysis_id: string;
  verdict: FeedbackVerdict;
  reason: string;
  tried: string;
  user_email: string | null;
  reinvestigation_requested: boolean;
  created_at: string;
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
  attempt: number;
  feedback_id: string | null;
  feedback: Feedback[];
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
  confirmed_root_cause: string | null;
  cause_verified: boolean;
  applied_solution: string | null;
  outcome: ResolutionRecord["outcome"] | null;
};

export type IncidentDetail = IncidentSummary & {
  mapping: string | null;
  run_id: string | null;
  external_ref: string | null;
  facts: Record<string, string>;
  log_filename: string | null;
  log_format: string;
  source_format: "text" | "csv" | "json" | "xml";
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
  reinvestigations_used: number;
  reinvestigations_limit: number;
  also_created: { id: string; title: string }[];
  skipped_files: string[];
};

export type Connector = {
  id: string;
  name: string;
  platform: string;
  config: { login_url: string; username: string };
  secret_env: string | null;
  credential_source: "encrypted" | "environment";
  enabled: boolean;
  created_at: string;
  auto_import: boolean;
  poll_interval_minutes: number;
  auto_import_since: string | null;
  next_poll_at: string | null;
  last_polled_at: string | null;
  last_poll_error: string | null;
  last_poll_imported: number;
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

export type Tenant = { id: string; name: string; slug: string; is_active: boolean; created_at: string };
export type User = Me["user"];

export type AuditEntry = {
  id: number;
  tenant_id: string | null;
  actor_user_id: string | null;
  actor_email: string | null;
  action: string;
  outcome: "success" | "denied" | "failure";
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown>;
  ip: string | null;
  user_agent: string | null;
  created_at: string;
};

export type Count = { key: string; count: number };

export type Overview = {
  window: { days: number; since: string; until: string };
  totals: {
    all_time: number;
    created_in_window: number;
    open_now: number;
    open_critical_high: number;
    resolved_in_window: number;
    analysis_failed_now: number;
    not_analysed_now: number;
  };
  recurring: { incidents_with_fingerprint: number; incidents_in_repeating_failures: number };
  resolution_time: { n: number; median_hours: number | null; p90_hours: number | null; definition: string };
  analyses: { total: number; succeeded: number; failed: number };
  evidence_status: { evidence_status: string | null; count: number }[];
  by_status: Count[];
  by_severity: Count[];
  by_category: Count[];
  by_platform: Count[];
  by_source: Count[];
  daily: { day: string; created: number; resolved: number }[];
  top_repeating_failures: {
    fingerprint: string;
    count: number;
    last_seen: string;
    latest_title: string;
    latest_incident_id: string;
    error_code: string | null;
    has_known_fix: boolean;
  }[];
  top_objects: { object: string; platform: string; count: number; open: number }[];
  sla: {
    configured_slas: number;
    compliance_pct: number | null;
    status_counts: Record<SlaStatus, number>;
    breached_open_now: number;
    at_risk_now: number;
    mttd: MinuteStats;
    mttr: MinuteStats & { using_resolved_time: number };
    repeat_failures: { n: number; rate_pct: number | null; lookback_days: number };
    incidents_without_failure_time: number;
    definitions: Record<string, string>;
  };
  not_available: { metric: string; reason: string }[];
};

export type UsageAgg = {
  calls: number;
  succeeded?: number;
  calls_without_usage?: number;
  unpriced_calls?: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
};

export type AIUsage = {
  scope: "tenant" | "all_tenants";
  window: { days: number; since: string; until: string };
  totals: UsageAgg & {
    incidents_analysed: number;
    avg_cost_per_call_usd: number | null;
    avg_cost_per_incident_usd: number | null;
  };
  by_model: (UsageAgg & { model: string })[];
  by_tenant: (UsageAgg & { tenant_id: string; tenant_name: string })[];
  by_purpose: (UsageAgg & { purpose: string })[];
  daily: (UsageAgg & { day: string })[];
  manual_budget: { month_start: string; tokens_used: number; monthly_token_limit: number; remaining: number; exhausted: boolean };
  pricing: { checked: string; currency: string; unit: string; models: Record<string, { input: number; output: number }>; note: string };
};

export type AssistantCitation = { ref: string; incident_id: string | null; title: string; claim: string };
export type AssistantMessage = {
  id: number;
  role: "user" | "assistant";
  content: string;
  citations: AssistantCitation[];
  warnings: string[];
  insufficient_evidence: boolean;
  records_considered: number | null;
  run_history?: {
    pipeline: string | null;
    earlier_recorded_failures_of_this_pipeline: number;
    last_successful_run: { run_id: string | null; started_at_utc: string | null; ended_at_utc: string | null } | null;
    why_unknown: string | null;
    source: string | null;
  } | null;
  created_at: string;
};
export type AssistantConversation = { id: string; title: string; incident_id?: string | null; created_at: string; updated_at: string };
export type AssistantUsage = {
  month_start: string;
  tokens_used: number;
  monthly_token_limit: number;
  limit_source: "tenant" | "default";
  remaining: number;
  exhausted: boolean;
};

export type ReportType = { key: string; title: string; description: string; period: "incident" | "day" | "week" | "month" | "range"; limitations: string };

export type ReportDoc = {
  type: string;
  title: string;
  subtitle: string;
  tenant: string;
  generated_at: string;
  generated_by: string;
  period: string;
  data_notes: string[];
  sections: {
    heading: string;
    paragraphs: string[];
    figures: [string, string][];
    notice: string;
    tables: { title: string; columns: string[]; rows: (string | number | null)[][]; empty: string }[];
  }[];
};

export type InvestigationRow = {
  id: string;
  incident_id: string;
  incident_title: string;
  platform: string;
  status: "succeeded" | "failed";
  model: string;
  created_at: string;
  input_tokens: number | null;
  output_tokens: number | null;
  error: string | null;
  severity: string | null;
  category: string | null;
  summary: string | null;
  evidence_status: EvidenceStatus | null;
  root_cause: string | null;
  alternatives: number;
  needs_review: boolean;
  runs_for_incident: number;
  run_number: number;
};

export type InvestigationList = {
  items: InvestigationRow[];
  total: number;
  summary: { total: number; succeeded: number; failed: number; confirmed: number; needs_review: number; incidents: number };
};

export type PipelineRow = {
  name: string;
  platform: string;
  incidents: number;
  open: number;
  critical_high: number;
  distinct_failures: number;
  first_seen: string;
  last_seen: string;
  top_category: string | null;
  top_error_code: string | null;
  folders: string[] | null;
};

export type PipelineDetail = {
  name: string;
  platform: string;
  incidents: {
    id: string; title: string; status: string; severity: string | null; category: string | null;
    primary_error_code: string | null; fingerprint: string | null; created_at: string; resolved_at: string | null;
    session: string | null; mapping: string | null;
  }[];
  failures: { fingerprint: string; code: string | null; n: number; last_seen: string; title: string; fix: string | null }[];
  categories: Count[];
};

export type Intelligence = {
  window: { days: number; since: string; half: string };
  known_fixes_for_open_incidents: {
    id: string; title: string; created_at: string; primary_error_code: string | null; severity: string | null;
    fixed_incident_id: string; fixed_title: string; fixed_at: string | null; fix: string;
  }[];
  repeating_failures: {
    fingerprint: string; n: number; first_seen: string; last_seen: string; recent: number; earlier: number; open: number;
    pipelines: number; title: string; latest_incident_id: string; code: string | null; has_fix: boolean;
    recurred_after_fix: boolean | null;
  }[];
  category_trends: { category: string; earlier: number; recent: number }[];
  error_codes: { code: string; platform: string; n: number; recent: number; earlier: number; pipelines: number }[];
  open_with_weak_evidence: { id: string; title: string; created_at: string; evidence_status: EvidenceStatus; missing: string[] | null }[];
  notes: string[];
};

export type ErrorPatternRow = {
  code: string; n: number; recent: number; earlier: number; open: number; jobs: number; platforms: string[];
  seen_as_primary_code: boolean; first_seen: string; last_seen: string; change: "rising" | "falling" | "steady";
};

export type ErrorPattern = {
  code: string;
  window: { days: number; since: string; until: string; half: string };
  occurrences: number;
  truncated: boolean;
  as_primary_code: number;
  as_underlying_code: number;
  open: number;
  resolved: number;
  first_seen: string;
  last_seen: string;
  trend: {
    bucket_days: number;
    series: { day: string; occurrences: number }[];
    earlier: number;
    recent: number;
    change: "rising" | "falling" | "steady";
    busiest_bucket: { day: string; occurrences: number } | null;
    median_days_between: number | null;
  };
  platforms: { platform: string; incidents: number }[];
  affected_jobs: {
    platform: string; pipeline: string | null; incidents: number; open: number; sessions: string[]; mappings: string[];
    folders: string[]; last_seen: string; latest_incident_id: string; business_owner: string | null;
    business_service: string | null; criticality: string | null; has_sla: boolean;
  }[];
  affected_systems: { kind: string; name: string; incidents: number }[];
  business_services: { service: string; incidents: number }[];
  owners: { owner: string; email: string | null; pipelines: string[]; incidents: number }[];
  recurring_owner: { owner: string; email: string | null; pipelines: string[]; incidents: number } | null;
  incidents_without_owner: number;
  fixes: { incident_id: string; title: string; resolved_at: string; fix: string }[];
  occurrences_after_last_fix: number | null;
  incidents: {
    id: string; title: string; status: string; severity: string | null; platform: string; pipeline: string | null;
    created_at: string; primary_error_code: string | null;
  }[];
  definitions: Record<string, string>;
};

export type AuthConfig = {
  local_login: boolean;
  sso_enabled: boolean;
  sso_label: string;
  sso_by_email: boolean;
  self_registration: boolean;
  password_min_length: number;
  password_reset: boolean;
};

export type EmailStatus = {
  configured: boolean;
  provider: string;
  sender: string;
  problem: string | null;
  warning: string | null;
  reset_link_minutes: number;
};

export type RegistrationRequest = {
  id: string;
  email: string;
  full_name: string;
  organisation: string;
  status: "pending" | "approved" | "rejected";
  ip: string | null;
  created_at: string;
  decided_at: string | null;
  decided_by_email: string | null;
  decision_note: string;
  tenant_id: string | null;
  user_id: string | null;
};

export type SsoSettings =
  | { configured: false; redirect_uri: string }
  | {
      configured: true;
      redirect_uri: string;
      provider: "okta" | "entra" | "oidc";
      display_name: string;
      issuer: string;
      client_id: string;
      client_secret_set: boolean;
      scopes: string;
      email_domains: string[];
      groups_claim: string;
      role_mapping: Record<string, string>;
      auto_provision: boolean;
      sso_only: boolean;
      enabled: boolean;
      updated_at: string;
    };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const tenant = getTenantOverride();
  if (tenant) headers.set("X-Tenant-Id", tenant);
  const res = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init, headers });
  if (res.status === 401 && !path.startsWith("/api/auth/login")) {
    clearSession();
    goToLogin();
  }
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

/** Fetch a file with the user's credentials and hand it to the browser as a download. */
async function download(path: string, fallbackName: string): Promise<void> {
  const headers = new Headers();
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const tenant = getTenantOverride();
  if (tenant) headers.set("X-Tenant-Id", tenant);
  const res = await fetch(`${API_URL}${path}`, { headers, cache: "no-store" });
  if (res.status === 401) {
    clearSession();
    goToLogin();
  }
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
  const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export const browserTimeZone = () => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
};

const json = (body: unknown, method = "POST"): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export type Criticality = "critical" | "high" | "medium" | "low";
export type SlaStatus = "met" | "breached" | "at_risk" | "on_track" | "unknown";
export type EscalationRule = { trigger: "minutes_after_failure" | "minutes_before_deadline" | "on_breach"; minutes: number; notify: string };

export type SlaPolicyIn = {
  platform: "powercenter" | "iics";
  pipeline_name: string;
  criticality: Criticality;
  timezone: string;
  window_start: string | null;
  window_end: string | null;
  deadline: string;
  at_risk_minutes: number;
  business_owner: string;
  business_owner_email: string | null;
  business_service: string;
  escalation_rules: EscalationRule[];
  enabled: boolean;
};

export type SlaPolicy = SlaPolicyIn & { id: string; created_at: string; updated_at: string };

export type SlaEval = {
  failed_at: string | null;
  failed_at_source: "recorded" | "iics_activity" | "log" | null;
  detected_at: string;
  recovered_at: string | null;
  recovered_at_source: "recorded" | "resolved" | null;
  run_window_start: string | null;
  deadline: string | null;
  status: SlaStatus | null;
  minutes_to_deadline: number | null;
  minutes_late: number | null;
  time_to_detect_minutes: number | null;
  time_to_recover_minutes: number | null;
  escalations_due: { level: number; trigger: string; minutes: number; notify: string }[];
};

export type ImpactExplanation = {
  summary: string;
  affected: string[];
  message_for_business_owner: string;
  unknowns: string[];
  model: string;
  generated_at: string;
};

export type IncidentSla = SlaEval & {
  pipeline: string | null;
  platform: string;
  sla: (SlaPolicyIn & { id: string }) | null;
  repeat: { is_repeat: boolean; previous_in_lookback: number; lookback_days?: number };
  impact_explanation: ImpactExplanation | null;
};

export type SlaItem = SlaEval & {
  incident_id: string;
  title: string;
  pipeline: string;
  platform: string;
  incident_status: string;
  severity: string | null;
  criticality: Criticality;
  business_owner: string;
  business_service: string;
  sla_id: string;
};

export type MinuteStats = { n: number; mean_minutes: number | null; median_minutes: number | null };

export type SlaSummary = {
  days: number;
  configured_slas: number;
  incidents: number;
  incidents_without_failure_time: number;
  sla_status_counts: Record<SlaStatus, number>;
  sla_compliance_pct: number | null;
  mttd: MinuteStats;
  mttr: MinuteStats & { using_resolved_time: number };
  repeat_failures: { n: number; rate_pct: number | null; lookback_days: number };
  open_on_sla_pipelines: SlaItem[];
  breaches: SlaItem[];
  pipelines: {
    pipeline: string;
    platform: string;
    has_sla: boolean;
    criticality: Criticality | null;
    business_owner: string | null;
    incidents: number;
    repeat_failures: number;
    breached: number;
    met: number;
    compliance_pct: number | null;
    repeat_rate_pct: number | null;
    mttd_minutes: number | null;
    mttr_minutes: number | null;
  }[];
  definitions: Record<string, string>;
};

export type Change = { value: number | null; previous: number | null; delta: number | null; pct: number | null };
export type ExecView = "cio" | "platform" | "operations";
export type SlaPipelineRow = SlaSummary["pipelines"][number];

export type Executive = {
  view: ExecView;
  title: string;
  window: { days: number; since: string; until: string; previous_since: string };
  headline: {
    incidents: Change; critical_high: Change; mttd_minutes: Change; mttr_minutes: Change;
    sla_breaches: Change | null; sla_compliance_pct: Change | null; recovered_before_deadline: Change | null;
    repeat_rate_pct: Change;
  };
  sla: {
    configured_slas: number; compliance_pct: number | null; met: number; breached: number; unknown: number;
    recovered_before_deadline: number; mttd: MinuteStats; mttr: MinuteStats & { using_resolved_time: number };
    repeat_failures: { n: number; rate_pct: number | null; lookback_days: number }; incidents_without_failure_time: number;
  };
  failure_trend: { day: string; created: number; resolved: number; critical_high: number }[];
  top_recurring_causes: { cause: string; incidents: number; distinct_failures: number; open: number }[];
  top_recurring_codes: ErrorPatternRow[];
  definitions: Record<string, string>;
  not_measured: { metric: string; reason: string }[];
  business_impact?: {
    breaches_by_owner: { owner: string; breaches: number; services: string[]; pipelines: string[] }[];
    pipelines_failed: Change;
  };
  ai_cost?: { current: { calls: number; estimated_cost_usd: number; unpriced_calls: number; note: string }; previous: { calls: number; estimated_cost_usd: number } };
  by_platform?: { platform: string; incidents: number; open: number; distinct_failures: number; pipelines: number }[];
  repeat_pipelines?: SlaPipelineRow[];
  root_cause_quality?: { evidence_status: string; incidents: number }[];
  fix_coverage?: { repeating_failures: number; with_recorded_fix: number };
  now?: {
    open: number; open_critical_high: number; open_over_24h: number; open_over_7d: number; not_investigated: number;
    sla_breached_open: number; sla_at_risk: number; escalations_due: number; awaiting_approval: number;
  };
  at_risk?: SlaItem[];
  by_source?: { source: string; incidents: number }[];
  mttr_by_pipeline?: SlaPipelineRow[];
};

export type RemediationType = "notify_support" | "create_ticket" | "escalate" | "verify_configuration" | "retry_job";

export type RemediationAction = {
  id: string;
  incident_id: string;
  incident_title: string | null;
  action_type: RemediationType;
  label: string;
  params: Record<string, unknown>;
  reason: string;
  source: string;
  status: "proposed" | "approved" | "rejected" | "cancelled" | "executing" | "executed" | "failed" | "verified" | "verification_failed";
  requested_by: string | null;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  attempts: number;
  executed_at: string | null;
  result: Record<string, unknown>;
  error: string | null;
  verified_at: string | null;
  verification: Record<string, unknown>;
  ticket: string | null;
  created_at: string;
  requires_second_person: boolean;
  events: { kind: string; actor: string | null; details: Record<string, unknown>; at: string }[];
};

export type RemediationRecommendation = {
  action_type: RemediationType;
  label: string;
  params: Record<string, unknown>;
  reason: string;
  recommended: boolean;
  available: boolean;
  unavailable_reason: string | null;
  already_active: boolean;
};

export type RemediationSettings = {
  webhook_format: "slack" | "teams" | "generic";
  support_webhook_set: boolean;
  escalation_webhook_set: boolean;
  ticket_webhook_set: boolean;
  notify_auto_investigations: boolean;
  notify_repeats: boolean;
};

export type IngestionJob = {
  id: string;
  token_id: string | null;
  token_name: string | null;
  incident_title: string | null;
  filename: string | null;
  size_bytes: number;
  source_metadata: Record<string, string>;
  incident_id: string | null;
  duplicate_of_incident_id: string | null;
  status: string;
  status_label: string;
  status_detail: string | null;
  notified_at: string | null;
  notify_error: string | null;
  attempts: number;
  next_attempt_at: string | null;
  completed_at: string | null;
  created_at: string;
};

export type IngestionSummary = {
  by_status: Record<string, number>;
  status_labels: Record<string, string>;
  budget: { month_start: string; tokens_used: number; monthly_token_limit: number; remaining: number; exhausted: boolean };
  max_bytes: number;
  rate_per_minute: number;
  dedupe_hours: number;
  analysis_enabled: boolean;
  api_url?: string;
};

export type IngestionToken = {
  id: string;
  name: string;
  token_prefix: string;
  created_by_email: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  revoked_by_email: string | null;
};

export const api = {
  ingestionSummary: () => request<IngestionSummary>(`/api/ingestion/summary`),
  ingestionJobs: (params: Record<string, string>) =>
    request<{ items: IngestionJob[]; total: number }>(`/api/ingestion/jobs?${new URLSearchParams(params)}`),
  retryIngestion: (id: string) => request<IngestionJob>(`/api/ingestion/jobs/${id}/retry`, { method: "POST" }),
  ingestionTokens: () => request<IngestionToken[]>(`/api/ingestion/tokens`),
  createIngestionToken: (name: string) =>
    request<IngestionToken & { token: string }>(`/api/ingestion/tokens`, json({ name })),
  revokeIngestionToken: (id: string) => request<IngestionToken>(`/api/ingestion/tokens/${id}/revoke`, { method: "POST" }),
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
  rca: (id: string) => request<Rca>(`/api/incidents/${id}/rca`),
  recordValidation: (id: string, body: { check_key: string; outcome: ValidationOutcome; finding: string }) =>
    request<Rca>(`/api/incidents/${id}/validations`, json(body)),
  recordResolution: (id: string, body: ResolutionBody) => request<Rca>(`/api/incidents/${id}/resolution`, json(body)),
  knowledgeBase: (q: string, outcome: string) =>
    request<KnowledgeBase>(`/api/knowledge-base?${new URLSearchParams({ ...(q && { q }), ...(outcome && { outcome }) })}`),
  mappingDesign: (id: string) => request<MappingDesign>(`/api/incidents/${id}/mapping-design`),
  uploadMappingDefinition: (id: string, form: FormData) =>
    request<MappingDesign>(`/api/incidents/${id}/mapping-definition`, { method: "POST", body: form }),
  removeMappingDefinition: (id: string) => request<MappingDesign>(`/api/incidents/${id}/mapping-definition`, { method: "DELETE" }),
  mappings: (params: Record<string, string>) => request<MappingList>(`/api/v1/mappings?${new URLSearchParams(params)}`),
  mapping: (id: string) => request<MappingDetail>(`/api/v1/mappings/${id}`),
  mappingModel: (versionId: string) => request<MappingModel>(`/api/v1/mappings/versions/${versionId}/model`),
  mappingLineage: (versionId: string, transformation: string, port: string) =>
    request<MappingLineage>(`/api/v1/mappings/versions/${versionId}/lineage?${new URLSearchParams({ transformation, port })}`),
  repairRecommendation: (body: RepairRequest) => request<RepairDecision>(`/api/v1/repairs/recommendation`, json(body)),
  startRepair: (body: RepairRequest) => request<Repair>(`/api/v1/repairs`, json(body)),
  repairs: (params: Record<string, string>) => request<RepairList>(`/api/v1/repairs?${new URLSearchParams(params)}`),
  downloadRepairPackage: (id: string, filename: string) => download(`/api/v1/repairs/${id}/package`, filename),
  repair: (id: string) => request<Repair>(`/api/v1/repairs/${id}`),
  performance: (versionId: string) => request<PerformanceReport>(`/api/v1/mappings/versions/${versionId}/performance`),
  measurePerformance: (versionId: string, form: FormData) => request<PerformanceReport>(`/api/v1/mappings/versions/${versionId}/performance`, { method: "POST", body: form }),
  impact: (versionId: string, transformation: string) => request<ImpactReports>(`/api/v1/mappings/versions/${versionId}/impact?${new URLSearchParams({ transformation })}`),
  deployments: (params: Record<string, string>) => request<{ items: DeploymentRow[]; total: number }>(`/api/v1/deployments?${new URLSearchParams(params)}`),
  deployment: (id: string) => request<Deployment>(`/api/v1/deployments/${id}`),
  requestDeployment: (body: Record<string, unknown>) => request<Deployment>(`/api/v1/deployments`, json(body)),
  decideDeployment: (d: Deployment, what: "approve" | "reject", comment: string) =>
    request<Deployment>(`/api/v1/repairs/${d.repair_id}/${what}`, json({ deployment_id: d.id, sha256: d.sha256, comment })),
  startDeployment: (id: string, form: FormData) => request<Deployment>(`/api/v1/deployments/${id}/start`, { method: "POST", body: form }),
  addDeploymentResult: (id: string, form: FormData) => request<Deployment>(`/api/v1/deployments/${id}/result`, { method: "POST", body: form }),
  failDeployment: (id: string, reason: string) => request<Deployment>(`/api/v1/deployments/${id}/fail`, json({ reason })),
  cancelDeployment: (id: string, reason: string) => request<Deployment>(`/api/v1/deployments/${id}/cancel`, json({ reason })),
  rollbackPlan: (id: string) => request<RollbackPlan>(`/api/v1/deployments/${id}/rollback-plan`),
  downloadDeploymentFile: (id: string, which: string, filename: string) => download(`/api/v1/deployments/${id}/file?which=${which}`, filename),
  validations: (params: Record<string, string>) => request<ValidationList>(`/api/v1/validations?${new URLSearchParams(params)}`),
  validation: (repairId: string) => request<ValidationReport>(`/api/v1/repairs/${repairId}/validation`),
  validateRepair: (repairId: string) => request<ValidationReport>(`/api/v1/repairs/${repairId}/validate`, { method: "POST" }),
  addTestEvidence: (repairId: string, form: FormData) => request<ValidationReport>(`/api/v1/repairs/${repairId}/test`, { method: "POST", body: form }),
  regressionCases: (mappingId: string) => request<RegressionCase[]>(`/api/v1/mappings/${mappingId}/regression-cases`),
  addRegressionCase: (mappingId: string, body: RegressionCaseIn) => request<RegressionCase>(`/api/v1/mappings/${mappingId}/regression-cases`, json(body)),
  removeRegressionCase: (mappingId: string, id: string) => request<void>(`/api/v1/mappings/${mappingId}/regression-cases/${id}`, { method: "DELETE" }),
  uploadMapping: (form: FormData) => request<MappingUpload>(`/api/v1/mappings`, { method: "POST", body: form }),
  downloadMapping: (versionId: string, filename: string) => download(`/api/v1/mappings/versions/${versionId}/original`, filename),
  listAnalyses: (id: string) => request<Analysis[]>(`/api/incidents/${id}/analyses`),
  giveFeedback: (id: string, analysisId: string, body: { verdict: FeedbackVerdict; reason: string; tried: string; reinvestigate: boolean }) =>
    request<IncidentDetail>(`/api/incidents/${id}/analyses/${analysisId}/feedback`, json(body)),
  listConnectors: () => request<Connector[]>(`/api/connectors`),
  createConnector: (body: { name: string; login_url: string; username: string; secret_env?: string; password?: string }) =>
    request<Connector>(`/api/connectors`, json(body)),
  setConnectorPassword: (id: string, password: string) =>
    request<Connector>(`/api/connectors/${id}/credential`, json({ password }, "PUT")),
  deleteConnector: (id: string) => request<void>(`/api/connectors/${id}`, { method: "DELETE" }),
  testConnector: (id: string) =>
    request<{ ok: boolean; server_url?: string; error?: string }>(`/api/connectors/${id}/test`, { method: "POST" }),
  listActivity: (id: string) => request<ActivityEntry[]>(`/api/connectors/${id}/activity`),
  setAutoImport: (id: string, enabled: boolean, interval_minutes: number) =>
    request<Connector>(`/api/connectors/${id}/auto-import`, json({ enabled, interval_minutes }, "PUT")),
  pollNow: (id: string) => request<Connector>(`/api/connectors/${id}/poll`, { method: "POST" }),
  importJobs: (id: string, log_ids: string[]) => request<ImportResult[]>(`/api/connectors/${id}/import`, json({ log_ids })),

  authConfig: () => request<AuthConfig>(`/api/auth/config`),
  login: (email: string, password: string) =>
    request<{ access_token: string; expires_in: number; me: Me }>(`/api/auth/login`, json({ email, password })),
  me: () => request<Me>(`/api/auth/me`),
  logout: () => request<void>(`/api/auth/logout`, { method: "POST" }),
  changePassword: (current_password: string, new_password: string) =>
    request<void>(`/api/auth/password`, json({ current_password, new_password })),
  ssoLoginUrl: (email?: string) => `${API_URL}/api/auth/oidc/login${email ? `?${new URLSearchParams({ email })}` : ""}`,
  getSso: () => request<SsoSettings>(`/api/admin/sso`),
  putSso: (body: Record<string, unknown>) => request<SsoSettings>(`/api/admin/sso`, json(body, "PUT")),
  deleteSso: () => request<void>(`/api/admin/sso`, { method: "DELETE" }),
  testSso: () => request<{ ok: boolean; error: string | null }>(`/api/admin/sso/test`, { method: "POST" }),

  register: (body: { email: string; full_name: string; organisation: string; password: string; confirm_password: string }) =>
    request<{ status: "received"; message: string }>(`/api/auth/register`, json(body)),
  forgotPassword: (email: string) =>
    request<{ status: "received"; message: string }>(`/api/auth/password-reset/request`, json({ email })),
  resetPassword: (token: string, password: string, confirm_password: string) =>
    request<void>(`/api/auth/password-reset/confirm`, json({ token, password, confirm_password })),
  emailStatus: () => request<EmailStatus>(`/api/admin/email-status`),
  sendTestEmail: () => request<EmailStatus>(`/api/admin/email-test`, { method: "POST" }),
  listRegistrations: (status = "pending") => request<RegistrationRequest[]>(`/api/admin/registrations?status=${status}`),
  approveRegistration: (id: string, body: { role: string; tenant_id?: string; new_tenant?: { name: string; slug: string } }) =>
    request<RegistrationRequest>(`/api/admin/registrations/${id}/approve`, json(body)),
  rejectRegistration: (id: string, note = "") =>
    request<RegistrationRequest>(`/api/admin/registrations/${id}/reject`, json({ note })),

  listTenants: () => request<Tenant[]>(`/api/admin/tenants`),
  createTenant: (body: { name: string; slug: string }) => request<Tenant>(`/api/admin/tenants`, json(body)),
  updateTenant: (id: string, body: { name?: string; is_active?: boolean }) =>
    request<Tenant>(`/api/admin/tenants/${id}`, json(body, "PATCH")),
  listUsers: () => request<User[]>(`/api/admin/users`),
  createUser: (body: { email: string; full_name: string; role: string; password?: string }) =>
    request<User>(`/api/admin/users`, json(body)),
  updateUser: (id: string, body: { full_name?: string; role?: string; is_active?: boolean }) =>
    request<User>(`/api/admin/users/${id}`, json(body, "PATCH")),
  setUserPassword: (id: string, password: string) => request<void>(`/api/admin/users/${id}/password`, json({ password })),
  overview: (days: number) => request<Overview>(`/api/dashboard/overview?days=${days}`),
  aiUsage: (days: number, allTenants: boolean) =>
    request<AIUsage>(`/api/dashboard/ai-usage?days=${days}${allTenants ? "&all_tenants=true" : ""}`),
  reportTypes: () => request<ReportType[]>(`/api/reports`),
  reportPreview: (key: string, params: Record<string, string>) =>
    request<ReportDoc>(`/api/reports/${key}?${new URLSearchParams({ ...params, format: "json" })}`),
  downloadOriginal: (id: string, format: string) => download(`/api/incidents/${id}/original`, `original.${format}`),
  downloadReport: (key: string, params: Record<string, string>, format: "pdf" | "csv") =>
    download(`/api/reports/${key}?${new URLSearchParams({ ...params, format })}`, `crosssight-${key}.${format}`),
  listAudit: (params: Record<string, string>) =>
    request<{ items: AuditEntry[]; total: number }>(`/api/audit-logs?${new URLSearchParams(params)}`),
  investigations: (params: Record<string, string>) =>
    request<InvestigationList>(`/api/investigations?${new URLSearchParams(params)}`),
  pipelines: (days: number, q: string) =>
    request<{ items: PipelineRow[]; incidents_without_pipeline_name: number; note: string }>(
      `/api/pipelines?${new URLSearchParams({ days: String(days), ...(q ? { q } : {}) })}`,
    ),
  pipelineDetail: (name: string, platform: string, days: number) =>
    request<PipelineDetail>(`/api/pipelines/detail?${new URLSearchParams({ name, platform, days: String(days) })}`),
  intelligence: (days: number) => request<Intelligence>(`/api/intelligence?days=${days}`),
  executive: (view: ExecView, days: number) => request<Executive>(`/api/dashboard/executive?view=${view}&days=${days}`),
  errorPatterns: (days: number) =>
    request<{ window: { days: number }; items: ErrorPatternRow[]; definitions: Record<string, string> }>(`/api/intelligence/patterns?days=${days}`),
  errorPattern: (code: string, days: number) =>
    request<ErrorPattern>(`/api/intelligence/patterns/detail?${new URLSearchParams({ code, days: String(days) })}`),
  slaPolicies: () => request<SlaPolicy[]>(`/api/sla/policies`),
  createSlaPolicy: (body: SlaPolicyIn) => request<SlaPolicy>(`/api/sla/policies`, json(body)),
  updateSlaPolicy: (id: string, body: SlaPolicyIn) => request<SlaPolicy>(`/api/sla/policies/${id}`, json(body, "PUT")),
  deleteSlaPolicy: (id: string) => request<void>(`/api/sla/policies/${id}`, { method: "DELETE" }),
  slaSummary: (days: number) => request<SlaSummary>(`/api/sla/summary?days=${days}`),
  incidentSla: (id: string) => request<IncidentSla>(`/api/sla/incidents/${id}`),
  setIncidentTimeline: (id: string, body: { failed_at?: string | null; recovered_at?: string | null }) =>
    request<IncidentSla>(`/api/sla/incidents/${id}/timeline`, json(body, "PUT")),
  remediationActions: (params: Record<string, string>) =>
    request<{ items: RemediationAction[]; counts: Record<string, number> }>(`/api/remediation/actions?${new URLSearchParams(params)}`),
  remediationRecommendations: (incidentId: string) =>
    request<{ items: RemediationRecommendation[]; note: string }>(`/api/remediation/incidents/${incidentId}/recommendations`),
  proposeRemediation: (body: { incident_id: string; action_type: RemediationType; params: Record<string, unknown>; reason: string; source: string }) =>
    request<RemediationAction>(`/api/remediation/actions`, json(body)),
  remediationStep: (id: string, step: "approve" | "reject" | "cancel" | "rerun" | "verify", body: Record<string, unknown> = {}) =>
    request<RemediationAction>(`/api/remediation/actions/${id}/${step}`, json(body)),
  remediationSettings: () => request<RemediationSettings>(`/api/remediation/settings`),
  saveRemediationSettings: (body: Record<string, unknown>) => request<RemediationSettings>(`/api/remediation/settings`, json(body, "PUT")),
  testRemediationWebhook: (channel: string) =>
    request<{ ok: boolean; error: string | null }>(`/api/remediation/settings/test?channel=${channel}`, { method: "POST" }),
  assistantUsage: () => request<AssistantUsage>(`/api/assistant/usage`),
  assistantConversations: () => request<AssistantConversation[]>(`/api/assistant/conversations`),
  assistantConversation: (id: string) =>
    request<AssistantConversation & { messages: AssistantMessage[] }>(`/api/assistant/conversations/${id}`),
  deleteAssistantConversation: (id: string) => request<void>(`/api/assistant/conversations/${id}`, { method: "DELETE" }),
  askAssistant: (question: string, conversationId: string | null, incidentId: string | null = null) =>
    request<{ conversation: AssistantConversation; message: AssistantMessage; usage: AssistantUsage }>(
      `/api/assistant/ask`, json({ question, conversation_id: conversationId, incident_id: incidentId })),
  copilotConversations: (incidentId: string) =>
    request<AssistantConversation[]>(`/api/assistant/conversations?incident_id=${incidentId}`),
  assistantLimits: () =>
    request<{ default_monthly_tokens: number; tenants: (AssistantUsage & { tenant_id: string; tenant_name: string })[] }>(`/api/assistant/limits`),
  setAssistantLimit: (tenantId: string, limit: number | null) =>
    request<AssistantUsage>(`/api/assistant/limits/${tenantId}`, json({ monthly_token_limit: limit }, "PUT")),
  explainImpact: (id: string) => request<IncidentSla>(`/api/sla/incidents/${id}/explain`, { method: "POST" }),
};

export const label = (s: string | null | undefined) => (s ? s.replaceAll("_", " ") : "");
