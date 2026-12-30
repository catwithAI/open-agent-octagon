/** App Audit 前端契约类型：对齐后端 Pydantic 模型，并为看板 / 解析器提供归一化后的 UI 类型。 */

export type Grade = "A" | "B" | "C" | "D" | "ERR";
export type Severity = "P0" | "P1" | "P2";

/* ---------- 体检报告（GET /api/audits/{id}、POST /api/audits） ---------- */

export interface ReproStep {
  step: number;
  action: string;
  expected: string;
  actual: string;
  screenshot: string | null;
}

export interface Finding {
  id: string;
  probe: string;
  severity: Severity;
  dimension: string;
  title: string;
  detail: string;
  deduction: number;
  repro: string;
  repro_steps: ReproStep[];
  evidence: string;
  screenshot: string | null;
  missed_by_self_test: boolean;
  root_cause: string;
}

export interface DimensionScore {
  key: string;
  label: string;
  max_score: number;
  score: number;
  deductions: number;
  finding_count: number;
  coverage?: "full" | "partial" | "not_tested";
  coverage_note?: string;
}

export interface ProbeSummary {
  name: string;
  status: string;
  duration_ms: number;
  detail: string;
  stats?: Record<string, unknown>;
}

export interface TokenUsage {
  source: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  complete: boolean;
  cache_hit_ratio: number | null;
  model_requests: number;
  subagent_runs: number;
  duration_ms: number;
  main_total_tokens: number | null;
  subagent_total_tokens: number | null;
}

export interface AuditReport {
  schema_version: string;
  audit_id: string;
  created_at: string;
  target_name: string;
  base_url: string;
  agent: string;
  model: string;
  mode: string;
  session_id: string;
  grade: Grade;
  grade_reason: string;
  total_score: number;
  dimensions: DimensionScore[];
  counts: Record<string, number>;
  root_cause_counts: Record<string, number>;
  findings: Finding[];
  probes: ProbeSummary[];
  screenshots: string[];
  /** 直白中文结论键与标签（由后端按 Grade 生成，界面不展示内部协议术语）。 */
  conclusion: string;
  conclusion_label: string;
  token_usage?: TokenUsage | null;
  /** 若该体检已触发过 Layer 2 深度试跑，后端返回对应任务 ID。 */
  layer2_job_id?: string;
}

/* ---------- 发起体检（POST /api/audits） ---------- */

export interface AccountSpec {
  label: string;
  role: string;
  identity: string;
  password: string;
  is_privileged: boolean;
}

export interface AuditTargetPayload {
  name: string;
  base_url: string;
  user_prompt: string;
  accounts: AccountSpec[];
  gateway_cookie: string;
  source_dir: string | null;
  agent: string;
  model: string;
  mode: string;
  session_id: string;
  /** 已保存网关鉴权对应的域名（后端据此自动注入 gateway_cookie）。 */
  credential_host: string;
  run_browser: boolean;
  run_api_redteam: boolean;
  run_static: boolean;
  token_usage?: TokenUsage | null;
  /** 可选：发起体检时一并触发的 Layer 2 分布式深度试跑配置。 */
  layer2?: Layer2Config;
}

/* ---------- 总览看板（GET /api/dashboard） ---------- */

export interface DashboardKpis {
  totalAudits: number;
  gradeACount: number;
  gradeARate: number;
  gradeBCount: number;
  gradeCCount: number;
  gradeDCount: number;
  gradeErrCount: number;
  avgScore: number;
  scenarioCount: number;
  modelCount: number;
  avgTokens: number | null;
  totalTokensSum: number;
  tokenAuditCount: number;
}

export interface AuditRecord {
  auditId: string;
  scenario: string;
  baseUrl: string;
  model: string;
  agent: string;
  mode: string;
  createdAt: string;
  timeLabel: string;
  grade: Grade;
  score: number;
  p0: number;
  p1: number;
  p2: number;
  summary: string;
  token_usage?: TokenUsage | null;
  totalTokens: number | null;
}

export interface TopIssue {
  title: string;
  tag: string;
  severity: string;
  percent: number;
  /** 命中该问题的体检次数（优先 audit_count），用于命中率分子。 */
  count: number | null;
  total: number | null;
  /** 缺陷总命中次数（hit_count），展示为「命中 N 次」。 */
  hits: number | null;
}

export interface RootCauseStat {
  key: string;
  label: string;
  count: number;
  percent: number;
  p0Count: number | null;
}

export interface DashboardData {
  kpis: DashboardKpis;
  audits: AuditRecord[];
  /** 全局场景 / 模型筛选项（后端 scenarios / models 字段，缺失时由记录去重推导）。 */
  scenarios: string[];
  models: string[];
  topIssues: TopIssue[];
  rootCauses: RootCauseStat[];
  hasAuditList: boolean;
}

/* ---------- 平台鉴权与对话链接解析 ---------- */

export interface SavedCredential {
  id: string;
  domain: string;
  label: string;
  /** 脱敏预览 / 备注（例如「test-zt · blad...er=1」），展示在选中项下方。 */
  detail: string;
  raw: Record<string, unknown>;
}

export interface ResolveStep {
  status: "ok" | "warn" | "err" | "info";
  text: string;
}

export interface ResolvedTarget {
  name: string;
  base_url: string;
  agent: string;
  mode: string;
  model: string;
  session_id: string;
  gateway_cookie: string;
  source_dir: string | null;
  user_prompt: string;
  accounts: AccountSpec[];
  sourceSummary: string;
  chatUrl: string;
  credential_host: string;
  token_usage?: TokenUsage | null;
}

export interface ResolveResult {
  ok: boolean;
  message: string;
  target: ResolvedTarget;
  steps: ResolveStep[];
  credentialSaved: boolean;
}

/** 对齐后端 BladeAgentResolveRequest。 */
export interface ResolveRequest {
  chat_url: string;
  auth: string;
  credential_host: string;
  save_credential: boolean;
  credential_label: string;
}

/** 对齐后端 CredentialCreateRequest（POST /api/credentials）。 */
export interface CredentialSaveRequest {
  host: string;
  auth_value: string;
  label?: string;
}

/* ---------- Layer 2 分布式执行节点（Runners / Layer2） ---------- */

export type SupportedAgent = "claude" | "codex" | "agy" | "opencode";

export interface AgentCapability {
  name: SupportedAgent;
  path: string;
  version: string;
  available: boolean;
}

export interface RunnerNode {
  runner_id: string;
  name: string;
  hostname: string;
  os: string;
  arch: string;
  status: "online" | "paused" | "offline";
  paused: boolean;
  agents: AgentCapability[];
  has_playwright: boolean;
  max_concurrency: number;
  active_jobs: number;
  last_seen_at: string;
  created_at: string;
}

export interface EnrollCodeResponse {
  enroll_code: string;
  expires_at: string;
  install_command: string;
  hub_url: string;
}

export interface Layer2Config {
  enabled: boolean;
  runner_id: string;
  leader_agent: SupportedAgent;
  leader_model: string;
  worker_agent: SupportedAgent;
  worker_model: string;
  worker_concurrency: number;
  max_steps_per_mission: number;
}

export interface TestMission {
  mission_id: string;
  title: string;
  role: string;
  goal: string;
  boundary_checks: string[];
  expected: string;
  status: "pending" | "running" | "done" | "failed";
  steps_taken: number;
  findings_count: number;
  error: string;
}

export interface Layer2Job {
  job_id: string;
  audit_id: string;
  phase: "queued" | "preflight" | "planning" | "executing" | "reviewing" | "completed" | "failed";
  config: Layer2Config;
  assigned_runner_id: string;
  missions: TestMission[];
  logs: { ts?: string; level?: string; text: string }[];
  error: string;
  findings_added: number;
  created_at: string;
  updated_at: string;
}

/** 更新节点配置时可提交的补丁字段。 */
export interface RunnerPatch {
  paused?: boolean;
  max_concurrency?: number;
  name?: string;
}
