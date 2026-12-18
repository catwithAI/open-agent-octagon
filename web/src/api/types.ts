export interface Health {
  ok: boolean;
  display_only: boolean;
}

export interface EnvDimension {
  name: string;
  weight: number;
  description?: string;
  role?: string;
  method?: string;
}

export interface EnvSummary {
  name: string;
  description: string;
  category: string;
  task_count: number;
  tool_count: number;
  pass_threshold: number | null;
  dimensions: EnvDimension[];
  available: boolean;
  load_error: string | null;
  prerequisite_warnings: string[];
  multi_turn: boolean;
}

export interface TaskSummary {
  id: string;
  prompt: string;
  timeout_seconds: number;
  multi_turn: boolean;
}

export interface EnvMeta {
  name: string;
  meta: Record<string, unknown>;
  meta_yaml: string;
}

export interface InputFile {
  path: string;
  size: number;
  too_large: boolean;
}

export interface AgentInfo {
  name: string;
  available: boolean;
  reason?: string;
  version?: string;
  default_model?: string;
}

export interface AttemptSummary {
  id: string;
  agent: string;
  model: string;
  status: string;
  durationMs: number | null;
  costUsd: number | null;
  score: number | null;
  error: string | null;
  wireStatus: string | null;
  modelIntegrity: string | null;
}

export interface RunSummary {
  id: string;
  envName: string;
  taskId: string;
  status: string;
  createdAt: string | null;
  agent: string;
  model: string;
  attempts: AttemptSummary[];
  durationMs: number | null;
  costUsd: number | null;
}

export interface RunDetail extends RunSummary {
  attempts: AttemptSummary[];
}

export interface WireSummary {
  coverage: string;
  manifest_status?: string | null;
  claims_checked: number;
  unverified_claims: number;
  security_events: Array<Record<string, unknown>>;
}

export interface Provenance {
  schema_version?: string;
  env_dir_hash?: string | null;
  task_hash?: string | null;
  input_snapshot_ref?: string | null;
  agent?: string | null;
  agent_cli_version?: string | null;
  model_declared?: string | null;
  model_verified?: string | null;
  model_integrity?: string | null;
  [key: string]: unknown;
}

export interface EvidenceBundle {
  schema_version?: string;
  attempt_id?: string;
  run_id?: string;
  execution_status?: string;
  failure_kind?: string | null;
  provenance?: Provenance;
  evidence?: {
    atif_uri?: string | null;
    artifacts_dir?: string | null;
    artifacts_manifest_hash?: string | null;
    wire_summary?: WireSummary;
  };
  wire_summary?: WireSummary;
  cost?: {
    source?: string;
    status?: string;
    total_usd?: number | null;
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    duration_seconds?: number | null;
  };
  [key: string]: unknown;
}

export interface HardGate {
  id: string;
  layer: string;
  status: string;
  probe_certified: boolean;
  detail?: string | null;
}

export interface SoftFinding {
  id: string;
  layer: string;
  severity: string;
  detail: string;
  score_hint?: number | null;
}

export interface RequestedChange {
  priority: string;
  area: string;
  problem: string;
  request: string;
  acceptance_signal: string;
}

export interface BaselineDiff {
  baseline_verdict_id: string;
  gate_regressions?: string[];
  first_divergence_step?: number | null;
  cost_delta_usd?: number | null;
  duration_delta_seconds?: number | null;
}

export interface Verdict {
  schema_version?: string;
  verdict_id?: string;
  attempt_id?: string;
  decision?: string;
  decision_reason?: string;
  provenance?: Provenance;
  hard_gates?: HardGate[];
  soft_findings?: SoftFinding[];
  requested_changes?: RequestedChange[];
  diff_vs_baseline?: BaselineDiff | null;
  replay_cmd?: string;
  [key: string]: unknown;
}

export interface AttemptScore {
  dimension: string;
  value: number;
  detail: string;
  scored_at: string | null;
}

export interface AgentStatBucket {
  input_tokens?: number | null;
  output_tokens?: number | null;
  tool_call_count?: number | null;
  thinking_count?: number | null;
  [key: string]: unknown;
}

export interface ArtifactSyncRef {
  error?: string | null;
  errors?: string[] | null;
  status?: string | null;
  path?: string | null;
  priority_missing?: string[] | null;
  [key: string]: unknown;
}

export interface AttemptExternalRefs {
  agent_stats?: Record<string, AgentStatBucket>;
  artifact_sync?: ArtifactSyncRef | null;
  blade_base_url?: string | null;
  blade_session_id?: string | null;
  model_used?: string | null;
  [key: string]: unknown;
}

export interface AttemptTokenUsage {
  input_tokens?: number | null;
  output_tokens?: number | null;
  cache_read_tokens?: number | null;
  cache_write_tokens?: number | null;
  reasoning_tokens?: number | null;
  [key: string]: unknown;
}

export interface AttemptCost {
  total_usd?: number | null;
  source?: string | null;
  priced?: boolean | null;
  is_estimate?: boolean;
  breakdown?: unknown;
  [key: string]: unknown;
}

export interface AttemptDetail {
  id: string;
  runId: string;
  taskId: string;
  envName: string;
  agentName: string;
  model: string;
  modelUsed: string | null;
  status: string;
  currentStage: string | null;
  scoreTotal: number | null;
  durationMs: number | null;
  costEstimate: number | null;
  costUsd: number | null;
  errorCode: string | null;
  errorMessage: string | null;
  failureKind: string | null;
  scores: AttemptScore[];
  externalRefs: AttemptExternalRefs;
  tokenUsage: AttemptTokenUsage;
  cost: AttemptCost;
  toolCallCount: number;
  thinkingCount: number;
  eventCount: number;
  modelIntegrity: string | null;
}

export interface JudgeRunDimension {
  dimension: string;
  value: number;
  detail: string;
}

export interface JudgeRun {
  id: string;
  scoreRevision: number | null;
  scoreTotal: number;
  status: string;
  dimensions: JudgeRunDimension[];
  judgeModel: string | null;
  rubricVersion: string | null;
  createdAt: string | null;
}

export interface ArtifactFile {
  path: string;
  name?: string;
  size: number;
  type?: string;
  mediaType?: string;
}

export interface ArtifactTreeNode {
  name: string;
  path: string;
  dirs: ArtifactTreeNode[];
  files: ArtifactFile[];
  file_count: number;
  total_size: number;
  truncated?: boolean;
}

export interface ArtifactTree {
  root: ArtifactTreeNode;
  files: ArtifactFile[];
  fileCount: number;
  totalSize: number;
  truncated: boolean;
}

export interface ArtifactPreviewArtifact {
  ref: string;
  name: string;
  size: number;
  media_type?: string;
  type?: string;
}

export interface ArtifactPreviewElement {
  kind: string;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  text?: string;
  role?: string | null;
  fill?: string | null;
  font_size?: number | null;
  data_uri?: string;
  rows?: string[][];
  [key: string]: unknown;
}

export interface ArtifactPreviewSlide {
  number: number;
  elements: ArtifactPreviewElement[];
  notes?: string | null;
  rendered_image_data_uri?: string | null;
}

export interface ArtifactPreviewRun {
  text: string;
  bold?: boolean;
  italic?: boolean;
  href?: string | null;
}

export interface ArtifactPreviewBlock {
  kind: string;
  text?: string;
  heading?: number | null;
  style?: string | null;
  list_item?: boolean;
  runs?: ArtifactPreviewRun[];
  rows?: Array<Array<{ text?: string; blocks?: ArtifactPreviewBlock[] }>>;
  [key: string]: unknown;
}

export interface ArtifactPreviewCell {
  ref: string;
  row: number;
  column: number;
  value?: unknown;
  display_value?: unknown;
  raw_value?: unknown;
  formula?: string | null;
  [key: string]: unknown;
}

export interface ArtifactPreviewSheet {
  name: string;
  rows: Array<{
    index: number;
    hidden?: boolean;
    cells: ArtifactPreviewCell[];
  }>;
  truncated?: boolean;
  dimension?: string | null;
  [key: string]: unknown;
}

export interface ArtifactPreviewContent {
  kind?: string;
  slides?: ArtifactPreviewSlide[];
  blocks?: ArtifactPreviewBlock[];
  headers?: ArtifactPreviewBlock[];
  footers?: ArtifactPreviewBlock[];
  sheets?: ArtifactPreviewSheet[];
  width?: number;
  height?: number;
  aspect_ratio?: number;
  truncated?: boolean;
  [key: string]: unknown;
}

export interface ArtifactPreview {
  version?: string;
  artifact?: ArtifactPreviewArtifact;
  status?: string;
  counts?: Record<string, number | null>;
  renderer?: { name?: string; version?: string };
  error?: { code?: string; message?: string; transient?: boolean } | null;
  poll_after_ms?: number | null;
  capability_gaps?: string[];
  content?: ArtifactPreviewContent | null;
}

export interface AssetSpec {
  kind: string;
  source: string;
  asset_id: string;
  snapshot_hash: string;
}

export interface AtifContentPart {
  type?: string;
  text?: string;
}

export interface AtifStep {
  step_id?: number;
  timestamp?: string;
  source?: string;
  message?: string | AtifContentPart[];
  reasoning_content?: string | null;
  tool_calls?: Array<Record<string, unknown>> | null;
  observation?: {
    results?: Array<Record<string, unknown>>;
  } | null;
  metrics?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export interface AttemptEvent {
  kind?: string;
  type?: string;
  seq?: number;
  timestamp?: string;
  ts?: string | number;
  source?: string;
  raw?: {
    type?: string;
    payload?: Record<string, unknown>;
    [key: string]: unknown;
  };
  payload?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface AtifPayload {
  status?: string;
  reason?: string;
  attempt_id?: string;
  trajectory?: {
    schema_version?: string;
    steps?: AtifStep[];
    [key: string]: unknown;
  };
  steps?: AtifStep[];
  schema_version?: string;
  [key: string]: unknown;
}

export interface RunSpec {
  schema_version: 'octagon-run-spec-v1';
  run_id: string;
  target: {
    agent: string;
    model: string;
    policy_mode: 'eval_unrestricted' | 'prod_sandbox';
  };
  env_ref: {
    name: string;
    version: string;
    task_ids: string[];
  };
  assets: AssetSpec[];
  budget: {
    timeout_seconds?: number;
    max_cost_usd?: number;
    repeats: number;
  };
  metadata: Record<string, unknown>;
}