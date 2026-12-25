export type DispatchMode = 'auto' | 'manual';
export type SwarmIntensity = 'off' | 'light' | 'standard' | 'turbo';
export interface SwarmConfig {
  intensity: SwarmIntensity;
  max_concurrency: number;
  strict_file_lock: boolean;
}
export interface SwarmSummary {
  swarm_id: string;
  conversation_id?: string | null;
  repo_root?: string | null;
  intensity?: SwarmIntensity;
  status: string;
  total_jobs: number;
  counts: Record<string, number>;
  job_ids: string[];
  non_cache_tokens: number;
  cache_read_tokens: number;
  changed_files_count: number;
  can_stop: boolean;
  can_apply: boolean;
  can_undo: boolean;
  can_discard: boolean;
  created_at?: number | null;
  updated_at?: number | null;
  total_added?: number;
  total_deleted?: number;
  out_of_scope_count?: number;
  static_check_failed_count?: number;
  acceptance_failed_count?: number;
  acceptance_needs_verify_count?: number;
  risk_flags?: string[];
}
export type DelegationLevel = 'conservative' | 'balanced' | 'aggressive' | 'max';
export type AcceptancePolicy = 'fast' | 'standard' | 'strict' | 'auto';
export interface AcceptanceRisk {
  policy: AcceptancePolicy | string;
  effective_policy: AcceptancePolicy | string;
  risk_level: 'low' | 'medium' | 'high' | string;
  requires_review_before_apply: boolean;
  core_files_count?: number;
  impact_files_count?: number;
  total_changed_lines?: number;
  reasons?: string[];
}
export type ViewMode = 'minimal' | 'monitor';
export type ApplyPolicy = 'review' | 'auto_apply';
export interface RouteTarget {
  backend: string;
  model: string;
}
export interface RoutingConfig {
  cheap: RouteTarget;
  strong: RouteTarget;
  ro: RouteTarget;
}
export interface LimitsConfig {
  idle_timeout_sec: number;
  default_timeout_sec: number;
  max_steps?: number;
  headless_preamble?: boolean;
  worktree_base?: 'workspace' | 'head';
}
export type JobStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'failed'
  | 'timed_out'
  | 'stopped'
  | 'applied'
  | 'reverted'
  | 'discarded';

export interface BackendModels {
  cheap: string;
  strong: string;
}

export interface BackendSummary {
  name: string;
  type: string;
  enabled: boolean;
  available: boolean;
  resolved_command: string | null;
  models: BackendModels;
  default_model?: string;
  warm_session_ttl_min?: number;
  mode_options: Record<string, unknown>;
  env_present: Record<string, boolean>;
  reason: string | null;
}

export interface SecretStatusItem {
  configured: boolean;
  source: 'env' | 'vault' | 'none' | string;
}

export interface SecretSpec {
  key: string;
  label: string;
  required_for_headless?: boolean;
  hint?: string;
}

export interface AdapterOptionChoice {
  value: string;
  label: string;
}

export interface AdapterOptionSpec {
  key: string;
  label: string;
  kind: 'boolean' | 'select' | 'combobox' | 'text' | string;
  default?: unknown;
  choices?: AdapterOptionChoice[];
  placeholder?: string;
  hint?: string;
}

export interface AdapterUiSchema {
  type: string;
  display_name: string;
  options: AdapterOptionSpec[];
  secrets: SecretSpec[];
}

export interface JobUsage {
  input_tokens?: number;
  output_tokens?: number;
  reasoning_tokens?: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  total_tokens?: number;
  cost?: number;
  output_tps?: number | null;
  cache_hit_rate?: number | null;
}

export interface JobActivity {
  step?: number | null;
  kind: string;
  title: string;
  detail?: string;
  ts?: number | null;
}

export interface LogEvent {
  index: number;
  kind: 'step' | 'thinking' | 'tool' | 'text' | 'error' | 'status' | string;
  title: string;
  detail?: string;
  step?: number | null;
  timestamp_ms?: number | null;
  tokens?: { input?: number; output?: number; reasoning?: number } | null;
}

export interface TurnoutErrorPayload {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ChangeFingerprintFile {
  path: string;
  op: string;
  added: number;
  deleted: number;
  binary?: boolean;
}

export interface ChangeFingerprint {
  files_changed: number;
  total_added: number;
  total_deleted: number;
  files: ChangeFingerprintFile[];
  flags: string[];
  out_of_scope_files: string[];
  truncated_files?: number;
}

export interface StaticCheckIssue {
  path: string;
  kind: 'conflict_marker' | 'python_syntax' | 'json_syntax' | string;
  line: number;
  message: string;
}

export interface StaticCheckResult {
  passed: boolean;
  checked_files: number;
  issues: StaticCheckIssue[];
  truncated_issues?: number;
}

export interface ImpactFile {
  path: string;
  symbols: string[];
  hits: number;
}

export interface ImpactMap {
  changed_symbols: string[];
  impacted_files: ImpactFile[];
  total_impacted_files: number;
  truncated: number;
}

export type AcceptanceItemStatus = 'pass' | 'fail' | 'unverified';
export type AcceptanceVerdict = 'pass' | 'fail' | 'needs_verify' | 'self_reported';

export interface AcceptanceItem {
  index: number;
  criterion: string;
  status: AcceptanceItemStatus;
  evidence: string;
}

export interface AcceptanceReport {
  source: 'independent_review' | 'self_check';
  verdict: AcceptanceVerdict;
  review_job_id?: string | null;
  total_criteria: number;
  passed_count: number;
  failed_count: number;
  unverified_count: number;
  blocker_count: number;
  minor_count: number;
  blockers: string[];
  items: AcceptanceItem[];
}

export interface JobRecord {
  job_id: string;
  status: JobStatus;
  backend: string;
  model?: string;
  tier?: 'cheap' | 'strong' | string;
  mode?: 'ro' | 'rw' | string;
  task_type?: string | null;
  cwd?: string;
  prompt?: string;
  prompt_preview?: string;
  assembled_prompt?: string;
  prompt_files?: string[];
  prompt_context?: string;
  prompt_verify?: string;
  has_full_prompt?: boolean;
  current_activity?: string;
  recent_activities?: JobActivity[];
  session_id?: string | null;
  conversation_id?: string | null;
  swarm_id?: string | null;
  repo_root?: string | null;
  created_at?: number;
  started_at?: number;
  finished_at?: number;
  duration_ms?: number | null;
  exit_code?: number | null;
  use_worktree?: boolean;
  worktree_base?: string | null;
  worktree_path?: string | null;
  changed_files?: string[];
  summary?: string;
  warning?: string | null;
  error?: TurnoutErrorPayload | null;
  usage?: JobUsage | null;
  applied_at?: number | null;
  reverted_at?: number | null;
  snapshot_id?: string | null;
  snapshot_path?: string | null;
  can_apply?: boolean;
  can_undo?: boolean;
  can_discard?: boolean;
  auto_applied?: boolean;
  partial_changes?: boolean;
  steps_count?: number;
  last_activity_at?: number | null;
  timeout_reason?: string | null;
  termination_reason?: string | null;
  has_recoverable_changes?: boolean;
  cache_hit_rate?: number | null;
  change_fingerprint?: ChangeFingerprint | null;
  out_of_scope_files?: string[];
  static_check?: StaticCheckResult | null;
  error_code?: string | null;
  out_of_scope_override?: boolean;
  static_check_override?: boolean;
  prompt_criteria?: string[];
  target_job_id?: string | null;
  review_job_id?: string | null;
  impact_map?: ImpactMap | null;
  acceptance_report?: AcceptanceReport | null;
  acceptance_risk?: AcceptanceRisk | null;
}

export interface SecretSlot {
  id: string;
  backend: string;
  env_key: string;
  label: string;
  active: boolean;
  configured: boolean;
  source: 'vault';
  updated_at?: number;
}

export interface UiStateResponse {
  dispatch_mode: DispatchMode;
  delegation_level?: DelegationLevel;
  apply_policy?: ApplyPolicy;
  acceptance_policy?: AcceptancePolicy;
  routing?: RoutingConfig;
  limits?: LimitsConfig;
  swarm?: SwarmConfig;
  swarms?: SwarmSummary[];
  view_mode: ViewMode;
  default_backend: string;
  host_conversation_id?: string | null;
  active_conversation_id?: string | null;
  active_repo_root?: string | null;
  conversations?: ConversationSummary[];
  workspaces?: WorkspaceSummary[];
  backends: BackendSummary[];
  secrets: Record<string, SecretStatusItem>;
  secret_slots?: SecretSlot[];
  supports_secret_slots?: boolean;
  adapter_schemas?: Record<string, AdapterUiSchema>;
  secret_specs?: SecretSpec[];
  jobs: JobRecord[];
  selected: JobRecord | null;
  server_now?: number;
}

export interface ConversationSummary {
  conversation_id: string;
  count: number;
  last_at: number;
  repo_root?: string | null;
  workspace_root?: string | null;
  title_hint?: string | null;
  title?: string | null;
}

export interface WorkspaceSummary {
  repo_root: string;
  name: string;
  count: number;
  last_at: number;
}

export interface TailChunkResponse {
  job_id: string;
  offset: number;
  next_offset: number;
  size: number;
  eof?: boolean;
  chunk: string;
  status: JobStatus;
  events?: LogEvent[];
}

export interface DiffResponse {
  job_id: string;
  changed_files: string[];
  diff: string;
  truncated?: boolean;
  worktree_active?: boolean;
}

export interface ModelsResponse {
  backend: string;
  models: string[];
  source: string;
  note?: string;
  secrets?: Record<string, SecretStatusItem>;
  secret_slots?: SecretSlot[];
}

export interface SaveSettingsArgs {
  default_backend?: string;
  default_model?: string;
  backend?: string;
  enabled?: boolean;
  cheap_model?: string;
  strong_model?: string;
  warm_session_ttl_min?: number;
  mode_options?: Record<string, unknown>;
  routing?: Partial<Record<'cheap' | 'strong' | 'ro', RouteTarget | string>>;
  limits?: Partial<LimitsConfig>;
  swarm?: Partial<SwarmConfig>;
  secret_action?: 'add' | 'update' | 'activate' | 'delete';
  secret_id?: string;
  secret_backend?: string;
  secret_label?: string;
  secret_key?: string;
  secret_value?: string;
  clear_secret_key?: string;
}

export interface ActionConflictError {
  code: string;
  message: string;
  conflicts?: string[];
  details?: Record<string, unknown>;
}
