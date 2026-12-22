export type AssetKind = "skill" | "solution" | "plugin" | "miniapp";

export type VerdictDecision = "pass" | "warn" | "block" | "infra_error";

export interface StudioAsset {
  id: string;
  kind: AssetKind | string;
  asset_id: string;
  name: string;
  source: string;
  source_revision: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  snapshots?: AssetSnapshotSummary[];
}

export interface ModelPassSummary {
  agent: string;
  model: string;
  policy_mode: string;
  runs: number;
  passed_runs: number;
  infra_runs: number;
  capability_runs: number;
  pass_rate: number | null;
  avg_decision_score: number | null;
}

export interface BenchmarkSummary {
  benchmark_id: string;
  status: string;
  mode: string | null;
  parent_benchmark_id: string | null;
  env_ref?: BenchmarkEnvRef | null;
  metadata?: Record<string, unknown>;
  created_at: string | null;
  completed_at: string | null;
  total_runs: number;
  passed_runs: number;
  infra_runs: number;
  capability_runs: number;
  pass_rate: number | null;
  avg_decision_score: number | null;
  per_model: ModelPassSummary[];
  /** 本次评测登记的问题汇总（P0 / P1 / P2）；旧快照可能没有该字段。 */
  issue_counts?: IssueCounts;
}

export interface AssetSnapshotSummary {
  snapshot_hash: string;
  source_revision: string | null;
  size_bytes: number;
  created_at: string;
  parent_snapshot_hash: string | null;
  note: string | null;
  latest_benchmark: BenchmarkSummary | null;
  latest_benchmark_id: string | null;
}

export interface SnapshotFile {
  path: string;
  content: string;
  encoding?: string;
  executable?: boolean;
}

export interface SnapshotContent {
  files?: SnapshotFile[];
  [key: string]: unknown;
}

export interface Snapshot {
  snapshot_hash: string;
  studio_asset_id: string | null;
  kind: string;
  asset_id: string;
  source: string;
  source_revision: string | null;
  content: SnapshotContent;
  size_bytes: number;
  created_at: string;
  parent_snapshot_hash: string | null;
  note: string | null;
}

export interface SnapshotCreateBody {
  content: SnapshotContent;
  parent_snapshot_hash?: string;
  note?: string;
  source_revision?: string;
  expected_hash?: string;
}

export interface ZipImportBody {
  filename: string;
  zip_base64: string;
  parent_snapshot_hash?: string;
  note?: string;
}

/* ---------- Prompt-First 常用测试用例 ---------- */

export interface TestCase {
  id: string;
  asset_pk: string;
  name: string;
  prompt: string;
  expected_checks: string[];
  created_at: string;
  updated_at: string;
}

export interface TestCaseCreateBody {
  name?: string;
  prompt: string;
  expected_checks?: string[];
}

export interface TestCaseList {
  items: TestCase[];
  count: number;
}

export interface DiffFileEntry {
  path: string;
  status: "added" | "removed" | "modified";
  binary: boolean;
  left_lines: number | null;
  right_lines: number | null;
  unified_diff: string;
}

export interface SnapshotDiff {
  left: { snapshot_hash: string | null };
  right: { snapshot_hash: string | null };
  summary: {
    added: number;
    removed: number;
    modified: number;
    unchanged: number;
    changed: number;
    left_files: number;
    right_files: number;
  };
  added: string[];
  removed: string[];
  modified: string[];
  files: DiffFileEntry[];
  unified_diff: string;
}

export interface Capabilities {
  service?: string;
  version?: string;
  supported_agents?: string[];
  asset_kinds?: string[];
  kernel_web_base_url?: string;
  benchmark_modes?: string[];
}

export interface KernelEnvTask {
  id?: string;
  name?: string;
  title?: string;
}

export interface KernelEnv {
  name: string;
  version?: string;
  description?: string;
  category?: string;
  task_count?: number;
  tasks?: KernelEnvTask[];
  available?: boolean;
  load_error?: string | null;
}

export interface KernelModel {
  id?: string;
  model?: string;
  name?: string;
  label?: string;
  provider?: string;
  tier?: string;
  description?: string;
  available?: boolean;
}

export interface KernelCatalog<T> {
  items: T[];
  count: number;
  kernel_web_base_url?: string;
}

export interface BenchmarkTargetRef {
  agent: string;
  model: string;
  policy_mode: string;
}

export interface ObservationCost {
  source?: string | null;
  status?: string | null;
  total_usd?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  duration_seconds?: number | null;
}

export interface ObservationEvidence {
  run_id?: string;
  attempt_id?: string;
  execution_status?: string;
  failure_kind?: string | null;
  cost?: ObservationCost;
  [key: string]: unknown;
}

export interface ObservationGate {
  id: string;
  layer?: string | null;
  status?: string;
  detail?: string | null;
  probe_certified?: boolean;
}

export interface ObservationSoftFinding {
  id?: string;
  severity?: string;
  detail?: string;
  layer?: string;
  [key: string]: unknown;
}

export interface RequestedChange {
  priority?: string;
  area?: string;
  problem?: string;
  request?: string;
  acceptance_signal?: string;
}

export interface ObservationVerdict {
  verdict_id?: string;
  attempt_id?: string;
  decision?: VerdictDecision | string;
  decision_reason?: string;
  hard_gates?: ObservationGate[];
  soft_findings?: ObservationSoftFinding[];
  requested_changes?: RequestedChange[];
  replay_cmd?: string;
  [key: string]: unknown;
}

export interface ObservationSide {
  run_id?: string | null;
  attempt_id?: string | null;
  baseline_attempt_id?: string | null;
  evidence?: ObservationEvidence;
  verdict?: ObservationVerdict;
}

export interface BenchmarkObservation {
  index: number;
  repeat: number;
  agent: string;
  model: string;
  policy_mode: string;
  mode?: string;
  control?: ObservationSide | null;
  treatment: ObservationSide;
}

export interface ProgressRun {
  repeat: number;
  role?: string;
  run_id?: string | null;
  attempt_id?: string | null;
  control_attempt_id?: string | null;
  status?: string;
  decision?: string | null;
}

export interface ProgressTarget {
  index: number;
  agent: string;
  model: string;
  policy_mode: string;
  status: "pending" | "running" | "completed" | "failed" | string;
  run_id?: string | null;
  attempt_ids?: string[];
  control_run_id?: string | null;
  control_attempt_ids?: string[];
  runs?: ProgressRun[];
  error?: { code?: string | null; message?: string | null } | null;
}

export interface BenchmarkProgress {
  mode: string;
  repeats: number;
  total_targets: number;
  completed_targets: number;
  failed_targets: number;
  running_targets: number;
  pending_targets: number;
  targets: ProgressTarget[];
}

export interface BenchmarkBudget {
  timeout_seconds: number;
  max_cost_usd: number;
  repeats: number;
}

export interface BenchmarkEnvRef {
  name: string;
  version: string;
  task_ids: string[];
}

export interface Benchmark {
  benchmark_id: string;
  status: "running" | "completed" | "failed" | string;
  mode?: string | null;
  async_mode?: boolean;
  parent_benchmark_id?: string | null;
  asset?: {
    studio_asset_id: string;
    kind: string;
    asset_id: string;
    name: string;
    source?: string;
    source_revision?: string | null;
  };
  studio_asset_id?: string;
  snapshot_hash: string;
  run_spec_hash?: string;
  env_ref?: BenchmarkEnvRef;
  budget?: BenchmarkBudget;
  targets?: BenchmarkTargetRef[];
  observations?: BenchmarkObservation[];
  progress?: BenchmarkProgress | null;
  metadata?: Record<string, unknown>;
  request?: {
    env_ref?: BenchmarkEnvRef | null;
    targets?: BenchmarkTargetRef[];
    budget?: BenchmarkBudget;
    metadata?: Record<string, unknown>;
    prompt?: string | null;
    [key: string]: unknown;
  };
  error?: {
    code?: string | null;
    message?: string | null;
    status_code?: number | null;
  } | null;
  retest?: {
    parent_benchmark_id?: string;
    scope?: string;
    fallback_used?: boolean;
    repeats?: number;
    selected_targets?: BenchmarkTargetRef[];
  };
  created_at?: string;
  completed_at?: string | null;
}

export interface BenchmarkCreateBody {
  asset_id: string;
  snapshot_hash: string;
  targets: BenchmarkTargetRef[];
  /** Kernel 基准场景（高级模式）。Prompt-First 模式完全省略。 */
  env_ref?: BenchmarkEnvRef;
  /** Prompt-First：直接描述要让 Agent 用这个 Skill 完成的任务。 */
  prompt?: string;
  /** 可选：已保存的测试用例 ID（未传 prompt 时由其读取）。 */
  test_case_id?: string;
  /** Prompt-First：预期检查点（每行一条）。 */
  expected_checks?: string[];
  budget: BenchmarkBudget;
  mode: "stability" | "ab";
  async_mode: boolean;
  metadata?: Record<string, unknown>;
}

export interface RetestBody {
  snapshot_hash: string;
  scope: "failed_only" | "all";
  repeats?: number;
  async_mode: boolean;
}

export interface RetestResponse {
  benchmark_id: string;
  status: string;
  parent_benchmark_id?: string | null;
  [key: string]: unknown;
}

export interface PassportCompatibilityEntry {
  agent: string;
  model: string;
  policy_mode?: string;
  compatibility: "full" | "partial" | "none" | "unknown" | string;
  [key: string]: unknown;
}

export interface SkillPassport {
  passport_id: string;
  schema_version?: string;
  generated_at: string;
  expires_at: string;
  passport_hash: string;
  asset: {
    kind: string;
    asset_id: string;
    name?: string | null;
    source?: string | null;
    source_revision?: string | null;
    snapshot_hash: string;
    studio_asset_id: string;
  };
  evaluation: {
    benchmark_id: string;
    mode?: string | null;
    env_ref?: BenchmarkEnvRef | null;
    budget?: BenchmarkBudget | null;
    [key: string]: unknown;
  };
  summary: {
    overall_decision: "pass" | "warn" | "block" | "infra_error" | string;
    decision_reason?: string;
    recommendation?: string | null;
    minimum_stable_model?: string | null;
    compatibility?: Record<string, number>;
    [key: string]: unknown;
  };
  compatibility_matrix?: PassportCompatibilityEntry[];
  known_failure_boundaries?: unknown[];
  [key: string]: unknown;
}

export interface PassportList {
  items: SkillPassport[];
  count: number;
}

/* ---------- 产物对比（GET /v1/benchmarks/{id}/artifacts） ---------- */

export type ArtifactCategory = "deliverable" | "auxiliary" | "noise";

export type ArtifactKind =
  | "office"
  | "markdown"
  | "html"
  | "image"
  | "text"
  | "code"
  | "binary";

export interface ArtifactFile {
  path: string;
  name: string;
  size_bytes: number | null;
  category: ArtifactCategory;
  kind: ArtifactKind;
  /** 渲染 descriptor（office 逐页图片）。 */
  preview_url: string;
  /** 原始内容 / 下载地址。 */
  content_url: string;
}

export interface ArtifactItem {
  agent: string;
  model: string;
  repeat: number;
  run_id: string;
  attempt_id: string;
  decision: string;
  files: ArtifactFile[];
  deliverable_count: number;
  total_count: number;
  error: string | null;
}

export interface BenchmarkArtifacts {
  benchmark_id: string;
  items: ArtifactItem[];
}

/* ---------- 运行问题登记（/v1/benchmarks/{id}/issues） ---------- */

export type IssueSeverity = "P0" | "P1" | "P2";

export type IssueStatus = "open" | "resolved";

export interface IssueCounts {
  P0: number;
  P1: number;
  P2: number;
  total: number;
  open: number;
  resolved: number;
}

export interface BenchmarkIssue {
  id: string;
  benchmark_id: string;
  attempt_id: string | null;
  agent: string;
  model: string;
  severity: IssueSeverity;
  title: string;
  detail: string;
  artifact_path: string | null;
  status: IssueStatus;
  created_at: string;
  updated_at: string;
}

export interface IssueCreateBody {
  severity: IssueSeverity;
  title: string;
  detail?: string;
  attempt_id?: string | null;
  agent?: string;
  model?: string;
  artifact_path?: string | null;
}

export interface IssuePatchBody {
  severity?: IssueSeverity;
  title?: string;
  detail?: string;
  status?: IssueStatus;
}

export interface IssueList {
  benchmark_id: string;
  counts: IssueCounts;
  items: BenchmarkIssue[];
}

/* ---------- 人工评定（/v1/benchmarks/{id}/reviews） ---------- */

export type ReviewRating = "good" | "flawed" | "bad";

export interface ReviewItem {
  benchmark_id: string;
  attempt_id: string;
  agent: string;
  model: string;
  rating: ReviewRating;
  score: number | null;
  note: string;
  updated_at: string;
}

export interface ReviewList {
  benchmark_id: string;
  items: ReviewItem[];
}

export interface ReviewWriteBody {
  rating: ReviewRating;
  score?: number | null;
  note?: string;
  agent?: string;
  model?: string;
}

/* ---------- L1 诊断（前端模型，兼容服务端接口 / 本地推导） ---------- */

export type AttributionCategory =
  | "instruction_drift"
  | "script_bug"
  | "prompt_overload"
  | "trigger_miss"
  | "other";

export type AttributionSeverity = "high" | "medium" | "low";

export interface DiagnosisEvidence {
  label?: string;
  run_id?: string | null;
  attempt_id?: string | null;
  gate_id?: string | null;
  url?: string | null;
}

export interface Attribution {
  id: string;
  category: AttributionCategory;
  severity: AttributionSeverity;
  title: string;
  detail: string;
  models: string[];
  evidence: DiagnosisEvidence[];
  suggestion: string;
  acceptance: string;
}

export interface ModelDiagnosis {
  agent: string;
  model: string;
  runs: number;
  passed: number;
  warned: number;
  blocked: number;
  infra: number;
  capability: number;
  passRate: number | null;
  avgScore: number | null;
  avgDurationSeconds: number | null;
  avgCostUsd: number | null;
  costStatus: string | null;
  failedGates: string[];
}

export interface Diagnosis {
  source: "server" | "derived";
  total: number;
  passed: number;
  infra: number;
  capability: number;
  passRate: number | null;
  perModel: ModelDiagnosis[];
  attributions: Attribution[];
}

export interface ServerDiagnosisPayload {
  benchmark_id?: string;
  attributions?: unknown;
  suggestions?: unknown;
  findings?: unknown;
  per_model?: unknown;
  models?: unknown;
  [key: string]: unknown;
}