/**
 * 后端响应归一化层。
 *
 * 后端契约以 Pydantic 模型为准，但看板 / 解析器 / 鉴权接口在演进中可能
 * 采用不同的字段别名或包裹层级。这里把各种合理形态统一收敛为稳定的 UI 类型，
 * 避免页面组件里散落防御性判断。
 */
import type {
  AccountSpec,
  AgentCapability,
  AuditRecord,
  AuditReport,
  DashboardData,
  DimensionScore,
  EnrollCodeResponse,
  Finding,
  Grade,
  Layer2Config,
  Layer2Job,
  ProbeSummary,
  ReproStep,
  ResolvedTarget,
  ResolveResult,
  ResolveStep,
  RootCauseStat,
  RunnerNode,
  SavedCredential,
  Severity,
  SupportedAgent,
  TestMission,
  TokenUsage,
  TopIssue,
} from "./types";
import {
  GRADE_CONCLUSION,
  ROOT_CAUSE_COLORS,
  ROOT_CAUSE_DISTRIBUTION_LABELS,
  ROOT_CAUSE_LABELS,
} from "../lib/audit";
import { formatDateTime, hostOf, shorten } from "../lib/format";

type Dict = Record<string, unknown>;

const isDict = (value: unknown): value is Dict =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function asText(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function asNum(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function firstDefined(value: unknown): boolean {
  return value !== undefined && value !== null && value !== "";
}

function pick(obj: unknown, keys: string[]): unknown {
  if (!isDict(obj)) return undefined;
  for (const key of keys) {
    if (firstDefined(obj[key])) return obj[key];
  }
  return undefined;
}

function pickText(obj: unknown, keys: string[]): string {
  if (!isDict(obj)) return "";
  for (const key of keys) {
    const text = asText(obj[key]);
    if (text) return text;
  }
  return "";
}

function pickNum(obj: unknown, keys: string[]): number | null {
  if (!isDict(obj)) return null;
  for (const key of keys) {
    const num = asNum(obj[key]);
    if (num !== null) return num;
  }
  return null;
}

function pickDict(obj: unknown, keys: string[]): Dict | null {
  if (!isDict(obj)) return null;
  for (const key of keys) {
    if (isDict(obj[key])) return obj[key] as Dict;
  }
  return null;
}

/** 归一化后端 BA /api/sessions/{sid}/stats 口径的生成 Token 用量；缺失或非对象时返回 null。 */
export function normalizeTokenUsage(raw: unknown): TokenUsage | null {
  if (!isDict(raw)) return null;
  const source = pickText(raw, ["source", "usage_source"]);
  const prompt_tokens = pickNum(raw, ["prompt_tokens", "input_tokens"]) ?? 0;
  const completion_tokens = pickNum(raw, ["completion_tokens", "output_tokens"]) ?? 0;
  const total_tokens =
    pickNum(raw, ["total_tokens", "totalTokens"]) ?? prompt_tokens + completion_tokens;
  const completeRaw = raw.complete ?? raw.is_complete;
  const complete =
    completeRaw === undefined
      ? true
      : completeRaw === true || completeRaw === "true" || completeRaw === 1;
  return {
    source,
    prompt_tokens,
    completion_tokens,
    total_tokens,
    complete,
    cache_hit_ratio: pickNum(raw, ["cache_hit_ratio", "cacheHitRatio", "cache_hit_rate"]),
    model_requests: pickNum(raw, ["model_requests", "modelRequests"]) ?? 0,
    subagent_runs: pickNum(raw, ["subagent_runs", "subagentRuns"]) ?? 0,
    duration_ms: pickNum(raw, ["duration_ms", "durationMs"]) ?? 0,
    main_total_tokens: pickNum(raw, ["main_total_tokens", "main_session_tokens"]),
    subagent_total_tokens: pickNum(raw, ["subagent_total_tokens", "subagent_tokens"]),
  };
}

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

/** 把 0~1 比例（rate / ratio）统一成 0~100 百分比。 */
function rateToPercent(value: number | null): number | null {
  if (value === null || !Number.isFinite(value)) return null;
  return clampPercent(value <= 1 ? value * 100 : value);
}

/** 读取条目里的百分比：rate/ratio 视为比例（≤1 时乘 100），pct/percent 直接视为百分数。 */
function pickPercent(entry: unknown): number | null {
  const rate = pickNum(entry, ["rate", "ratio", "hit_rate", "share_ratio"]);
  if (rate !== null) return rateToPercent(rate);
  const pct = pickNum(entry, ["pct", "percent", "percentage", "share"]);
  return pct !== null ? clampPercent(pct) : null;
}

/* ==========================================================================
   评级、默认摘要与单条体检记录
   ========================================================================== */

export function normalizeGrade(value: unknown): Grade | null {
  const raw = asText(value)
    .toUpperCase()
    .replace(/^GRADE[\s:_-]*/, "")
    .trim();
  if (raw === "A" || raw === "B" || raw === "C" || raw === "D") return raw;
  if (raw === "ERR" || raw === "ERROR" || raw === "INFRA_ERROR" || raw === "INFRA") {
    return "ERR";
  }
  return null;
}

function deriveGrade(p0: number, p1: number, score: number): Grade {
  if (p0 > 0) return "D";
  if (p1 > 0) return "C";
  if (score >= 85) return "A";
  if (score >= 70) return "B";
  return "C";
}

export function defaultGradeSummary(grade: Grade, p0: number, p1: number, p2: number): string {
  switch (grade) {
    case "A":
      return "一次生产可用（无 P0 / P1 阻断缺陷，主流程与五条底线全部通过）";
    case "B":
      return "准生产可用（无 P0 熔断，存在少量非阻塞问题，建议小范围试用）";
    case "C":
      return "需返工（存在 P1 缺陷或总分未达门槛，仅可演示）";
    case "D":
      return `触发 P0 熔断拦截（P0=${p0} · P1=${p1} · P2=${p2}）`;
    default:
      return "环境异常或目标不可达，本次体检未完成";
  }
}

export function normalizeAuditRecord(raw: unknown, index = 0): AuditRecord {
  const record: Dict = isDict(raw) ? raw : {};
  const counts = pickDict(record, ["counts", "severity_counts"]) ?? {};
  const p0 =
    pickNum(record, ["p0_count", "p0", "P0", "critical_count"]) ??
    asNum(counts.P0) ??
    asNum(counts.p0) ??
    0;
  const p1 =
    pickNum(record, ["p1_count", "p1", "P1", "major_count"]) ??
    asNum(counts.P1) ??
    asNum(counts.p1) ??
    0;
  const p2 =
    pickNum(record, ["p2_count", "p2", "P2", "minor_count"]) ??
    asNum(counts.P2) ??
    asNum(counts.p2) ??
    0;
  const score = pickNum(record, ["total_score", "score", "total"]) ?? 0;
  const grade = normalizeGrade(record.grade) ?? deriveGrade(p0, p1, score);
  const createdAt = pickText(record, [
    "created_at",
    "audited_at",
    "audit_time",
    "time",
    "timestamp",
    "createdAt",
  ]);
  const auditId = pickText(record, ["audit_id", "id", "uid", "auditId"]) || `audit-${index + 1}`;
  const summary = pickText(record, [
    "grade_reason",
    "summary",
    "core_summary",
    "reason",
    "conclusion",
  ]);
  const token_usage = normalizeTokenUsage(pickDict(record, ["token_usage", "tokenUsage"]));

  return {
    auditId,
    scenario: pickText(record, ["target_name", "scenario", "name", "title"]) || "未命名制品",
    baseUrl: pickText(record, ["base_url", "url", "target_url"]),
    model: pickText(record, ["model"]) || "unknown",
    agent: pickText(record, ["agent"]) || "unknown",
    mode: pickText(record, ["mode"]) || "unknown",
    createdAt,
    timeLabel: formatDateTime(createdAt),
    grade,
    score,
    p0,
    p1,
    p2,
    summary: summary || defaultGradeSummary(grade, p0, p1, p2),
    token_usage,
    totalTokens: token_usage ? token_usage.total_tokens : null,
  };
}

/* ==========================================================================
   总览看板（GET /api/dashboard）
   ========================================================================== */

const AUDIT_LIST_KEYS = [
  "audits",
  "records",
  "items",
  "rows",
  "audit_records",
  "recent_audits",
  "recent",
  "list",
  "history",
];

const KPI_CONTAINER_KEYS = ["kpis", "kpi", "summary", "stats", "metrics", "overview", "totals"];
const GRADE_CONTAINER_KEYS = [
  "grade_counts",
  "grades",
  "grade_distribution",
  "by_grade",
  "grade_breakdown",
];
const TOTAL_KEYS = [
  "total_audits",
  "total_count",
  "audit_count",
  "audits_total",
  "records_total",
  "total",
  "count",
];
const GRADE_A_RATE_KEYS = [
  "grade_a_rate",
  "grade_a_ratio",
  "grade_a_percent",
  "a_rate",
  "pass_rate",
];
const AVG_SCORE_KEYS = [
  "avg_score",
  "average_score",
  "mean_score",
  "avg_total_score",
  "average_total_score",
  "score_avg",
];
const AVG_TOKENS_KEYS = [
  "avg_tokens",
  "avg_token_usage",
  "avg_total_tokens",
  "average_tokens",
  "mean_tokens",
  "token_avg",
];
const TOTAL_TOKENS_SUM_KEYS = [
  "total_tokens_sum",
  "total_tokens_used",
  "tokens_total",
  "token_total",
];
const TOKEN_AUDIT_COUNT_KEYS = [
  "token_audit_count",
  "token_count",
  "tokens_audit_count",
  "audits_with_token_usage",
];
const SCENARIO_COUNT_KEYS = [
  "scenario_count",
  "unique_scenarios",
  "scenarios_count",
  "scenarios",
  "n_scenarios",
];
const MODEL_COUNT_KEYS = [
  "model_count",
  "unique_models",
  "models_count",
  "models",
  "n_models",
];
const TOP_ISSUE_KEYS = [
  "top_defects",
  "top_issues",
  "hot_issues",
  "frequent_issues",
  "common_issues",
  "issue_ranking",
  "top_findings",
  "issue_stats",
  "common_problems",
  "frequent_problems",
];
const ROOT_CAUSE_KEYS = [
  "root_causes",
  "root_cause_distribution",
  "root_cause_counts",
  "root_cause_stats",
  "root_cause_breakdown",
  "causes",
  "attribution",
];

/** 从看板或列表接口响应中提取原始体检记录数组；不存在时返回 null。 */
export function extractAuditList(raw: unknown): unknown[] | null {
  if (Array.isArray(raw)) return raw;
  if (!isDict(raw)) return null;
  for (const key of AUDIT_LIST_KEYS) {
    if (Array.isArray(raw[key])) return raw[key] as unknown[];
  }
  if (isDict(raw.data)) {
    const nested = extractAuditList(raw.data);
    if (nested) return nested;
  }
  return null;
}

function countFrom(value: unknown): number | null {
  if (Array.isArray(value)) return value.length;
  if (isDict(value)) return null;
  return asNum(value);
}

function normalizeGradeCounts(raw: unknown): Partial<Record<Grade, number>> {
  const counts: Partial<Record<Grade, number>> = {};
  if (isDict(raw)) {
    for (const grade of ["A", "B", "C", "D", "ERR"] as Grade[]) {
      const value =
        asNum(raw[grade]) ??
        asNum(raw[grade.toLowerCase()]) ??
        asNum(raw[`grade_${grade.toLowerCase()}`]);
      if (value !== null) counts[grade] = value;
    }
  } else if (Array.isArray(raw)) {
    for (const item of raw) {
      if (!isDict(item)) continue;
      const grade = normalizeGrade(pick(item, ["grade", "name", "key"]));
      const value = pickNum(item, ["count", "value", "total"]);
      if (grade && value !== null) counts[grade] = value;
    }
  }
  return counts;
}

interface TempTopIssue {
  title: string;
  tag: string;
  severity: string;
  /** 命中次数（hit_count）。 */
  hits: number | null;
  /** 命中率分子（优先 audit_count）与分母。 */
  numerator: number | null;
  total: number | null;
  percent: number | null;
}

function normalizeTopIssues(source: unknown, totalAudits = 0): TopIssue[] {
  let entries: unknown[] = [];
  if (Array.isArray(source)) {
    entries = source;
  } else if (isDict(source)) {
    entries = Object.entries(source).map(([title, value]) =>
      isDict(value) ? { title, ...value } : { title, count: value },
    );
  }

  const parsed = entries.flatMap((entry): TempTopIssue[] => {
    if (typeof entry === "string") {
      const title = entry.trim();
      if (!title) return [];
      return [{ title, tag: "", severity: "", hits: null, numerator: null, total: null, percent: null }];
    }
    if (!isDict(entry)) return [];
    const title = pickText(entry, ["title", "label", "name", "issue", "problem", "summary", "text"]);
    if (!title) return [];

    const rawTag = pickText(entry, ["tag", "category", "owner", "source", "team", "dimension", "group"]);
    const rootCause = pickText(entry, ["root_cause", "rootCause", "cause"]);
    const tag = rawTag ? (ROOT_CAUSE_LABELS[rawTag] ?? rawTag) : rootCause ? (ROOT_CAUSE_LABELS[rootCause] ?? rootCause) : "";
    const severity = pickText(entry, ["severity", "sev"]).toUpperCase();

    const hitCount = pickNum(entry, ["hit_count", "hits", "occurrences", "hitCount"]);
    const auditCount = pickNum(entry, ["audit_count", "auditCount", "audits_hit"]);
    const genericCount = pickNum(entry, ["count", "n", "value"]);
    const totalExplicit = pickNum(entry, [
      "total",
      "sample_size",
      "sessions",
      "audits",
      "denominator",
      "total_audits",
    ]);
    const numerator = auditCount ?? genericCount ?? hitCount;
    const total =
      totalExplicit ?? (auditCount !== null && totalAudits > 0 ? totalAudits : null);
    const percent = pickPercent(entry);

    return [
      {
        title,
        tag,
        severity,
        hits: hitCount ?? (auditCount === null ? genericCount : null),
        numerator,
        total,
        percent,
      },
    ];
  });

  const maxCount = parsed.reduce((max, item) => Math.max(max, item.numerator ?? 0), 0);
  return parsed.map((item) => {
    let percent = item.percent;
    if (percent === null) {
      if (item.numerator !== null && item.total && item.total > 0) {
        percent = (item.numerator / item.total) * 100;
      } else if (item.numerator !== null && maxCount > 0 && parsed.length > 1) {
        percent = (item.numerator / maxCount) * 100;
      } else {
        percent = 0;
      }
    }
    return {
      title: item.title,
      tag: item.tag,
      severity: item.severity,
      percent: clampPercent(percent),
      count: item.numerator,
      total: item.total,
      hits: item.hits,
    };
  });
}

interface TempRootCause {
  key: string;
  label: string;
  count: number;
  percent: number | null;
  p0Count: number | null;
}

function normalizeRootCauses(source: unknown): RootCauseStat[] {
  const temp: TempRootCause[] = [];

  const pushEntry = (keyRaw: unknown, value: unknown, extra: unknown) => {
    const key = asText(keyRaw) || "unknown";
    const meta = isDict(value) ? value : isDict(extra) ? extra : {};
    const label =
      pickText(meta, ["label", "title", "name_zh"]) ||
      ROOT_CAUSE_DISTRIBUTION_LABELS[key] ||
      ROOT_CAUSE_LABELS[key] ||
      key;
    let count: number | null = null;
    let percent: number | null = null;
    let p0Count: number | null = null;
    if (typeof value === "number" || typeof value === "string") {
      count = asNum(value);
    } else if (isDict(value)) {
      count = pickNum(value, ["count", "value", "n", "total", "hits"]);
      percent = pickPercent(value);
      p0Count = pickNum(value, ["p0_count", "p0"]);
    }
    if (p0Count === null) p0Count = pickNum(meta, ["p0_count", "p0"]);
    if (percent === null && isDict(extra)) {
      percent = pickPercent(extra);
    }
    temp.push({ key, label, count: count ?? 0, percent, p0Count });
  };

  if (isDict(source)) {
    for (const [key, value] of Object.entries(source)) pushEntry(key, value, undefined);
  } else if (Array.isArray(source)) {
    for (const item of source) {
      if (!isDict(item)) continue;
      pushEntry(
        pick(item, ["key", "root_cause", "cause", "code", "id", "name"]),
        item,
        undefined,
      );
    }
  }

  const totalCount = temp.reduce((sum, item) => sum + item.count, 0);
  return temp
    .map((item) => ({
      key: item.key,
      label: item.label,
      count: item.count,
      percent: item.percent ?? (totalCount > 0 ? (item.count / totalCount) * 100 : 0),
      p0Count: item.p0Count,
    }))
    .sort((left, right) => right.count - left.count);
}

export function normalizeDashboard(
  raw: unknown,
  fallbackAudits?: unknown[] | null,
): DashboardData {
  const root: Dict = isDict(raw) ? raw : {};
  const extracted = extractAuditList(raw);
  const rawAudits = extracted ?? (fallbackAudits ?? null);
  const hasAuditList = extracted !== null || Array.isArray(fallbackAudits);
  const audits = (rawAudits ?? [])
    .filter(isDict)
    .map((item, index) => normalizeAuditRecord(item, index));

  const kpiContainer = pickDict(root, KPI_CONTAINER_KEYS);
  const kpiRoot: Dict = kpiContainer ?? root;

  const gradeCounts = normalizeGradeCounts(
    pick(kpiRoot, GRADE_CONTAINER_KEYS) ?? pick(root, GRADE_CONTAINER_KEYS),
  );

  const computedByGrade = (grade: Grade): number =>
    audits.filter((item) => item.grade === grade).length;
  const computed: Record<Grade, number> = {
    A: computedByGrade("A"),
    B: computedByGrade("B"),
    C: computedByGrade("C"),
    D: computedByGrade("D"),
    ERR: computedByGrade("ERR"),
  };

  const total =
    pickNum(kpiRoot, TOTAL_KEYS) ?? pickNum(root, TOTAL_KEYS) ?? audits.length;

  const gradeCount = (grade: Grade, directKeys: string[]): number =>
    asNum(pick(kpiRoot, directKeys)) ??
    asNum(pick(root, directKeys)) ??
    gradeCounts[grade] ??
    computed[grade];

  const gradeACount = gradeCount("A", ["grade_a_count", "a_count", "grade_a"]);
  const gradeBCount = gradeCount("B", ["grade_b_count", "b_count", "grade_b"]);
  const gradeCCount = gradeCount("C", ["grade_c_count", "c_count", "grade_c"]);
  // 后端 kpis.p0_block_count 表示「存在 P0 或评级为 D」的熔断拦截次数。
  const gradeDCount = gradeCount("D", [
    "grade_d_count",
    "p0_block_count",
    "d_count",
    "grade_d",
  ]);
  const gradeErrCount = gradeCount("ERR", ["grade_err_count", "err_count", "grade_err"]);

  // 后端 grade_a_rate 直接是 0~100 的百分数。
  const rawRate = pickNum(kpiRoot, GRADE_A_RATE_KEYS) ?? pickNum(root, GRADE_A_RATE_KEYS);
  const gradeARate =
    rawRate !== null
      ? clampPercent(rawRate)
      : total > 0
        ? clampPercent((gradeACount / total) * 100)
        : 0;

  const avgScore =
    pickNum(kpiRoot, AVG_SCORE_KEYS) ??
    pickNum(root, AVG_SCORE_KEYS) ??
    (audits.length > 0
      ? audits.reduce((sum, item) => sum + item.score, 0) / audits.length
      : 0);

  const tokenAuditCountDerived = audits.filter((item) => item.token_usage != null).length;
  const totalTokensDerived = audits.reduce((sum, item) => sum + (item.totalTokens ?? 0), 0);
  const avgTokensDerived =
    tokenAuditCountDerived > 0 ? totalTokensDerived / tokenAuditCountDerived : null;
  const avgTokens =
    pickNum(kpiRoot, AVG_TOKENS_KEYS) ??
    pickNum(root, AVG_TOKENS_KEYS) ??
    avgTokensDerived;
  const totalTokensSum =
    pickNum(kpiRoot, TOTAL_TOKENS_SUM_KEYS) ??
    pickNum(root, TOTAL_TOKENS_SUM_KEYS) ??
    totalTokensDerived;
  const tokenAuditCount =
    pickNum(kpiRoot, TOKEN_AUDIT_COUNT_KEYS) ??
    pickNum(root, TOKEN_AUDIT_COUNT_KEYS) ??
    tokenAuditCountDerived;

  const scenarioCount =
    countFrom(pick(kpiRoot, SCENARIO_COUNT_KEYS)) ??
    countFrom(pick(root, SCENARIO_COUNT_KEYS)) ??
    new Set(audits.map((item) => item.scenario).filter((name) => name !== "未命名制品")).size;
  const modelCount =
    countFrom(pick(kpiRoot, MODEL_COUNT_KEYS)) ??
    countFrom(pick(root, MODEL_COUNT_KEYS)) ??
    new Set(audits.map((item) => item.model).filter((name) => name !== "unknown")).size;

  // 场景 / 模型筛选项：后端返回全局列表（不受当前筛选影响），缺失时从记录去重推导。
  const listFrom = (keys: string[]): string[] => {
    const value = pick(kpiRoot, keys) ?? pick(root, keys);
    if (Array.isArray(value)) {
      return Array.from(new Set(value.map((item) => asText(item)).filter(Boolean)));
    }
    return [];
  };
  const scenariosRaw = listFrom(["scenarios"]);
  const modelsRaw = listFrom(["models"]);
  const scenarios =
    scenariosRaw.length > 0
      ? scenariosRaw
      : Array.from(
          new Set(audits.map((item) => item.scenario).filter((name) => name !== "未命名制品")),
        );
  const models =
    modelsRaw.length > 0
      ? modelsRaw
      : Array.from(new Set(audits.map((item) => item.model).filter((name) => name !== "unknown")));

  const dataRoot = isDict(root.data) ? root.data : null;
  const topIssues = normalizeTopIssues(
    pick(root, TOP_ISSUE_KEYS) ?? pick(dataRoot, TOP_ISSUE_KEYS),
    total,
  );
  const rootCauses = normalizeRootCauses(
    pick(root, ROOT_CAUSE_KEYS) ?? pick(dataRoot, ROOT_CAUSE_KEYS) ?? pick(kpiRoot, ROOT_CAUSE_KEYS),
  );

  return {
    kpis: {
      totalAudits: total,
      gradeACount,
      gradeARate,
      gradeBCount,
      gradeCCount,
      gradeDCount,
      gradeErrCount,
      avgScore,
      scenarioCount: scenarioCount || scenarios.length,
      modelCount: modelCount || models.length,
      avgTokens,
      totalTokensSum,
      tokenAuditCount,
    },
    audits,
    scenarios,
    models,
    topIssues,
    rootCauses,
    hasAuditList,
  };
}

/* ==========================================================================
   体检报告详情（GET /api/audits/{id} / POST /api/audits）
   ========================================================================== */

const DIMENSION_FALLBACK: [string, string, number][] = [
  ["core_flow", "主流程可用性", 30],
  ["zero_basic_errors", "零低级错误", 25],
  ["no_critical_bugs", "无恶性 Bug", 25],
  ["zero_invented_friction", "零凭空卡点", 10],
  ["no_overbuilding", "不额外建设", 10],
];

function normalizeDimension(raw: Dict, index: number): DimensionScore {
  const key = pickText(raw, ["key", "dimension", "id"]) || `dim-${index + 1}`;
  const fallback = DIMENSION_FALLBACK.find((item) => item[0] === key);
  const max_score = pickNum(raw, ["max_score", "max", "maxScore"]) ?? fallback?.[2] ?? 0;
  const deductions = pickNum(raw, ["deductions", "ded", "deduction"]) ?? 0;
  const score = pickNum(raw, ["score", "value"]) ?? Math.max(0, max_score - deductions);
  const rawCov = pickText(raw, ["coverage"]).toLowerCase();
  const coverage: DimensionScore["coverage"] =
    rawCov === "partial" || rawCov === "not_tested" || rawCov === "full"
      ? rawCov
      : undefined;
  return {
    key,
    label: pickText(raw, ["label", "name", "title"]) || fallback?.[1] || key,
    max_score,
    score,
    deductions: pickNum(raw, ["deductions", "ded", "deduction"]) ?? Math.max(0, max_score - score),
    finding_count: pickNum(raw, ["finding_count", "count", "findings"]) ?? 0,
    ...(coverage ? { coverage } : {}),
    ...(pickText(raw, ["coverage_note", "coverageNote"])
      ? { coverage_note: pickText(raw, ["coverage_note", "coverageNote"]) }
      : {}),
  };
}

function normalizeReproStep(raw: Dict, index: number): ReproStep {
  const stepNo = pickNum(raw, ["step", "no", "index"]);
  return {
    step: stepNo !== null ? stepNo : index + 1,
    action: pickText(raw, ["action", "title", "description", "repro"]) || "执行复现操作",
    expected: pickText(raw, ["expected"]),
    actual: pickText(raw, ["actual"]),
    screenshot: pickText(raw, ["screenshot", "shot", "image"]) || null,
  };
}

function normalizeFinding(raw: Dict, index: number): Finding {
  const sevRaw = asText(pick(raw, ["severity", "sev"])).toUpperCase();
  const severity: Severity = sevRaw === "P0" || sevRaw === "P1" || sevRaw === "P2" ? sevRaw : "P2";
  return {
    id: pickText(raw, ["id", "finding_id"]) || `BUG-${String(index + 1).padStart(2, "0")}`,
    probe: pickText(raw, ["probe", "source"]) || "unknown",
    severity,
    dimension: pickText(raw, ["dimension", "dimension_key"]) || "unknown",
    title: pickText(raw, ["title", "name"]) || "未命名缺陷",
    detail: pickText(raw, ["detail", "description", "desc"]),
    deduction: pickNum(raw, ["deduction", "deduct", "deductions"]) ?? 0,
    repro: pickText(raw, ["repro"]),
    repro_steps: (Array.isArray(raw.repro_steps) ? raw.repro_steps : [])
      .filter(isDict)
      .map((step, stepIndex) => normalizeReproStep(step, stepIndex)),
    evidence: pickText(raw, ["evidence"]),
    screenshot: pickText(raw, ["screenshot", "shot", "image"]) || null,
    missed_by_self_test: raw.missed_by_self_test !== false,
    root_cause: pickText(raw, ["root_cause", "rootCause", "cause"]) || "unknown",
  };
}

function normalizeProbe(raw: Dict): ProbeSummary {
  const rawStatus = pickText(raw, ["status", "state"]).toLowerCase();
  const status =
    rawStatus === "success" || rawStatus === "passed" || rawStatus === "done"
      ? "ok"
      : rawStatus === "failed" || rawStatus === "fail"
        ? "error"
        : rawStatus || "ok";
  return {
    name: pickText(raw, ["name", "probe"]) || "probe",
    status,
    duration_ms: pickNum(raw, ["duration_ms", "ms", "duration", "elapsed_ms"]) ?? 0,
    detail: pickText(raw, ["detail", "message", "summary"]),
  };
}

export function normalizeAuditReport(raw: unknown): AuditReport {
  const root: Dict = isDict(raw) ? raw : {};
  const nested = pick(root, ["report", "audit", "data"]);
  const record: Dict =
    isDict(nested) &&
    ("audit_id" in nested || "findings" in nested || "dimensions" in nested || "grade" in nested)
      ? nested
      : root;

  const findings = (Array.isArray(record.findings) ? record.findings : [])
    .filter(isDict)
    .map((item, index) => normalizeFinding(item, index));

  const countsRaw = pickDict(record, ["counts", "severity_counts"]) ?? {};
  const countBySeverity = (severity: Severity): number =>
    findings.filter((item) => item.severity === severity).length;
  const counts: Record<string, number> = {
    P0: asNum(countsRaw.P0 ?? countsRaw.p0) ?? countBySeverity("P0"),
    P1: asNum(countsRaw.P1 ?? countsRaw.p1) ?? countBySeverity("P1"),
    P2: asNum(countsRaw.P2 ?? countsRaw.p2) ?? countBySeverity("P2"),
  };
  counts.total = asNum(countsRaw.total) ?? findings.length;

  const rawDimensions = (Array.isArray(record.dimensions) ? record.dimensions : [])
    .filter(isDict)
    .map((item, index) => normalizeDimension(item, index));
  const dimensions: DimensionScore[] =
    rawDimensions.length > 0
      ? rawDimensions
      : DIMENSION_FALLBACK.map(([key, label, max]) => ({
          key,
          label,
          max_score: max,
          score: max,
          deductions: 0,
          finding_count: 0,
        }));

  const total_score =
    pickNum(record, ["total_score", "score", "total"]) ??
    dimensions.reduce((sum, dim) => sum + dim.score, 0);
  const p0Findings = findings.filter((item) => item.severity === "P0").length;
  const p1Findings = findings.filter((item) => item.severity === "P1").length;
  const grade = normalizeGrade(record.grade) ?? deriveGrade(p0Findings, p1Findings, total_score);
  const gradeReason = pickText(record, ["grade_reason", "reason", "summary"]);

  const rootCauseCounts: Record<string, number> = {};
  if (isDict(record.root_cause_counts)) {
    for (const [key, value] of Object.entries(record.root_cause_counts)) {
      const num = asNum(value);
      if (num !== null) rootCauseCounts[key] = num;
    }
  }

  const probes = (Array.isArray(record.probes) ? record.probes : [])
    .filter(isDict)
    .map((item) => normalizeProbe(item));

  return {
    schema_version: pickText(record, ["schema_version"]) || "octagon-app-audit-v1",
    audit_id: pickText(record, ["audit_id", "id"]) || "",
    created_at: pickText(record, ["created_at", "audited_at", "time", "timestamp"]),
    target_name: pickText(record, ["target_name", "name", "scenario"]) || "未命名制品",
    base_url: pickText(record, ["base_url", "url"]),
    agent: pickText(record, ["agent"]) || "unknown",
    model: pickText(record, ["model"]) || "unknown",
    mode: pickText(record, ["mode"]) || "unknown",
    session_id: pickText(record, ["session_id"]),
    grade,
    grade_reason:
      gradeReason || defaultGradeSummary(grade, counts.P0, counts.P1, counts.P2),
    total_score,
    dimensions,
    counts,
    root_cause_counts: rootCauseCounts,
    findings,
    probes,
    screenshots: (Array.isArray(record.screenshots) ? record.screenshots : [])
      .map((item) => asText(item))
      .filter(Boolean),
    conclusion: pickText(record, ["conclusion"]),
    conclusion_label: pickText(record, ["conclusion_label"]) || GRADE_CONCLUSION[grade],
    token_usage:
      normalizeTokenUsage(pickDict(record, ["token_usage", "tokenUsage"])) ??
      normalizeTokenUsage(pickDict(root, ["token_usage", "tokenUsage"])),
    layer2_job_id: pickText(record, ["layer2_job_id", "layer2JobId"]) || undefined,
  };
}

/* ==========================================================================
   平台鉴权与对话链接解析（GET/POST /api/credentials、POST /api/resolvers/blade-agent）
   ========================================================================== */

export function normalizeCredentials(raw: unknown): SavedCredential[] {
  let items: unknown[] = [];
  if (Array.isArray(raw)) {
    items = raw;
  } else if (isDict(raw)) {
    const list = pick(raw, ["items", "credentials", "profiles", "saved", "list"]);
    if (Array.isArray(list)) items = list;
  }

  return items.flatMap((item, index) => {
    if (typeof item === "string") {
      const domain = item.trim();
      if (!domain) return [];
      return [{ id: domain, domain, label: `✓ 已记住 ${domain}`, detail: "", raw: {} }];
    }
    if (!isDict(item)) return [];
    const domain =
      pickText(item, ["host", "domain", "hostname", "site", "origin", "base_domain"]) ||
      "已保存鉴权";
    const id =
      pickText(item, ["id", "credential_id", "host", "domain", "key", "profile_id"]) ||
      `${domain}-${index}`;
    const who = pickText(item, ["label", "username", "user", "account", "owner", "name"]);
    const role = pickText(item, ["role"]);
    const masked = pickText(item, ["masked_preview", "masked", "preview"]);
    const validRaw = pick(item, ["valid", "is_valid", "ok", "active"]);
    const validText = validRaw === false ? "已失效" : validRaw === true ? "有效" : "";
    const detail = [
      who && role && role !== who ? `${who} · ${role}` : who || role,
      validText,
      masked,
    ]
      .filter(Boolean)
      .join(" · ");
    // 下拉选项只展示域名，避免长主机名被原生 select 截断；备注与脱敏预览放在选中项提示里。
    const label = `✓ 已记住 ${domain}`;
    return [{ id, domain, label, detail, raw: item }];
  });
}

export function normalizeAccounts(raw: unknown): AccountSpec[] {
  const list = Array.isArray(raw)
    ? raw
    : isDict(raw) && Array.isArray(raw.items)
      ? raw.items
      : [];

  return list.flatMap((item) => {
    if (!isDict(item)) {
      const text = asText(item);
      return text
        ? [{ label: text, role: "user", identity: text, password: "", is_privileged: false }]
        : [];
    }
    const identity = pickText(item, ["identity", "email", "username", "account", "login", "user"]);
    const label = pickText(item, ["label", "name", "display_name", "nickname"]) || identity;
    if (!identity && !label) return [];
    const role = pickText(item, ["role", "title", "role_name"]) || "user";
    const password = pickText(item, ["password", "pass", "pwd"]);
    const privRaw = pick(item, ["is_privileged", "privileged", "is_admin", "high_privilege", "admin"]);
    const is_privileged =
      privRaw === true || privRaw === "true" || /admin|manager|owner|super/i.test(role);
    return [
      {
        label: label || role,
        role,
        identity: identity || label,
        password,
        is_privileged,
      },
    ];
  });
}

/** 后端解析步骤 name → 中文可读标题。 */
const RESOLVE_STEP_LABELS: Record<string, string> = {
  parse_url: "解析对话链接",
  session: "读取会话信息",
  ports: "发现预览端口",
  messages: "读取需求与测试账号",
  history: "读取历史需求与测试账号",
  accounts: "识别测试账号",
  snapshot: "拉取源码快照",
  finalize: "汇总体检参数",
};

function normalizeStepStatus(value: unknown): ResolveStep["status"] {
  const raw = asText(value).toLowerCase();
  if (["ok", "success", "done", "passed", "pass", "completed"].includes(raw)) return "ok";
  if (["warn", "warning", "partial", "skipped", "skip"].includes(raw)) return "warn";
  if (["err", "error", "fail", "failed"].includes(raw)) return "err";
  return "info";
}

function normalizeResolveSteps(source: unknown): ResolveStep[] {
  if (!Array.isArray(source)) return [];
  return source.flatMap((item) => {
    if (typeof item === "string") {
      const text = item.trim();
      if (!text) return [];
      let status: ResolveStep["status"] = "info";
      if (/^(✓|\[ok\]|ok\b)/i.test(text)) status = "ok";
      else if (/^(✗|×|\[err|error\b|failed\b)/i.test(text)) status = "err";
      else if (/^(⚠|!|\[warn)/i.test(text)) status = "warn";
      return [{ status, text }];
    }
    if (!isDict(item)) return [];
    const status = normalizeStepStatus(pick(item, ["status", "level", "state", "tone"]));
    const rawHead = pickText(item, ["label", "title", "name", "head", "step"]);
    const head = RESOLVE_STEP_LABELS[rawHead] ?? rawHead;
    const body = pickText(item, ["message", "text", "detail", "description", "line"]);
    const text = head && body && head !== body ? `${head} → ${body}` : head || body;
    if (!text) return [];
    return [{ status, text }];
  });
}

export function normalizeResolveResponse(
  raw: unknown,
  ctx: { chatUrl: string; token: string },
): ResolveResult {
  const root: Dict = isDict(raw) ? raw : {};
  const resultContainer = pick(root, ["result", "data", "resolved"]);
  const resultDict: Dict | null = isDict(resultContainer) ? resultContainer : null;
  const nestedTarget = resultDict ? pick(resultDict, ["target", "audit_target", "resolved_target"]) : undefined;
  const directTarget = pick(root, ["target", "audit_target", "resolved_target"]);
  const targetObj: Dict = isDict(directTarget)
    ? directTarget
    : isDict(nestedTarget)
      ? nestedTarget
      : resultDict ?? root;
  const layers: Dict[] = resultDict ? [root, resultDict] : [root];

  const source = (keys: string[]): string => {
    const fromTarget = pickText(targetObj, keys);
    if (fromTarget) return fromTarget;
    for (const layer of layers) {
      const value = pickText(layer, keys);
      if (value) return value;
    }
    return "";
  };
  const sourceNum = (keys: string[]): number | null => {
    const fromTarget = pickNum(targetObj, keys);
    if (fromTarget !== null) return fromTarget;
    for (const layer of layers) {
      const value = pickNum(layer, keys);
      if (value !== null) return value;
    }
    return null;
  };

  const name = source(["name", "target_name", "scenario", "title"]);
  const base_url = source(["base_url", "preview_url", "url", "live_url", "live_url_base"]);
  const agent = source(["agent"]);
  const mode = source(["mode", "solution_mode", "solution"]);
  const model = source(["model"]);
  const session_id = source(["session_id", "sessionId", "sid"]);
  const chatUrl = source(["chat_url", "chatUrl"]) || ctx.chatUrl;
  // 网关鉴权 Cookie 优先用解析结果，缺失时自动继承本次粘贴的平台鉴权。
  const gateway_cookie = source(["gateway_cookie", "cookie", "auth_cookie"]) || ctx.token;
  // 已保存鉴权所属域名：目标上显式携带优先，其次解析接口返回的 host，最后回退对话链接域名。
  const credential_host =
    source(["credential_host"]) ||
    pickText(root, ["host"]) ||
    pickText(resultDict, ["host"]) ||
    hostOf(chatUrl);
  const source_dir = source(["source_dir", "source_path"]) || null;
  const user_prompt = source([
    "user_prompt",
    "prompt",
    "original_prompt",
    "user_request",
    "requirement",
  ]);

  const accountsRaw =
    pick(targetObj, ["accounts", "test_accounts", "users"]) ??
    layers.map((layer) => pick(layer, ["accounts", "test_accounts", "users"])).find((value) => value !== undefined);
  const accounts = normalizeAccounts(accountsRaw);

  const tokenUsageRaw =
    pickDict(targetObj, ["token_usage", "tokenUsage"]) ??
    layers
      .map((layer) => pickDict(layer, ["token_usage", "tokenUsage"]))
      .find((value) => value !== null);
  const token_usage = normalizeTokenUsage(tokenUsageRaw);

  const sourceSummaryRaw = source([
    "source_summary",
    "source_description",
    "source_label",
    "source_note",
    "snapshot_summary",
  ]);
  const sourceCountRaw = sourceNum([
    "snapshot_file_count",
    "source_file_count",
    "source_files_count",
    "file_count",
    "files_count",
    "source_count",
  ]);
  const sourceFilesRaw = layers
    .map((layer) => pick(layer, ["source_files", "files", "source_file_list"]))
    .find((value) => Array.isArray(value));
  const sourceCount =
    sourceCountRaw ?? (Array.isArray(sourceFilesRaw) ? sourceFilesRaw.length : null);

  let sourceSummary = sourceSummaryRaw;
  if (!sourceSummary) {
    if (sourceCount !== null && sourceCount > 0) {
      sourceSummary = source_dir
        ? `✓ 已拉取 ${sourceCount} 个前端/蓝图文件（${source_dir}）`
        : `✓ 已拉取 ${sourceCount} 个前端/蓝图文件`;
    } else if (sourceCount === 0) {
      sourceSummary = "未拉取到源码文件（自动跳过 Layer 1c 静态扫描）";
    } else if (source_dir) {
      sourceSummary = `✓ 源码快照已就绪（${source_dir}）`;
    } else {
      sourceSummary = "未提供源码快照（自动跳过 Layer 1c 静态扫描）";
    }
  }

  const target: ResolvedTarget = {
    name,
    base_url,
    agent,
    mode,
    model,
    session_id,
    gateway_cookie,
    source_dir,
    user_prompt,
    accounts,
    sourceSummary,
    chatUrl,
    credential_host,
    token_usage,
  };

  const errorText = pickText(root, ["error", "error_message"]) || pickText(resultDict, ["error", "error_message"]);
  const okFlag = pick(root, ["ok", "success"]) ?? pick(resultDict, ["ok", "success"]);
  const hasContent = Boolean(name || base_url || user_prompt || accounts.length > 0);
  const ok = !(okFlag === false || Boolean(errorText)) && hasContent;
  const message = errorText
    ? errorText
    : ok
      ? ""
      : "解析结果缺少制品名称与活体访问地址，请检查对话链接或手动填写";

  const rawSteps =
    pick(root, ["steps", "resolution_steps", "resolve_steps", "logs", "log", "resolution_log", "trace", "messages"]) ??
    pick(resultDict, ["steps", "resolution_steps", "logs", "log"]) ??
    pick(targetObj, ["steps", "resolution_steps", "logs", "log"]);
  const steps = normalizeResolveSteps(rawSteps);

  const postLine = `POST /api/resolvers/blade-agent  chat_url=${shorten(chatUrl, 62)}`;
  const resultSteps: ResolveStep[] = [];
  if (!(steps.length > 0 && steps[0].text.includes("/api/resolvers/blade-agent"))) {
    resultSteps.push({ status: "info", text: postLine });
  }
  resultSteps.push(...steps);

  if (steps.length === 0 && ok) {
    resultSteps.push({
      status: base_url ? "ok" : "warn",
      text: base_url ? `发现活体预览地址：${base_url}` : "未发现活体预览地址",
    });
    if (accounts.length > 0) {
      resultSteps.push({ status: "ok", text: `识别到 ${accounts.length} 个多角色测试账号` });
    }
    if (sourceSummary) {
      resultSteps.push({
        status: sourceSummary.startsWith("未提供") ? "warn" : "ok",
        text: sourceSummary,
      });
    }
    if (user_prompt) {
      resultSteps.push({ status: "ok", text: "抽取第 1 条用户需求原话" });
    }
  }
  if (!ok && errorText) {
    resultSteps.push({ status: "err", text: `✗ ${errorText}` });
  }

  // 解析过程中的非致命告警（例如端口为空回退消息提取、源码快照为空等）。
  const warningsRaw =
    pick(root, ["warnings"]) ?? pick(resultDict, ["warnings"]) ?? pick(targetObj, ["warnings"]);
  if (Array.isArray(warningsRaw)) {
    for (const warning of warningsRaw) {
      const text = asText(warning);
      if (text) resultSteps.push({ status: "warn", text });
    }
  }

  const savedFlag =
    pick(root, ["saved_credential", "credential_saved", "remembered"]) ??
    pick(resultDict, ["saved_credential", "credential_saved", "remembered"]);

  return {
    ok,
    message,
    target,
    steps: resultSteps,
    credentialSaved: savedFlag === true,
  };
}

/* ==========================================================================
   Layer 2 分布式执行节点（Runners / Layer2Job）
   ========================================================================== */

export const SUPPORTED_AGENTS: SupportedAgent[] = ["claude", "codex", "agy", "opencode"];

export function normalizeSupportedAgent(value: unknown, fallback: SupportedAgent = "claude"): SupportedAgent {
  const text = asText(value).toLowerCase();
  return (SUPPORTED_AGENTS as string[]).includes(text) ? (text as SupportedAgent) : fallback;
}

function normalizeBool(value: unknown, fallback = false): boolean {
  if (value === true || value === "true" || value === 1 || value === "1") return true;
  if (value === false || value === "false" || value === 0 || value === "0") return false;
  return fallback;
}

export function normalizeLayer2Config(raw: unknown): Layer2Config {
  const dict: Dict = isDict(raw) ? raw : {};
  const concurrency = pickNum(dict, ["worker_concurrency", "workerConcurrency", "concurrency"]) ?? 2;
  return {
    enabled: normalizeBool(dict.enabled, true),
    runner_id: pickText(dict, ["runner_id", "runnerId"]) || "",
    leader_agent: normalizeSupportedAgent(pick(dict, ["leader_agent", "leaderAgent"]), "claude"),
    leader_model: pickText(dict, ["leader_model", "leaderModel"]),
    worker_agent: normalizeSupportedAgent(pick(dict, ["worker_agent", "workerAgent"]), "agy"),
    worker_model: pickText(dict, ["worker_model", "workerModel"]),
    worker_concurrency: Math.max(1, Math.round(concurrency)),
    max_steps_per_mission:
      pickNum(dict, ["max_steps_per_mission", "maxStepsPerMission"]) ?? 25,
  };
}

function normalizeAgentCapability(raw: unknown): AgentCapability | null {
  if (typeof raw === "string") {
    const name = asText(raw).toLowerCase();
    if (!(SUPPORTED_AGENTS as string[]).includes(name)) return null;
    return { name: name as SupportedAgent, path: name, version: "", available: true };
  }
  if (!isDict(raw)) return null;
  const rawName = asText(pick(raw, ["name", "agent", "cli", "id"])).toLowerCase();
  if (!(SUPPORTED_AGENTS as string[]).includes(rawName)) return null;
  const availableRaw = pick(raw, ["available", "ok", "detected", "installed"]);
  return {
    name: rawName as SupportedAgent,
    path: pickText(raw, ["path", "bin", "executable", "command"]) || rawName,
    version: pickText(raw, ["version", "ver"]),
    available: availableRaw === undefined ? true : normalizeBool(availableRaw, true),
  };
}

export function normalizeRunnerNode(raw: unknown): RunnerNode {
  const dict: Dict = isDict(raw) ? raw : {};
  const runnerId = pickText(dict, ["runner_id", "id", "runnerId"]);
  const hostname = pickText(dict, ["hostname", "host", "machine_name"]);
  const rawStatus = pickText(dict, ["status", "state"]).toLowerCase();
  const pausedFlag = normalizeBool(pick(dict, ["paused", "is_paused"]), false);
  const status: RunnerNode["status"] =
    rawStatus === "online" || rawStatus === "paused" || rawStatus === "offline"
      ? rawStatus
      : pausedFlag
        ? "paused"
        : rawStatus === "active" || rawStatus === "connected"
          ? "online"
          : "offline";
  const paused = pausedFlag || status === "paused";
  const agentsRaw = Array.isArray(dict.agents) ? dict.agents : [];
  const agents = agentsRaw
    .map((item) => normalizeAgentCapability(item))
    .filter((item): item is AgentCapability => item !== null);
  return {
    runner_id: runnerId,
    name: pickText(dict, ["name", "label", "display_name"]) || hostname || runnerId || "未命名节点",
    hostname,
    os: pickText(dict, ["os", "platform", "system"]),
    arch: pickText(dict, ["arch", "architecture"]),
    status: paused ? "paused" : status,
    paused,
    agents,
    has_playwright: normalizeBool(
      pick(dict, ["has_playwright", "playwright", "playwright_ready"]),
      false,
    ),
    max_concurrency: Math.max(
      1,
      Math.round(pickNum(dict, ["max_concurrency", "maxConcurrency", "concurrency"]) ?? 1),
    ),
    active_jobs: Math.max(0, pickNum(dict, ["active_jobs", "activeJobs"]) ?? 0),
    last_seen_at: pickText(dict, ["last_seen_at", "lastSeenAt", "last_heartbeat_at", "last_heartbeat"]),
    created_at: pickText(dict, ["created_at", "createdAt"]),
  };
}

export function normalizeRunners(raw: unknown): RunnerNode[] {
  let items: unknown[] = [];
  if (Array.isArray(raw)) {
    items = raw;
  } else if (isDict(raw)) {
    const list = pick(raw, ["runners", "items", "nodes", "list", "data"]);
    if (Array.isArray(list)) items = list;
  }
  return items.filter(isDict).map((item) => normalizeRunnerNode(item));
}

export function normalizeEnrollCode(raw: unknown): EnrollCodeResponse {
  const root: Dict = isDict(raw) ? raw : {};
  const nested = pickDict(root, ["data", "enroll", "enrollment"]);
  const record: Dict = nested ?? root;
  const enrollCode =
    pickText(record, ["enroll_code", "code", "AUDIT_ENROLL_CODE"]) ||
    pickText(root, ["enroll_code", "code", "AUDIT_ENROLL_CODE"]);
  const hubUrl =
    pickText(record, ["hub_url", "hubUrl", "base_url"]) ||
    pickText(root, ["hub_url", "hubUrl", "base_url"]) ||
    (typeof window !== "undefined" ? window.location.origin : "");
  const fallbackCommand = `curl -fsSL ${hubUrl || "http://<app-audit-hub>"}/install-runner.sh | AUDIT_ENROLL_CODE=${enrollCode || "<code>"} sh`;
  return {
    enroll_code: enrollCode,
    expires_at: pickText(record, ["expires_at", "expiresAt"]) || pickText(root, ["expires_at", "expiresAt"]),
    install_command:
      pickText(record, ["install_command", "installCommand", "command"]) ||
      pickText(root, ["install_command", "installCommand", "command"]) ||
      fallbackCommand,
    hub_url: hubUrl,
  };
}

function normalizeTestMission(raw: unknown, index: number): TestMission {
  const dict: Dict = isDict(raw) ? raw : {};
  const rawStatus = pickText(dict, ["status", "state"]).toLowerCase();
  const status: TestMission["status"] =
    rawStatus === "pending" ||
    rawStatus === "running" ||
    rawStatus === "done" ||
    rawStatus === "failed"
      ? rawStatus
      : rawStatus === "completed" || rawStatus === "success"
        ? "done"
        : rawStatus === "error" || rawStatus === "fail"
          ? "failed"
          : "pending";
  return {
    mission_id: pickText(dict, ["mission_id", "id", "missionId"]) || `mission-${index + 1}`,
    title: pickText(dict, ["title", "name"]) || `测试任务 ${index + 1}`,
    role: pickText(dict, ["role", "account_role"]) || "",
    goal: pickText(dict, ["goal", "objective", "description"]) || "",
    boundary_checks: (Array.isArray(dict.boundary_checks) ? dict.boundary_checks : [])
      .map((item) => asText(item))
      .filter(Boolean),
    expected: pickText(dict, ["expected", "expectation"]) || "",
    status,
    steps_taken: Math.max(0, pickNum(dict, ["steps_taken", "stepsTaken", "steps"]) ?? 0),
    findings_count: Math.max(
      0,
      pickNum(dict, ["findings_count", "findingsCount", "findings"]) ?? 0,
    ),
    error: pickText(dict, ["error", "error_message"]) || "",
  };
}

function normalizeLayer2Logs(raw: unknown): Layer2Job["logs"] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    if (typeof item === "string") {
      const text = item.trim();
      return text ? [{ text }] : [];
    }
    if (!isDict(item)) return [];
    const text = pickText(item, ["text", "message", "line", "detail"]);
    if (!text) return [];
    return [
      {
        ts: pickText(item, ["ts", "time", "timestamp"]) || undefined,
        level: pickText(item, ["level", "severity", "tone"]) || undefined,
        text,
      },
    ];
  });
}

export function normalizeLayer2Job(raw: unknown): Layer2Job | null {
  if (!isDict(raw)) return null;
  const nested = pickDict(raw, ["job", "layer2", "layer2_job", "data"]);
  const record: Dict = nested ?? raw;
  const jobId = pickText(record, ["job_id", "id", "layer2_job_id"]) || pickText(raw, ["job_id", "id"]);
  const rawPhase = pickText(
    isDict(nested) ? nested : raw,
    ["phase", "status", "state"],
  ).toLowerCase();
  if (!jobId && !rawPhase && !isDict(record.config) && !Array.isArray(record.missions)) {
    return null;
  }
  const phase: Layer2Job["phase"] =
    rawPhase === "queued" ||
    rawPhase === "preflight" ||
    rawPhase === "planning" ||
    rawPhase === "executing" ||
    rawPhase === "reviewing" ||
    rawPhase === "completed" ||
    rawPhase === "failed"
      ? rawPhase
      : rawPhase === "done" || rawPhase === "success"
        ? "completed"
        : rawPhase === "error"
          ? "failed"
          : "queued";
  const missions = (Array.isArray(record.missions) ? record.missions : [])
    .filter(isDict)
    .map((item, index) => normalizeTestMission(item, index));
  return {
    job_id: jobId,
    audit_id: pickText(record, ["audit_id", "auditId"]),
    phase,
    config: normalizeLayer2Config(record.config ?? record.layer2_config),
    assigned_runner_id: pickText(record, [
      "assigned_runner_id",
      "runner_id",
      "assignedRunnerId",
    ]),
    missions,
    logs: normalizeLayer2Logs(record.logs),
    error: pickText(record, ["error", "error_message"]) || "",
    findings_added: Math.max(
      0,
      pickNum(record, ["findings_added", "findingsAdded"]) ?? 0,
    ),
    created_at: pickText(record, ["created_at", "createdAt"]),
    updated_at: pickText(record, ["updated_at", "updatedAt"]),
  };
}

/** 根因分布条形图颜色（未知归因回退到强调蓝）。 */
export function rootCauseColor(key: string): string {
  return ROOT_CAUSE_COLORS[key] ?? "var(--accent)";
}
