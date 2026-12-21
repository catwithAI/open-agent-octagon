import type {
  Attribution,
  AttributionCategory,
  AttributionSeverity,
  Benchmark,
  BenchmarkObservation,
  Diagnosis,
  DiagnosisEvidence,
  ModelDiagnosis,
  ObservationVerdict,
  ServerDiagnosisPayload,
  VerdictDecision,
} from "../api/types";

export const CATEGORY_LABELS: Record<AttributionCategory, string> = {
  instruction_drift: "指令遵循漂移",
  script_bug: "脚本 / 工具缺陷",
  prompt_overload: "指令过载 / 冲突",
  trigger_miss: "触发或上下文缺失",
  other: "其他根因",
};

export const SEVERITY_LABELS: Record<AttributionSeverity, string> = {
  high: "高优先级",
  medium: "中优先级",
  low: "低优先级",
};

export const DECISION_LABELS: Record<VerdictDecision, string> = {
  pass: "通过",
  warn: "告警",
  block: "不通过",
  infra_error: "基建异常",
};

const SEVERITY_WEIGHT: Record<AttributionSeverity, number> = {
  high: 0,
  medium: 1,
  low: 2,
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function asStringArray(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value
      .map((item) => (typeof item === "string" ? item : asString(asRecord(item).model ?? asRecord(item).name)))
      .filter(Boolean);
  }
  if (typeof value === "string" && value.trim()) return [value.trim()];
  return [];
}

export function decisionOf(observation: BenchmarkObservation): VerdictDecision {
  const treatment = observation.treatment ?? {};
  const evidence = asRecord(treatment.evidence);
  const verdict = asRecord(treatment.verdict);
  const raw = asString(verdict.decision);
  if (raw === "infra_error" || evidence.failure_kind === "infra") return "infra_error";
  if (raw === "pass" || raw === "warn" || raw === "block") return raw;
  return "block";
}

export function decisionScore(decision: VerdictDecision): number {
  if (decision === "pass") return 1;
  if (decision === "warn") return 0.5;
  return 0;
}

/* ---------- 真实自动质量分 / 人工评定 ---------- */

export interface ObservationQuality {
  /** 本次 observation 是否存在真实自动质量分（软评分或 L2 硬门禁）。 */
  hasAutoScore: boolean;
  /** 归一化到 0..1 的自动质量分；无自动分时为 null。 */
  score: number | null;
  /** 是否存在 L2 层硬门禁。 */
  hasL2Gate: boolean;
  /** 只有 L1 执行门禁，没有任何真实质量分。 */
  onlyL1: boolean;
  /** 本次出现的 score_hint 原始值（已归一化）。 */
  hints: number[];
}

function normalizeScoreHint(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  if (value < 0) return null;
  if (value <= 1) return value;
  if (value <= 100) return value / 100;
  return null;
}

function softFindingsOf(observation: BenchmarkObservation): Record<string, unknown>[] {
  const verdict = asRecord(observation.treatment?.verdict);
  const findings = verdict.soft_findings;
  if (!Array.isArray(findings)) return [];
  return findings.map((finding) => asRecord(finding));
}

function hardGatesOf(observation: BenchmarkObservation): Record<string, unknown>[] {
  const verdict = asRecord(observation.treatment?.verdict);
  const gates = verdict.hard_gates;
  if (!Array.isArray(gates)) return [];
  return gates.map((gate) => asRecord(gate));
}

/**
 * 判断一次 observation 是否带真实自动质量分：
 * - `verdict.soft_findings[*].score_hint` 是 number；或
 * - 存在 `layer === 'L2'` 的硬门禁（L2 才是产物质量层）。
 * 只有 L1 执行门禁（如自定义 Prompt 的 `__adhoc__`）时返回 false，绝不伪造 100 分。
 */
export function observationQuality(
  observation: BenchmarkObservation,
): ObservationQuality {
  const findings = softFindingsOf(observation);
  const hints = findings
    .map((finding) => normalizeScoreHint(finding.score_hint))
    .filter((value): value is number => value !== null);
  const gates = hardGatesOf(observation);
  const l2Gates = gates.filter((gate) => asString(gate.layer).toUpperCase() === "L2");
  const hasL2Gate = l2Gates.length > 0;
  const hasAutoScore = hints.length > 0 || hasL2Gate;

  let score: number | null = null;
  if (hints.length) {
    score = hints.reduce((sum, value) => sum + value, 0) / hints.length;
  } else if (hasL2Gate) {
    const passed = l2Gates.filter((gate) => asString(gate.status) === "passed").length;
    score = passed / l2Gates.length;
  }

  return {
    hasAutoScore,
    score,
    hasL2Gate,
    onlyL1:
      !hasAutoScore &&
      gates.length > 0 &&
      gates.every((gate) => asString(gate.layer).toUpperCase() !== "L2"),
    hints,
  };
}

export interface QualitySummary {
  /** 真实自动质量分（0..1）；全部仅有 L1 时为 null。 */
  autoScore: number | null;
  /** 有真实自动分的 observation 数。 */
  scored: number;
  /** observation 总数。 */
  total: number;
  /** 是否所有 observation 都只有 L1 执行门禁（没有真实质量分）。 */
  onlyL1: boolean;
}

/** 聚合一组 observation 的真实自动质量分；没有真实自动分时返回 null。 */
export function summarizeQuality(
  observations: BenchmarkObservation[],
): QualitySummary {
  let sum = 0;
  let count = 0;
  const qualities = observations.map(observationQuality);
  for (const quality of qualities) {
    if (quality.score !== null) {
      sum += quality.score;
      count += 1;
    }
  }
  return {
    autoScore: count ? sum / count : null,
    scored: count,
    total: observations.length,
    onlyL1: observations.length > 0 && count === 0,
  };
}

/** 人工评定 → 0..1 分数：good=100 / flawed=60 / bad=20，显式 score（0-100）优先。 */
export function reviewScore(review: { rating: string; score: number | null }): number {
  if (typeof review.score === "number" && Number.isFinite(review.score)) {
    const clamped = Math.min(100, Math.max(0, review.score));
    return clamped / 100;
  }
  if (review.rating === "good") return 1;
  if (review.rating === "flawed") return 0.6;
  return 0.2;
}

export const REVIEW_LABELS: Record<string, string> = {
  good: "👍 符合",
  flawed: "⚠️ 有瑕疵",
  bad: "👎 不符合",
};

export const REVIEW_RATING_OPTIONS = [
  { rating: "good", label: "👍 符合预期", short: "👍 符合" },
  { rating: "flawed", label: "⚠️ 有瑕疵", short: "⚠️ 有瑕疵" },
  { rating: "bad", label: "👎 不符合", short: "👎 不符合" },
] as const;

function gatesOf(observation: BenchmarkObservation) {
  const verdict = asRecord(observation.treatment?.verdict);
  const gates = verdict.hard_gates;
  if (!Array.isArray(gates)) return [];
  return gates
    .map((gate) => asRecord(gate))
    .filter((gate) => asString(gate.id))
    .map((gate) => ({
      id: asString(gate.id),
      status: asString(gate.status) || "unknown",
      detail: asString(gate.detail),
    }));
}

function costOf(observation: BenchmarkObservation) {
  const evidence = asRecord(observation.treatment?.evidence);
  const cost = asRecord(evidence.cost);
  const total = typeof cost.total_usd === "number" ? cost.total_usd : null;
  const duration =
    typeof cost.duration_seconds === "number" ? cost.duration_seconds : null;
  const status = asString(cost.status) || null;
  return { total, duration, status };
}

function categoryFromGate(gateId: string): AttributionCategory {
  const value = gateId.toLowerCase();
  if (/(script|tool|exec|shell|cmd|file|output|render)/.test(value)) return "script_bug";
  if (/(prompt|length|token|conflict|overload)/.test(value)) return "prompt_overload";
  if (/(trigger|context|discover|intent|route)/.test(value)) return "trigger_miss";
  return "instruction_drift";
}

function categoryFromText(text: string): AttributionCategory {
  const value = text.toLowerCase();
  if (/(跳过|遗漏|未执行|未运行|漏跑|忘)/.test(value)) return "instruction_drift";
  if (/(script|脚本|工具|命令|退出码|依赖|\.py)/.test(value)) return "script_bug";
  if (/(过长|精简|冲突|过载|token|上下文过长)/.test(value)) return "prompt_overload";
  if (/(触发|触发词|description|上下文缺失|未加载)/.test(value)) return "trigger_miss";
  if (/(指令|步骤|流程|约束|清单|checklist)/.test(value)) return "instruction_drift";
  return "other";
}

function suggestionFor(category: AttributionCategory): string {
  switch (category) {
    case "script_bug":
      return "修复 Skill 自带脚本的参数与异常处理，让弱模型遇到报错也能自愈；脚本退出码必须非零即失败并可读回原因。";
    case "prompt_overload":
      return "精简 SKILL.md 主指令，把长示例拆到 references/ 按需读取，删除相互冲突的条款，确保硬约束出现在开头。";
    case "trigger_miss":
      return "优化 frontmatter 的 description 触发描述，把关键约束前移到开头，避免长对话把规则冲掉。";
    case "instruction_drift":
    default:
      return "把软建议改为强制 Checklist / 完成门禁，并把靠自觉的判断下沉为确定性脚本，让弱模型无法跳过关键步骤。";
  }
}

function mapSeverity(raw: unknown, fallback: AttributionSeverity): AttributionSeverity {
  const value = String(raw ?? "").toLowerCase();
  if (["high", "critical", "blocker", "高", "必修"].includes(value)) return "high";
  if (["medium", "major", "中"].includes(value)) return "medium";
  if (["low", "minor", "低"].includes(value)) return "low";
  return fallback;
}

function mapCategory(raw: unknown, fallback: AttributionCategory): AttributionCategory {
  const value = String(raw ?? "").toLowerCase();
  if (value in CATEGORY_LABELS) return value as AttributionCategory;
  if (/(script|tool|脚本)/.test(value)) return "script_bug";
  if (/(overload|prompt|过载)/.test(value)) return "prompt_overload";
  if (/(trigger|context|触发)/.test(value)) return "trigger_miss";
  if (/(instruction|drift|指令)/.test(value)) return "instruction_drift";
  return fallback;
}

interface Group {
  agent: string;
  model: string;
  policyMode: string;
  observations: BenchmarkObservation[];
}

function groupObservations(observations: BenchmarkObservation[]): Group[] {
  const groups = new Map<string, Group>();
  for (const observation of observations) {
    const agent = observation.agent || "unknown-agent";
    const model = observation.model || "unknown-model";
    const policyMode = observation.policy_mode || "eval_unrestricted";
    const key = `${agent}|${model}|${policyMode}`;
    const group = groups.get(key);
    if (group) {
      group.observations.push(observation);
    } else {
      groups.set(key, { agent, model, policyMode, observations: [observation] });
    }
  }
  return [...groups.values()];
}

function aggregateModel(group: Group): ModelDiagnosis {
  const decisions = group.observations.map(decisionOf);
  const capabilityDecisions = decisions.filter((item) => item !== "infra_error");
  const passed = capabilityDecisions.filter((item) => item === "pass").length;
  const warned = capabilityDecisions.filter((item) => item === "warn").length;
  const blocked = capabilityDecisions.filter((item) => item === "block").length;
  const infra = decisions.filter((item) => item === "infra_error").length;

  let durationSum = 0;
  let durationCount = 0;
  let costSum = 0;
  let costCount = 0;
  let costStatus: string | null = null;
  const failedGates = new Set<string>();

  for (const observation of group.observations) {
    const decision = decisionOf(observation);
    const { total, duration, status } = costOf(observation);
    if (status === "settling") costStatus = "settling";
    else if (status && costStatus === null) costStatus = status;
    if (duration !== null && decision !== "infra_error") {
      durationSum += duration;
      durationCount += 1;
    }
    if (total !== null && decision !== "infra_error") {
      costSum += total;
      costCount += 1;
    }
    for (const gate of gatesOf(observation)) {
      if (gate.status !== "passed") failedGates.add(gate.id);
    }
  }

  const totalScore = capabilityDecisions.reduce(
    (sum, decision) => sum + decisionScore(decision),
    0,
  );

  return {
    agent: group.agent,
    model: group.model,
    runs: decisions.length,
    passed,
    warned,
    blocked,
    infra,
    capability: capabilityDecisions.length,
    passRate: capabilityDecisions.length ? passed / capabilityDecisions.length : null,
    avgScore: capabilityDecisions.length ? totalScore / capabilityDecisions.length : null,
    avgDurationSeconds: durationCount ? durationSum / durationCount : null,
    avgCostUsd: costCount ? costSum / costCount : null,
    costStatus,
    failedGates: [...failedGates].sort(),
  };
}

function buildGateAttributions(
  observations: BenchmarkObservation[],
  perModel: ModelDiagnosis[],
): Attribution[] {
  const byGate = new Map<
    string,
    { models: Set<string>; fails: number; total: number; evidence: DiagnosisEvidence[] }
  >();
  for (const observation of observations) {
    const decision = decisionOf(observation);
    if (decision === "infra_error") continue;
    const model = observation.model || "unknown-model";
    for (const gate of gatesOf(observation)) {
      const entry =
        byGate.get(gate.id) ??
        { models: new Set<string>(), fails: 0, total: 0, evidence: [] };
      entry.total += 1;
      if (gate.status !== "passed") {
        entry.fails += 1;
        entry.models.add(model);
        if (entry.evidence.length < 4) {
          entry.evidence.push({
            label: `${model} 第 ${(observation.repeat ?? 0) + 1} 次`,
            run_id: observation.treatment?.run_id ?? null,
            attempt_id: observation.treatment?.attempt_id ?? null,
            gate_id: gate.id,
          });
        }
      }
      byGate.set(gate.id, entry);
    }
  }

  const strongest = [...perModel].sort(
    (left, right) => (right.passRate ?? 0) - (left.passRate ?? 0),
  )[0];

  const attributions: Attribution[] = [];
  for (const [gateId, entry] of byGate) {
    if (entry.fails === 0) continue;
    const affected = [...entry.models];
    const weakOnly =
      strongest != null &&
      affected.length > 0 &&
      !affected.includes(strongest.model);
    const category = categoryFromGate(gateId);
    const severity: AttributionSeverity = affected.some(
      (model) => perModel.find((item) => item.model === model)?.passRate === 0,
    )
      ? "high"
      : weakOnly
        ? "medium"
        : "high";
    attributions.push({
      id: `gate:${gateId}`,
      category,
      severity,
      title: weakOnly
        ? `弱模型在硬门禁 ${gateId} 上偶发失败`
        : `全模型共性失败：硬门禁 ${gateId} 未通过`,
      detail: `${entry.fails}/${entry.total} 次执行未通过 ${gateId}；受影响模型：${affected.join("、")}${
        weakOnly && strongest ? `（强模型 ${strongest.model} 保持通过，属于弱模型专属失败）` : "，强模型同样失败，说明 Skill 设计或脚本存在硬伤"
      }。`,
      models: affected,
      evidence: entry.evidence,
      suggestion: suggestionFor(category),
      acceptance: `复测中 ${affected.join("、")} 连续 3 次均通过 ${gateId}，且强模型保持零回归。`,
    });
  }
  return attributions;
}

function buildChangeAttributions(
  observations: BenchmarkObservation[],
): Attribution[] {
  const attributions: Attribution[] = [];
  const seen = new Set<string>();
  for (const observation of observations) {
    const decision = decisionOf(observation);
    if (decision === "infra_error") continue;
    const verdict = asRecord(observation.treatment?.verdict) as ObservationVerdict;
    const changes = Array.isArray(verdict.requested_changes)
      ? verdict.requested_changes
      : [];
    for (const change of changes) {
      const area = asString(change.area) || "Skill 指令";
      const problem = asString(change.problem);
      const request = asString(change.request);
      const acceptance = asString(change.acceptance_signal);
      if (!problem && !request) continue;
      const key = `${area}|${problem}|${request}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const category = categoryFromText(`${area} ${problem}`);
      attributions.push({
        id: `change:${key}`,
        category,
        severity: mapSeverity(change.priority, decision === "block" ? "high" : "medium"),
        title: `内核反馈：${area}`,
        detail: problem || "内核在本次执行中要求修改该区域。",
        models: [observation.model || "unknown-model"],
        evidence: [
          {
            label: `${observation.model} 第 ${(observation.repeat ?? 0) + 1} 次`,
            run_id: observation.treatment?.run_id ?? null,
            attempt_id: observation.treatment?.attempt_id ?? null,
          },
        ],
        suggestion: request || suggestionFor(category),
        acceptance: acceptance || `复测中该区域不再出现同类反馈。`,
      });
    }
  }
  return attributions;
}

function buildDecisionAttributions(
  observations: BenchmarkObservation[],
  perModel: ModelDiagnosis[],
): Attribution[] {
  const weakest = [...perModel].sort(
    (left, right) => (left.passRate ?? 1) - (right.passRate ?? 1),
  )[0];
  if (!weakest || weakest.passRate === null || weakest.passRate >= 1) return [];

  const failures = observations.filter(
    (observation) =>
      (observation.model || "") === weakest.model &&
      ["block", "warn"].includes(decisionOf(observation)),
  );
  if (failures.length === 0) return [];

  const reason =
    asString(asRecord(failures[0].treatment?.verdict).decision_reason) ||
    "执行未能满足硬门禁要求。";
  const category = categoryFromText(reason);
  return [
    {
      id: `model:${weakest.model}`,
      category,
      severity: weakest.passRate === 0 ? "high" : "medium",
      title: `${weakest.model} 稳定性不足（${weakest.passed}/${weakest.capability} 通过）`,
      detail: reason,
      models: [weakest.model],
      evidence: failures.slice(0, 3).map((observation) => ({
        label: `${weakest.model} 第 ${(observation.repeat ?? 0) + 1} 次`,
        run_id: observation.treatment?.run_id ?? null,
        attempt_id: observation.treatment?.attempt_id ?? null,
      })),
      suggestion: suggestionFor(category),
      acceptance: `复测中 ${weakest.model} 达到 ${weakest.capability || 3}/${weakest.capability || 3} 稳定通过，且强模型零回归。`,
    },
  ];
}

/** 从一次完成的评测确定性推导 L1 归因（服务端 /diagnosis 不可用时的兜底）。 */
export function deriveDiagnosis(benchmark: Benchmark): Diagnosis {
  const observations = (benchmark.observations ?? []).filter(Boolean);
  const groups = groupObservations(observations);
  const perModel = groups.map(aggregateModel);
  const capabilityObservations = observations.filter(
    (observation) => decisionOf(observation) !== "infra_error",
  );
  const passed = capabilityObservations.filter(
    (observation) => decisionOf(observation) === "pass",
  ).length;
  const infra = observations.length - capabilityObservations.length;

  const attributions: Attribution[] = [
    ...buildGateAttributions(capabilityObservations, perModel),
    ...buildChangeAttributions(observations),
    ...buildDecisionAttributions(observations, perModel),
  ];

  const deduped = new Map<string, Attribution>();
  for (const attribution of attributions) {
    if (!deduped.has(attribution.id)) deduped.set(attribution.id, attribution);
  }
  const sorted = [...deduped.values()]
    .sort(
      (left, right) =>
        SEVERITY_WEIGHT[left.severity] - SEVERITY_WEIGHT[right.severity],
    )
    .slice(0, 8);

  return {
    source: "derived",
    total: observations.length,
    passed,
    infra,
    capability: capabilityObservations.length,
    passRate: capabilityObservations.length ? passed / capabilityObservations.length : null,
    perModel,
    attributions: sorted,
  };
}

function mapServerAttributions(raw: unknown): Attribution[] {
  const list = Array.isArray(raw) ? raw : [];
  const attributions: Attribution[] = [];
  for (const item of list) {
    const record = asRecord(item);
    const title = asString(record.title ?? record.name ?? record.summary);
    const detail = asString(
      record.detail ?? record.description ?? record.problem ?? record.reason,
    );
    if (!title && !detail) continue;
    const category = mapCategory(
      record.category ?? record.root_cause ?? record.type,
      categoryFromText(`${title} ${detail}`),
    );
    const models = asStringArray(
      record.affected_models ?? record.models ?? record.model,
    );
    const rawEvidence = Array.isArray(record.evidence)
      ? record.evidence
      : Array.isArray(record.evidence_anchors)
        ? record.evidence_anchors
        : Array.isArray(record.anchors)
          ? record.anchors
          : [];
    const evidence: DiagnosisEvidence[] = rawEvidence.slice(0, 4).map((entry) => {
      if (typeof entry === "string") return { label: entry };
      const recordEntry = asRecord(entry);
      const agent = asString(recordEntry.agent);
      const model = asString(recordEntry.model);
      return {
        label:
          asString(recordEntry.label ?? recordEntry.summary) ||
          [agent, model].filter(Boolean).join(" / ") ||
          undefined,
        run_id: asString(recordEntry.run_id) || null,
        attempt_id: asString(recordEntry.attempt_id) || null,
        gate_id: asString(recordEntry.gate_id ?? recordEntry.gate) || null,
        url: asString(recordEntry.kernel_run_url) || null,
      };
    });
    attributions.push({
      id: asString(record.id) || `server:${attributions.length}`,
      category,
      severity: mapSeverity(record.severity ?? record.priority, "medium"),
      title: title || detail.slice(0, 40),
      detail: detail || title,
      models,
      evidence,
      suggestion:
        asString(record.suggestion ?? record.request ?? record.recommendation) ||
        suggestionFor(category),
      acceptance:
        asString(record.acceptance ?? record.acceptance_signal ?? record.signal) ||
        "复测达到目标模型的 3/3 稳定通过，并保持强模型零回归。",
    });
  }
  return attributions;
}

function mapServerModels(raw: unknown): ModelDiagnosis[] {
  if (!Array.isArray(raw)) return [];
  const models: ModelDiagnosis[] = [];
  for (const item of raw) {
    const record = asRecord(item);
    const model = asString(record.model);
    if (!model) continue;
    const capability = Number(record.capability_runs ?? 0) || 0;
    const passed = Number(record.passed_runs ?? 0) || 0;
    const failed = Number(record.failed_runs ?? 0) || 0;
    const runs = Array.isArray(record.runs) ? record.runs.map(asRecord) : [];
    const warned = runs.filter((entry) => entry.decision === "warn").length;
    const blocked = runs.filter((entry) => entry.decision === "block").length;
    const failedGates = Array.isArray(record.failed_gates)
      ? record.failed_gates
          .map((gate) => asString(asRecord(gate).id))
          .filter(Boolean)
      : [];
    models.push({
      agent: asString(record.agent) || "unknown-agent",
      model,
      runs: Number(record.total_runs ?? 0) || 0,
      passed,
      warned: warned || Math.max(0, failed - blocked),
      blocked: blocked || failed,
      infra: Number(record.infra_error_runs ?? 0) || 0,
      capability,
      passRate:
        typeof record.pass_rate === "number"
          ? record.pass_rate
          : capability
            ? passed / capability
            : null,
      avgScore:
        typeof record.avg_decision_score === "number"
          ? record.avg_decision_score
          : null,
      avgDurationSeconds:
        typeof record.avg_duration_seconds === "number"
          ? record.avg_duration_seconds
          : null,
      avgCostUsd:
        typeof record.avg_cost_usd === "number" ? record.avg_cost_usd : null,
      costStatus: null,
      failedGates,
    });
  }
  return models;
}

/**
 * 服务端 `/v1/benchmarks/{id}/diagnosis` 若可用则复用其归因文案与逐模型摘要，
 * 指标永远以本次 benchmark 的观测为准兜底（避免两端口径漂移）。
 */
export function normalizeDiagnosis(
  payload: ServerDiagnosisPayload | null,
  benchmark: Benchmark,
): Diagnosis {
  const derived = deriveDiagnosis(benchmark);
  if (!payload) return derived;
  const serverAttributions = mapServerAttributions(
    payload.attributions ?? payload.suggestions ?? payload.findings,
  );
  const serverModels = mapServerModels(payload.models);
  return {
    ...derived,
    source: serverAttributions.length ? "server" : derived.source,
    perModel: serverModels.length ? serverModels : derived.perModel,
    attributions: serverAttributions.length
      ? serverAttributions
      : derived.attributions,
  };
}