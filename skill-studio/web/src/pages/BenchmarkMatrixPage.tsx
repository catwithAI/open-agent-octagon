import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, readableError } from "../api/client";
import type {
  Attribution,
  Benchmark,
  BenchmarkObservation,
  BenchmarkSummary,
  Diagnosis,
  ReviewItem,
  SkillPassport,
  VerdictDecision,
} from "../api/types";
import { Badge, decisionTone, passTone, type BadgeTone } from "../components/Badge";
import { ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import ArtifactCompareSection, {
  REVIEW_TONE,
  type ArtifactEditRequest,
} from "../components/ArtifactCompareSection";
import InlineSkillEditorDrawer from "../components/InlineSkillEditorDrawer";
import {
  CATEGORY_LABELS,
  DECISION_LABELS,
  REVIEW_LABELS,
  SEVERITY_LABELS,
  decisionOf,
  normalizeDiagnosis,
  reviewScore,
  summarizeQuality,
} from "../lib/diagnosis";
import {
  formatDateTime,
  formatSeconds,
  formatUsd,
  percent,
  scenarioDisplay,
  score100,
  shortHash,
} from "../lib/format";

const DEFAULT_KERNEL_BASE = "http://127.0.0.1:8100";

const OVERALL_LABELS: Record<string, string> = {
  pass: "PASS · 通过",
  warn: "WARN · 告警",
  block: "BLOCK · 不通过",
  infra_error: "INFRA · 待重试",
};

const SEVERITY_TONE: Record<string, BadgeTone> = {
  high: "red",
  medium: "amber",
  low: "blue",
};

const CATEGORY_TONE: Record<string, BadgeTone> = {
  instruction_drift: "amber",
  script_bug: "red",
  prompt_overload: "purple",
  trigger_miss: "blue",
  other: "muted",
};

const TARGET_STATUS_LABELS: Record<string, string> = {
  pending: "排队中",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
};

interface ModelRow {
  agent: string;
  model: string;
  decisions: {
    decision: VerdictDecision;
    runId: string | null;
    attemptId: string | null;
  }[];
  attemptIds: string[];
  passed: number;
  capability: number;
  infra: number;
  passRate: number | null;
  /** 仅真实自动质量分（软评分 / L2 硬门禁）；仅有 L1 时为 null。 */
  autoScore: number | null;
  qualityScored: number;
  qualityTotal: number;
  onlyL1: boolean;
  failedGates: string[];
  avgDuration: number | null;
  avgCost: number | null;
  costStatus: string | null;
  prevPassed: number | null;
  prevCapability: number | null;
}

function trimBase(base: string): string {
  return base.replace(/\/+$/, "");
}

function kernelRunUrl(base: string, runId: string): string {
  return `${trimBase(base)}/runs/${encodeURIComponent(runId)}`;
}

function buildModelRows(
  benchmark: Benchmark,
  previous: BenchmarkSummary | null,
): ModelRow[] {
  const groups = new Map<
    string,
    { agent: string; model: string; observations: BenchmarkObservation[] }
  >();
  for (const observation of benchmark.observations ?? []) {
    const agent = observation.agent || "unknown-agent";
    const model = observation.model || "unknown-model";
    const key = `${agent}|${model}|${observation.policy_mode ?? "eval_unrestricted"}`;
    const group = groups.get(key);
    if (group) {
      group.observations.push(observation);
    } else {
      groups.set(key, { agent, model, observations: [observation] });
    }
  }

  const rows: ModelRow[] = [];
  for (const group of groups.values()) {
    const sorted = [...group.observations].sort(
      (left, right) => (left.repeat ?? 0) - (right.repeat ?? 0),
    );
    const decisions = sorted.map((observation) => ({
      decision: decisionOf(observation),
      runId: observation.treatment?.run_id ?? null,
      attemptId: observation.treatment?.attempt_id ?? null,
    }));
    const capabilityDecisions = decisions.filter(
      (entry) => entry.decision !== "infra_error",
    );
    const passed = capabilityDecisions.filter((entry) => entry.decision === "pass").length;
    let durationSum = 0;
    let durationCount = 0;
    let costSum = 0;
    let costCount = 0;
    let costStatus: string | null = null;
    const failedGates = new Set<string>();

    for (const observation of sorted) {
      if (decisionOf(observation) === "infra_error") continue;
      const cost = observation.treatment?.evidence?.cost;
      if (typeof cost?.duration_seconds === "number") {
        durationSum += cost.duration_seconds;
        durationCount += 1;
      }
      if (typeof cost?.total_usd === "number") {
        costSum += cost.total_usd;
        costCount += 1;
      }
      if (cost?.status === "settling") costStatus = "settling";
      else if (cost?.status && costStatus === null) costStatus = cost.status;
      for (const gate of observation.treatment?.verdict?.hard_gates ?? []) {
        if (gate.status !== "passed") failedGates.add(gate.id);
      }
    }

    const previousModel =
      previous?.per_model.find(
        (entry) => entry.model === group.model && entry.agent === group.agent,
      ) ?? previous?.per_model.find((entry) => entry.model === group.model);

    const quality = summarizeQuality(sorted);

    rows.push({
      agent: group.agent,
      model: group.model,
      decisions,
      attemptIds: decisions
        .map((entry) => entry.attemptId)
        .filter((value): value is string => Boolean(value)),
      passed,
      capability: capabilityDecisions.length,
      infra: decisions.length - capabilityDecisions.length,
      passRate: capabilityDecisions.length ? passed / capabilityDecisions.length : null,
      autoScore: quality.autoScore,
      qualityScored: quality.scored,
      qualityTotal: quality.total,
      onlyL1: quality.onlyL1,
      failedGates: [...failedGates].sort(),
      avgDuration: durationCount ? durationSum / durationCount : null,
      avgCost: costCount ? costSum / costCount : null,
      costStatus,
      prevPassed: previousModel ? previousModel.passed_runs : null,
      prevCapability: previousModel ? previousModel.capability_runs : null,
    });
  }
  return rows.sort((left, right) => (right.passRate ?? -1) - (left.passRate ?? -1));
}

function compatibilityBadge(row: ModelRow): { tone: BadgeTone; text: string } {
  if (row.passRate === null) {
    return { tone: "muted", text: "基建异常（已剔除）" };
  }
  if (row.passRate >= 1) {
    return { tone: "green", text: `稳定通过 (${row.passed}/${row.capability})` };
  }
  if (row.passRate <= 0) {
    return { tone: "red", text: `不可用 (0/${row.capability})` };
  }
  return { tone: "amber", text: `偶发不稳定 (${row.passed}/${row.capability})` };
}

function DeltaBadge({ row }: { row: ModelRow }) {
  if (row.prevPassed === null || row.prevCapability === null) {
    return <Badge tone="muted">无上一版基线</Badge>;
  }
  const delta = row.passed - row.prevPassed;
  if (delta > 0) {
    return (
      <Badge tone="green">
        +{delta} · {row.prevPassed}/{row.prevCapability} → {row.passed}/{row.capability}
      </Badge>
    );
  }
  if (delta < 0) {
    return (
      <Badge tone="red">
        {delta} · 回归告警（{row.prevPassed}/{row.prevCapability} → {row.passed}/{row.capability}）
      </Badge>
    );
  }
  return (
    <Badge tone="blue">
      {row.prevPassed}/{row.prevCapability} → {row.passed}/{row.capability} 保持
    </Badge>
  );
}

function dotClass(decision: VerdictDecision): string {
  if (decision === "pass") return "run-dot dot-pass";
  if (decision === "warn") return "run-dot dot-warn";
  if (decision === "block") return "run-dot dot-block";
  return "run-dot dot-infra";
}

function latestReviewFor(
  attemptIds: string[],
  reviewMap: Map<string, ReviewItem>,
): ReviewItem | null {
  let latest: ReviewItem | null = null;
  for (const attemptId of attemptIds) {
    const review = reviewMap.get(attemptId);
    if (!review) continue;
    if (!latest || review.updated_at > latest.updated_at) latest = review;
  }
  return latest;
}

function QualityCell({
  row,
  review,
}: {
  row: ModelRow;
  review: ReviewItem | null;
}) {
  if (review) {
    return (
      <div className="quality-cell" data-testid="quality-review">
        <Badge tone={REVIEW_TONE[review.rating] ?? "muted"}>
          {REVIEW_LABELS[review.rating] ?? review.rating}
        </Badge>
        <strong>{score100(reviewScore(review))}</strong>
        <span className="quality-note">人工抽检</span>
      </div>
    );
  }
  if (row.autoScore !== null) {
    return (
      <div className="quality-cell" data-testid="quality-auto">
        <strong>{score100(row.autoScore)}</strong>
        <span className="quality-note">
          自动评分 · {row.qualityScored}/{row.qualityTotal}
        </span>
      </div>
    );
  }
  return (
    <div className="quality-cell" data-testid="quality-pending">
      <span className="quality-pending-label">
        {row.onlyL1 ? "待评定（仅 L1 跑通）" : "待评定"}
      </span>
      <span className="quality-note">请在下方对照产物抽检评定</span>
    </div>
  );
}

function ProblemList({
  reviews,
  attributions,
  kernelBase,
  assetId,
  benchmarkId,
  observationByAttempt,
  onEditSkill,
}: {
  reviews: ReviewItem[];
  attributions: Attribution[];
  kernelBase: string;
  assetId: string;
  benchmarkId: string;
  observationByAttempt: Map<string, BenchmarkObservation>;
  onEditSkill: (request: ArtifactEditRequest) => void;
}) {
  const manualProblems = reviews.filter(
    (review) => review.rating !== "good" || review.note.trim().length > 0,
  );
  return (
    <div className="card problem-list" data-testid="problem-list">
      <div className="card-header">
        <div>
          <div className="card-title">问题清单（L1 归因 + 人工抽检）</div>
          <div className="card-sub">
            先看模型真实产物，再把人工发现的问题和 L1 失败一起作为改写依据。
          </div>
        </div>
        <Badge tone={manualProblems.length || attributions.length ? "amber" : "green"}>
          {manualProblems.length + attributions.length} 条问题
        </Badge>
      </div>

      {manualProblems.length === 0 && attributions.length === 0 ? (
        <div className="notice">全部模型通过 L1，且尚未记录人工抽检问题。</div>
      ) : null}

      {manualProblems.length ? (
        <div className="problem-group">
          <div className="problem-group-title">人工抽检问题备注</div>
          {manualProblems.map((review) => {
            const observation = observationByAttempt.get(review.attempt_id);
            return (
              <div
                className="suggestion"
                key={`review-${review.attempt_id}`}
                data-testid="manual-review-item"
              >
                <div className="suggestion-head">
                  <strong>
                    <span className="mono">{review.model}</span>
                    <span style={{ marginLeft: 8 }}>
                      <Badge tone={REVIEW_TONE[review.rating] ?? "muted"}>
                        {REVIEW_LABELS[review.rating] ?? review.rating}
                      </Badge>
                    </span>
                  </strong>
                  <Badge tone="muted">{score100(reviewScore(review))} 分</Badge>
                </div>
                <p>{review.note.trim() || "未填写具体问题备注。"}</p>
                <div className="suggestion-actions">
                  <button
                    className="btn btn-sm btn-primary"
                    type="button"
                    onClick={() =>
                      onEditSkill({
                        attemptId: review.attempt_id,
                        model: review.model,
                        agent: review.agent,
                        repeat: observation?.repeat ?? 0,
                        note: review.note,
                      })
                    }
                  >
                    针对此问题改 Skill →
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {attributions.length ? (
        <div className="problem-group">
          <div className="problem-group-title">L1 归因与优化建议</div>
          {attributions.slice(0, 5).map((attribution) => (
            <div className="suggestion" key={`problem-${attribution.id}`}>
              <div className="suggestion-head">
                <strong>
                  {attribution.title}
                  <span style={{ marginLeft: 8 }}>
                    <Badge tone={CATEGORY_TONE[attribution.category] ?? "muted"}>
                      {CATEGORY_LABELS[attribution.category]}
                    </Badge>
                  </span>
                </strong>
                <Badge tone={SEVERITY_TONE[attribution.severity] ?? "muted"}>
                  {SEVERITY_LABELS[attribution.severity]}
                </Badge>
              </div>
              <p>{attribution.detail}</p>
              <div className="suggestion-signal" style={{ marginBottom: 6 }}>
                建议：{attribution.suggestion}
              </div>
              <div className="suggestion-actions">
                <button
                  className="btn btn-sm btn-primary"
                  type="button"
                  onClick={() =>
                    onEditSkill({
                      attemptId:
                        attribution.evidence[0]?.attempt_id ?? `attribution:${attribution.id}`,
                      model: attribution.models[0] ?? "",
                      agent: "",
                      repeat: attribution.evidence[0]?.attempt_id
                        ? observationByAttempt.get(attribution.evidence[0].attempt_id)?.repeat ?? 0
                        : 0,
                      note: `${attribution.title}：${attribution.detail}`,
                    })
                  }
                >
                  针对此问题改 Skill →
                </button>
                {assetId ? (
                  <Link
                    className="btn btn-sm"
                    to={`/assets/${assetId}/edit?fromBenchmark=${benchmarkId}`}
                  >
                    去独立编辑页
                  </Link>
                ) : null}
                {attribution.evidence[0]?.run_id ? (
                  <a
                    className="btn btn-sm"
                    href={
                      attribution.evidence[0].url ??
                      kernelRunUrl(kernelBase, attribution.evidence[0].run_id)
                    }
                    target="_blank"
                    rel="noreferrer"
                  >
                    Kernel 轨迹 ↗
                  </a>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function RunDot({
  index,
  decision,
  runId,
  kernelBase,
}: {
  index: number;
  decision: VerdictDecision;
  runId: string | null;
  kernelBase: string;
}) {
  const label = `第 ${index + 1} 次：${DECISION_LABELS[decision]}`;
  if (!runId) {
    return (
      <span className={dotClass(decision)} title={label}>
        {index + 1}
      </span>
    );
  }
  return (
    <a
      className={dotClass(decision)}
      href={kernelRunUrl(kernelBase, runId)}
      target="_blank"
      rel="noreferrer"
      title={`${label} · 打开 Kernel 轨迹`}
      aria-label={`${label} · 打开 Kernel 轨迹`}
    >
      {index + 1}
    </a>
  );
}

function AttributionCard({
  attribution,
  kernelBase,
  assetId,
  benchmarkId,
}: {
  attribution: Attribution;
  kernelBase: string;
  assetId: string;
  benchmarkId: string;
}) {
  return (
    <div className="suggestion" data-testid="attribution-card">
      <div className="suggestion-head">
        <strong>
          {attribution.title}
          <span style={{ marginLeft: 8 }}>
            <Badge tone={CATEGORY_TONE[attribution.category] ?? "muted"}>
              {CATEGORY_LABELS[attribution.category]}
            </Badge>
          </span>
        </strong>
        <Badge tone={SEVERITY_TONE[attribution.severity] ?? "muted"}>
          {SEVERITY_LABELS[attribution.severity]}
        </Badge>
      </div>
      <p>{attribution.detail}</p>
      {attribution.models.length ? (
        <p style={{ fontSize: 12 }}>
          受影响模型：{attribution.models.join("、")}
        </p>
      ) : null}
      <div className="suggestion-signal" style={{ marginBottom: 6 }}>
        建议：{attribution.suggestion}
      </div>
      <div className="suggestion-signal" style={{ marginBottom: 6 }}>
        验收信号：{attribution.acceptance}
      </div>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
        }}
      >
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontSize: 11.5 }}>
          {attribution.evidence.length ? (
            attribution.evidence.map((evidence, index) => (
              <span key={`${attribution.id}-evidence-${index}`}>
                {evidence.run_id || evidence.url ? (
                  <a
                    href={
                      evidence.url ??
                      kernelRunUrl(kernelBase, evidence.run_id ?? "")
                    }
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: "var(--accent)" }}
                  >
                    {evidence.label ?? "证据"} · Kernel ↗
                  </a>
                ) : (
                  <span style={{ color: "var(--text-dim)" }}>
                    {evidence.label ?? "证据"}
                    {evidence.attempt_id ? ` · ${shortHash(evidence.attempt_id, 6)}` : ""}
                  </span>
                )}
              </span>
            ))
          ) : (
            <span style={{ color: "var(--text-dim)" }}>无单次证据锚点</span>
          )}
        </div>
        {assetId ? (
          <Link
            className="btn btn-sm btn-primary"
            to={`/assets/${assetId}/edit?fromBenchmark=${benchmarkId}`}
          >
            去改写 SKILL.md
          </Link>
        ) : (
          <span className="badge badge-muted">缺少资产 ID，无法跳转编辑器</span>
        )}
      </div>
    </div>
  );
}

export default function BenchmarkMatrixPage() {
  const { id } = useParams<{ id: string }>();
  const benchmarkId = id ?? "";
  const toast = useToast();

  const [benchmark, setBenchmark] = useState<Benchmark | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null);
  const [previous, setPrevious] = useState<BenchmarkSummary | null>(null);
  const [passport, setPassport] = useState<SkillPassport | null>(null);
  const [passportBusy, setPassportBusy] = useState(false);
  const [passportOpen, setPassportOpen] = useState(false);
  const [reviews, setReviews] = useState<ReviewItem[]>([]);
  const [splitMode, setSplitMode] = useState(false);
  const [problemContext, setProblemContext] = useState<ArtifactEditRequest | null>(null);
  const [kernelBase, setKernelBase] = useState(DEFAULT_KERNEL_BASE);
  const finalized = useRef<string | null>(null);

  const fetchBenchmark = useCallback(async () => {
    if (!benchmarkId) return;
    try {
      const value = await api.getBenchmark(benchmarkId);
      setBenchmark(value);
      setError(null);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setLoading(false);
    }
  }, [benchmarkId]);

  useEffect(() => {
    setBenchmark(null);
    setDiagnosis(null);
    setPrevious(null);
    setPassport(null);
    setReviews([]);
    setSplitMode(false);
    setProblemContext(null);
    setError(null);
    setLoading(true);
    finalized.current = null;
    void fetchBenchmark();
    api
      .getCapabilities()
      .then((capabilities) => {
        if (capabilities.kernel_web_base_url) {
          setKernelBase(capabilities.kernel_web_base_url);
        }
      })
      .catch(() => {
        // 证书与目录不可用时仍可查看评测结果，保留默认 Kernel 地址。
      });
  }, [fetchBenchmark]);

  const isRunning = benchmark?.status === "running";

  useEffect(() => {
    if (!isRunning) return;
    const timer = window.setInterval(() => {
      void fetchBenchmark();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [isRunning, fetchBenchmark]);

  useEffect(() => {
    if (!benchmark || benchmark.status !== "completed") return;
    const key = `${benchmark.benchmark_id}:${benchmark.snapshot_hash}`;
    if (finalized.current === key) return;
    finalized.current = key;

    setDiagnosis(normalizeDiagnosis(null, benchmark));
    api
      .getBenchmarkDiagnosis(benchmark.benchmark_id)
      .then((payload) => setDiagnosis(normalizeDiagnosis(payload, benchmark)))
      .catch(() => {
        // 服务端 L1 诊断接口尚未就绪时，保留确定性本地归因。
      });

    const assetId = benchmark.asset?.studio_asset_id ?? benchmark.studio_asset_id;
    if (!assetId) return;

    api
      .getAsset(assetId)
      .then((asset) => {
        const list = [...(asset.snapshots ?? [])].sort((left, right) =>
          left.created_at.localeCompare(right.created_at),
        );
        const index = list.findIndex(
          (snapshot) => snapshot.snapshot_hash === benchmark.snapshot_hash,
        );
        for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
          const candidate = list[cursor];
          if (candidate.latest_benchmark) {
            setPrevious(candidate.latest_benchmark);
            break;
          }
        }
      })
      .catch(() => {
        // 无上一版对比时矩阵照常展示。
      });

    api
      .listPassports(assetId)
      .then((result) => {
        const existing = result.items.find(
          (item) => item.evaluation?.benchmark_id === benchmark.benchmark_id,
        );
        if (existing) setPassport(existing);
      })
      .catch(() => {
        // 证书列表失败不影响矩阵与归因。
      });
  }, [benchmark]);

  useEffect(() => {
    if (!benchmark || benchmark.status !== "completed") return;
    let cancelled = false;
    api
      .listReviews(benchmark.benchmark_id)
      .then((result) => {
        if (!cancelled) setReviews(Array.isArray(result.items) ? result.items : []);
      })
      .catch(() => {
        // 人工评定接口尚未就绪时，质量列保持「待评定」，不阻塞矩阵展示。
      });
    return () => {
      cancelled = true;
    };
  }, [benchmark]);

  const reviewMap = useMemo(() => {
    const map = new Map<string, ReviewItem>();
    for (const review of reviews) map.set(review.attempt_id, review);
    return map;
  }, [reviews]);

  const observationByAttempt = useMemo(() => {
    const map = new Map<string, BenchmarkObservation>();
    for (const observation of benchmark?.observations ?? []) {
      const attemptId = observation.treatment?.attempt_id;
      if (attemptId) map.set(attemptId, observation);
    }
    return map;
  }, [benchmark]);

  const rows = useMemo(
    () => (benchmark && benchmark.status === "completed"
      ? buildModelRows(benchmark, previous)
      : []),
    [benchmark, previous],
  );

  const capabilityTotal = rows.reduce((sum, row) => sum + row.capability, 0);
  const passedTotal = rows.reduce((sum, row) => sum + row.passed, 0);
  const infraTotal = rows.reduce((sum, row) => sum + row.infra, 0);
  const autoScoredTotal = rows.reduce((sum, row) => sum + row.qualityScored, 0);
  const weightedScore = rows.reduce(
    (sum, row) => sum + (row.autoScore ?? 0) * row.qualityScored,
    0,
  );
  /** 只有真实自动质量分（软评分 / L2 硬门禁）才算 avgScore；仅 L1 时保持 null。 */
  const avgScore = autoScoredTotal ? weightedScore / autoScoredTotal : null;
  const reviewedCount = reviews.length;
  const reviewAverage = reviewedCount
    ? reviews.reduce((sum, review) => sum + reviewScore(review), 0) / reviewedCount
    : null;
  const totalAttempts =
    benchmark?.observations?.length ?? rows.reduce((sum, row) => sum + row.qualityTotal, 0);
  const qualityPending = reviewedCount === 0 && avgScore === null;
  const durationEntries = rows.filter((row) => row.avgDuration !== null);
  const avgDuration = durationEntries.length
    ? durationEntries.reduce((sum, row) => sum + (row.avgDuration ?? 0), 0) /
      durationEntries.length
    : null;
  const costEntries = rows.filter((row) => row.avgCost !== null);
  const avgCost = costEntries.length
    ? costEntries.reduce((sum, row) => sum + (row.avgCost ?? 0), 0) / costEntries.length
    : null;
  const settling = rows.some((row) => row.costStatus === "settling");
  const stableCount = rows.filter((row) => row.passRate !== null && row.passRate >= 1).length;
  const flakyCount = rows.filter(
    (row) => row.passRate !== null && row.passRate > 0 && row.passRate < 1,
  ).length;
  const unusableCount = rows.filter((row) => row.passRate !== null && row.passRate <= 0).length;
  const regression = rows.some(
    (row) => row.prevPassed !== null && row.passed < row.prevPassed,
  );
  const hasPrevious = rows.some((row) => row.prevPassed !== null);

  const previousRate = previous?.pass_rate ?? null;
  const currentRate = capabilityTotal ? passedTotal / capabilityTotal : null;
  const overallDelta =
    currentRate !== null && previousRate !== null ? currentRate - previousRate : null;

  const assetId = benchmark?.asset?.studio_asset_id ?? benchmark?.studio_asset_id ?? "";
  const assetName = benchmark?.asset?.name ?? "Skill";
  const progress = benchmark?.progress;
  const envName = benchmark?.env_ref?.name ?? benchmark?.request?.env_ref?.name ?? "—";
  // Prompt-First：``__adhoc__`` 不是真实场景，展示写进 metadata 的 Prompt 摘要。
  const envScenario = scenarioDisplay(
    benchmark?.env_ref ?? benchmark?.request?.env_ref,
    benchmark?.metadata ?? benchmark?.request?.metadata,
    72,
  );
  const repeatCount =
    benchmark?.budget?.repeats ?? benchmark?.request?.budget?.repeats ?? progress?.repeats ?? 1;
  const agentNames = [
    ...new Set(
      (benchmark?.targets ?? benchmark?.request?.targets ?? []).map(
        (target) => target.agent,
      ),
    ),
  ];
  const targetCount = progress?.total_targets ?? benchmark?.targets?.length ?? 0;
  const finishedTargets = (progress?.completed_targets ?? 0) + (progress?.failed_targets ?? 0);
  const progressPercent = targetCount
    ? Math.round((finishedTargets / targetCount) * 100)
    : 0;

  async function handlePassport() {
    if (!benchmark) return;
    setPassportBusy(true);
    try {
      const created = await api.createPassport(benchmark.benchmark_id);
      setPassport(created);
      setPassportOpen(false);
      toast.show(`已签发 SkillPassport ${created.passport_id}`);
    } catch (cause) {
      toast.show(readableError(cause), "error");
    } finally {
      setPassportBusy(false);
    }
  }

  async function handleCopyPassport() {
    if (!passport) return;
    const json = JSON.stringify(passport, null, 2);
    try {
      await navigator.clipboard.writeText(json);
      toast.show("已复制 SkillPassport JSON 到剪贴板");
    } catch {
      toast.show("复制失败，请手动选择 JSON 内容", "error");
    }
  }

  function handleReviewSaved(review: ReviewItem) {
    setReviews((current) => {
      const next = current.filter((item) => item.attempt_id !== review.attempt_id);
      next.push(review);
      return next;
    });
    toast.show(`已保存 ${review.model} 的人工评定（${REVIEW_LABELS[review.rating] ?? review.rating}）`);
  }

  function openEditor(request: ArtifactEditRequest) {
    setProblemContext(request);
    setSplitMode(true);
  }

  function toggleSplit() {
    setSplitMode((value) => !value);
  }

  if (loading) {
    return <LoadingState label="正在读取稳定性矩阵…" />;
  }

  if (error && !benchmark) {
    return (
      <ErrorState
        message={error}
        onRetry={() => {
          setLoading(true);
          void fetchBenchmark();
        }}
      />
    );
  }

  if (!benchmark) {
    return <ErrorState message="未找到该评测记录" />;
  }

  return (
    <div>
      <div className="hero">
        <div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              flexWrap: "wrap",
              marginBottom: 4,
            }}
          >
            <h1>{benchmark.benchmark_id} · 多模型稳定性矩阵与诊断</h1>
            {benchmark.status === "completed" ? (
              <Badge tone={passTone(currentRate)}>
                {passedTotal}/{capabilityTotal} 通过 · {percent(currentRate)}
              </Badge>
            ) : benchmark.status === "failed" ? (
              <Badge tone="red">评测失败</Badge>
            ) : (
              <Badge tone="amber">运行中 · 每 2 秒自动刷新</Badge>
            )}
            <Badge tone="muted" className="mono">
              {assetName} @ {shortHash(benchmark.snapshot_hash)}
            </Badge>
          </div>
          <p>
            场景：
            {envScenario.adhoc ? (
              <span
                data-testid="adhoc-prompt"
                title={envScenario.prompt ?? undefined}
                style={{ marginLeft: 4 }}
              >
                <Badge tone="green">自定义 Prompt</Badge>{" "}
                <strong>“{envScenario.label}”</strong>
              </span>
            ) : (
              <span className="mono">{envName}</span>
            )}{" "}
            · Agent：
            <span className="mono">
              {agentNames.join("、") || "—"}
            </span>
            {benchmark.parent_benchmark_id &&
            benchmark.parent_benchmark_id !== previous?.benchmark_id ? (
              <>
                {" "}· 复测自 <span className="mono">{benchmark.parent_benchmark_id}</span>
              </>
            ) : null}
            {overallDelta !== null && previous ? (
              <>
                {" "}· 对比上一版 <span className="mono">{previous.benchmark_id}</span>：整体稳定性{" "}
                <strong>
                  {percent(previousRate)} → {percent(currentRate)}
                </strong>
                （{overallDelta >= 0 ? "提升" : "下降"} {Math.abs(overallDelta * 100).toFixed(1)}%）
              </>
            ) : null}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {benchmark.status === "completed" ? (
            <button
              className={`btn btn-sm${splitMode ? "" : " btn-primary"}`}
              type="button"
              onClick={toggleSplit}
              aria-pressed={splitMode}
            >
              {splitMode ? "退出对照编辑" : "对照问题编辑 Skill"}
            </button>
          ) : null}
          {assetId ? (
            <Link
              className="btn btn-sm"
              to={`/assets/${assetId}/edit?fromBenchmark=${benchmark.benchmark_id}`}
            >
              编辑 SKILL.md 并复测
            </Link>
          ) : null}
          <Link className="btn btn-sm" to="/">
            返回工作台
          </Link>
        </div>
      </div>

      {benchmark.status === "failed" ? (
        <div className="card" role="alert">
          <div className="card-title" style={{ color: "var(--red)" }}>
            评测执行失败
          </div>
          <p className="card-sub" style={{ marginTop: 6 }}>
            {benchmark.error?.message ?? "内核返回失败状态，请查看 Kernel 轨迹后重试。"}
          </p>
        </div>
      ) : null}

      {benchmark.status === "running" ? (
        <div className="card" style={{ marginBottom: 18 }}>
          <div className="card-header">
            <div>
              <div className="card-title">评测进行中 · 逐目标实时进度</div>
              <div className="card-sub">
                已提交 {targetCount} 个模型目标，每个目标按 repeats=
                {repeatCount} 次独立会话执行；圆点出现后即可点击跳转 Kernel。
              </div>
            </div>
            <Badge tone="blue">
              {finishedTargets}/{targetCount} 目标完成
            </Badge>
          </div>

          <div className="progress-track" style={{ marginBottom: 16 }}>
            <div className="progress-bar" style={{ width: `${progressPercent}%` }} />
          </div>

          <div style={{ overflowX: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>模型</th>
                  <th>Agent</th>
                  <th>状态</th>
                  <th>逐次执行结果</th>
                  <th>Kernel 轨迹</th>
                </tr>
              </thead>
              <tbody>
                {(progress?.targets ?? []).map((target) => (
                  <tr key={`${target.index}-${target.model}`}>
                    <td>
                      <strong>{target.model}</strong>
                    </td>
                    <td className="mono">{target.agent}</td>
                    <td>
                      <Badge
                        tone={
                          target.status === "completed"
                            ? "green"
                            : target.status === "failed"
                              ? "red"
                              : target.status === "running"
                                ? "blue"
                                : "muted"
                        }
                      >
                        {TARGET_STATUS_LABELS[target.status] ?? target.status}
                      </Badge>
                      {target.error?.message ? (
                        <div style={{ color: "var(--red)", fontSize: 11.5, marginTop: 4 }}>
                          {target.error.message}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      {target.runs && target.runs.length ? (
                        <div className="run-dots">
                          {target.runs.map((run) => {
                            const decision = (run.decision as VerdictDecision | null) ?? null;
                            if (!decision) {
                              return (
                                <span
                                  key={`${target.index}-${run.repeat}`}
                                  className="run-dot dot-pending"
                                  title={`第 ${run.repeat + 1} 次：执行中`}
                                >
                                  {run.repeat + 1}
                                </span>
                              );
                            }
                            return (
                              <RunDot
                                key={`${target.index}-${run.repeat}`}
                                index={run.repeat}
                                decision={decision}
                                runId={run.run_id ?? null}
                                kernelBase={kernelBase}
                              />
                            );
                          })}
                        </div>
                      ) : (
                        <span style={{ color: "var(--text-dim)", fontSize: 12 }}>
                          等待首次 attempt 返回
                        </span>
                      )}
                    </td>
                    <td>
                      {target.run_id ? (
                        <a
                          className="btn btn-sm"
                          href={kernelRunUrl(kernelBase, target.run_id)}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Kernel 轨迹 ↗
                        </a>
                      ) : (
                        <span style={{ color: "var(--text-dim)", fontSize: 12 }}>
                          尚未创建 Run
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}

      {benchmark.status === "completed" ? (
        <>
          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">总体执行稳定性（通过 / 总次）</div>
              <div className="kpi-val" style={{ color: "var(--green)" }}>
                {passedTotal} / {capabilityTotal}{" "}
                <span style={{ fontSize: 15, fontWeight: 600 }}>
                  ({percent(currentRate)})
                </span>
              </div>
              <div
                className="kpi-sub"
                style={{
                  color:
                    overallDelta === null
                      ? "var(--text-muted)"
                      : overallDelta >= 0
                        ? "var(--green)"
                        : "var(--red)",
                }}
              >
                {overallDelta === null
                  ? "暂无上一版对比基线"
                  : `${overallDelta >= 0 ? "▲" : "▼"} 较上一版 ${
                      overallDelta >= 0 ? "提升" : "下降"
                    } ${Math.abs(overallDelta * 100).toFixed(1)}%（${previous?.passed_runs ?? 0}/${
                      previous?.capability_runs ?? 0
                    } → ${passedTotal}/${capabilityTotal}）`}
              </div>
            </div>

            <div className="kpi">
              <div className="kpi-label">模型兼容分级</div>
              <div className="kpi-val">
                {stableCount} 稳 · {flakyCount} 偶发
              </div>
              <div className="kpi-sub" style={{ color: "var(--text-muted)" }}>
                {[
                  ...rows
                    .filter((row) => row.passRate !== null && row.passRate >= 1)
                    .map((row) => `${row.model} 稳跑`),
                  ...rows
                    .filter(
                      (row) =>
                        row.passRate !== null && row.passRate > 0 && row.passRate < 1,
                    )
                    .map((row) => `${row.model} 偶发`),
                  ...rows
                    .filter((row) => row.passRate !== null && row.passRate <= 0)
                    .map((row) => `${row.model} 不可用`),
                ].join(" · ") || "暂无有效能力观测"}
                {unusableCount ? `（${unusableCount} 个模型完全不可用）` : ""}
              </div>
            </div>

            <div className="kpi" data-testid="quality-kpi">
              <div className="kpi-label">产物质量评定</div>
              {qualityPending ? (
                <>
                  <div className="kpi-val quality-pending-label">待评定</div>
                  <div className="kpi-sub" style={{ color: "var(--amber)" }}>
                    仅完成 L1 执行门禁校验；请在下方对照产物抽检评定
                  </div>
                </>
              ) : reviewAverage !== null ? (
                <>
                  <div className="kpi-val">
                    {score100(reviewAverage)}{" "}
                    <span style={{ fontSize: 14, color: "var(--text-muted)" }}>/ 100</span>
                  </div>
                  <div className="kpi-sub" style={{ color: "var(--text-muted)" }}>
                    人工抽检 · 已评 {reviewedCount}/{totalAttempts}
                  </div>
                </>
              ) : (
                <>
                  <div className="kpi-val">
                    {score100(avgScore)}{" "}
                    <span style={{ fontSize: 14, color: "var(--text-muted)" }}>/ 100</span>
                  </div>
                  <div className="kpi-sub" style={{ color: "var(--text-muted)" }}>
                    真实自动质量分（软评分 / L2 硬门禁）· {autoScoredTotal}/
                    {totalAttempts} 次有自动分
                  </div>
                </>
              )}
            </div>

            <div className="kpi">
              <div className="kpi-label">单次平均耗时 / 成本</div>
              <div className="kpi-val">
                {formatSeconds(avgDuration)}{" "}
                <span style={{ fontSize: 14, color: "var(--text-muted)" }}>
                  · {settling ? "结算中" : formatUsd(avgCost)}
                </span>
              </div>
              <div className="kpi-sub" style={{ color: "var(--text-muted)" }}>
                {infraTotal} 次 infra_error 已剔除，不污染能力统计
              </div>
            </div>
          </div>

          <div className="card" style={{ marginBottom: 18 }}>
            <div className="card-header">
              <div>
                <div className="card-title">
                  多模型稳定性矩阵（点击每个圆点直达 Kernel 查看该次轨迹与产物）
                </div>
                <div className="card-sub">
                  每行对应一个模型；{previous ? `自动对比上一版 ${previous.benchmark_id}` : "暂无上一版基线可对比"}，
                  圆点颜色：绿色通过 / 黄色告警 / 红色失败 / 灰色基建异常
                </div>
              </div>
              {hasPrevious ? (
                <Badge tone={regression ? "red" : "green"}>
                  {regression ? "检测到强模型回归" : "强模型零回归"}
                </Badge>
              ) : (
                <Badge tone="muted">首版基线</Badge>
              )}
            </div>

            {rows.length === 0 ? (
              <div className="notice">本次评测没有任何观测记录，请检查内核执行状态。</div>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>模型（层级）</th>
                      <th>兼容状态</th>
                      <th>逐次执行结果（点击跳 Kernel ↗）</th>
                      <th>质量评定</th>
                      <th>较上一版变化</th>
                      <th>主要失败点 / 风险</th>
                      <th>平均耗时 · 成本</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => {
                      const compatibility = compatibilityBadge(row);
                      return (
                        <tr
                          key={`${row.agent}-${row.model}`}
                          style={
                            row.passRate !== null && row.passRate < 1
                              ? { background: "var(--amber-soft)" }
                              : undefined
                          }
                        >
                          <td>
                            <strong>{row.model}</strong>
                            <div style={{ fontSize: 11, color: "var(--text-dim)" }}>
                              {row.agent}
                              {row.passRate !== null && row.passRate < 1
                                ? " · 重点调优对象"
                                : ""}
                            </div>
                          </td>
                          <td>
                            <Badge tone={compatibility.tone}>{compatibility.text}</Badge>
                          </td>
                          <td>
                            <div className="run-dots">
                              {row.decisions.map((entry, index) => (
                                <RunDot
                                  key={`${row.model}-run-${index}`}
                                  index={index}
                                  decision={entry.decision}
                                  runId={entry.runId}
                                  kernelBase={kernelBase}
                                />
                              ))}
                            </div>
                          </td>
                          <td>
                            <QualityCell
                              row={row}
                              review={latestReviewFor(row.attemptIds, reviewMap)}
                            />
                          </td>
                          <td>
                            <DeltaBadge row={row} />
                          </td>
                          <td>
                            {row.failedGates.length ? (
                              <span
                                className="mono"
                                style={{ color: "var(--red)", overflowWrap: "anywhere" }}
                              >
                                {row.failedGates.join("、")}
                              </span>
                            ) : (
                              <span style={{ color: "var(--text-dim)", fontSize: 12 }}>
                                无失败，全部硬门禁通过
                              </span>
                            )}
                          </td>
                          <td className="mono">
                            {formatSeconds(row.avgDuration)} ·{" "}
                            {row.costStatus === "settling" ? "结算中" : formatUsd(row.avgCost)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {splitMode ? (
            <div className="matrix-split" data-testid="matrix-split">
              <div className="matrix-split-left">
                <ArtifactCompareSection
                  benchmarkId={benchmark.benchmark_id}
                  kernelBase={kernelBase}
                  reviews={reviews}
                  onReviewSaved={handleReviewSaved}
                  onEditSkill={openEditor}
                />
                <ProblemList
                  reviews={reviews}
                  attributions={diagnosis?.attributions ?? []}
                  kernelBase={kernelBase}
                  assetId={assetId}
                  benchmarkId={benchmark.benchmark_id}
                  observationByAttempt={observationByAttempt}
                  onEditSkill={openEditor}
                />
              </div>
              <div className="matrix-split-right">
                {assetId ? (
                  <InlineSkillEditorDrawer
                    key={problemContext?.attemptId ?? "blank"}
                    assetId={assetId}
                    benchmarkId={benchmark.benchmark_id}
                    snapshotHash={benchmark.snapshot_hash}
                    problemNote={problemContext?.note ?? ""}
                    problemModel={problemContext?.model ?? ""}
                    onClose={() => setSplitMode(false)}
                  />
                ) : (
                  <div className="notice">缺少资产 ID，无法打开对照编辑器。</div>
                )}
              </div>
            </div>
          ) : (
            <>
              <ArtifactCompareSection
                benchmarkId={benchmark.benchmark_id}
                kernelBase={kernelBase}
                reviews={reviews}
                onReviewSaved={handleReviewSaved}
                onEditSkill={openEditor}
              />

              <div className="two-col">
            <div className="card">
              <div className="card-header">
                <div>
                  <div className="card-title">L1 归因与优化建议</div>
                  <div className="card-sub">
                    零模型成本，从失败 Attempt 的 Verdict、硬门禁与执行轨迹自动聚合
                  </div>
                </div>
                <Badge
                  tone={
                    (diagnosis?.attributions.length ?? 0) + reviews.length ? "amber" : "green"
                  }
                >
                  {(diagnosis?.attributions.length ?? 0) + reviews.length
                    ? `${(diagnosis?.attributions.length ?? 0) + reviews.length} 条建议与问题`
                    : "未检测到能力性失败"}
                </Badge>
              </div>

              {reviews.length ? (
                <div className="problem-group" data-testid="review-notes">
                  <div className="problem-group-title">人工抽检问题备注</div>
                  {reviews.map((review) => (
                    <div className="suggestion" key={`inline-review-${review.attempt_id}`}>
                      <div className="suggestion-head">
                        <strong>
                          <span className="mono">{review.model}</span>
                          <span style={{ marginLeft: 8 }}>
                            <Badge tone={REVIEW_TONE[review.rating] ?? "muted"}>
                              {REVIEW_LABELS[review.rating] ?? review.rating}
                            </Badge>
                          </span>
                        </strong>
                        <Badge tone="muted">{score100(reviewScore(review))} 分</Badge>
                      </div>
                      <p>{review.note.trim() || "未填写具体问题备注。"}</p>
                      <div className="suggestion-actions">
                        <button
                          className="btn btn-sm btn-primary"
                          type="button"
                          onClick={() =>
                            openEditor({
                              attemptId: review.attempt_id,
                              model: review.model,
                              agent: review.agent,
                              repeat:
                                observationByAttempt.get(review.attempt_id)?.repeat ?? 0,
                              note: review.note,
                            })
                          }
                        >
                          针对此问题改 Skill →
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              ) : null}

              {!diagnosis ? (
                <div className="notice">正在生成确定性归因…</div>
              ) : diagnosis.attributions.length === 0 ? (
                <div className="notice">
                  {reviews.length
                    ? "L1 未检测到能力性失败，但人工抽检已记录问题备注，请对照上方问题清单改写。"
                    : "全部能力观测均通过硬门禁，暂无可执行改写建议。建议保持快照不变并签发证书。"}
                </div>
              ) : (
                diagnosis.attributions.map((attribution) => (
                  <AttributionCard
                    key={attribution.id}
                    attribution={attribution}
                    kernelBase={kernelBase}
                    assetId={assetId}
                    benchmarkId={benchmark.benchmark_id}
                  />
                ))
              )}
            </div>

            <div className="passport-box">
              <div className="card-header" style={{ marginBottom: 8 }}>
                <div>
                  <div className="card-title">
                    Skill 兼容性与稳定性证书
                    {passport ? (
                      <Badge tone={decisionTone(passport.summary.overall_decision)}>
                        {OVERALL_LABELS[passport.summary.overall_decision] ??
                          passport.summary.overall_decision}
                      </Badge>
                    ) : (
                      <Badge tone="muted">尚未签发</Badge>
                    )}
                  </div>
                  <div className="card-sub" style={{ marginTop: 3 }}>
                    清晰告诉使用者：当前版本最低用什么模型能稳跑
                  </div>
                </div>
                {passport ? (
                  <button className="btn btn-sm btn-green" type="button" onClick={() => void handleCopyPassport()}>
                    复制 JSON
                  </button>
                ) : (
                  <button
                    className="btn btn-sm btn-green"
                    type="button"
                    onClick={() => void handlePassport()}
                    disabled={passportBusy}
                  >
                    {passportBusy ? "正在签发…" : "生成 SkillPassport"}
                  </button>
                )}
              </div>

              {passport ? (
                <>
                  <div className="passport-grid">
                    <div className="passport-kv">
                      <span>当前最低稳定模型</span>
                      <strong style={{ color: "var(--green)" }}>
                        {passport.summary.minimum_stable_model ?? "暂无（无 full 兼容模型）"}
                      </strong>
                    </div>
                    <div className="passport-kv">
                      <span>总体裁决</span>
                      <strong>
                        {OVERALL_LABELS[passport.summary.overall_decision] ??
                          passport.summary.overall_decision}
                      </strong>
                    </div>
                    <div className="passport-kv">
                      <span>绑定不可变快照</span>
                      <strong style={{ fontSize: 11 }}>
                        {passport.asset.snapshot_hash}
                      </strong>
                    </div>
                    <div className="passport-kv">
                      <span>有效期至</span>
                      <strong>{formatDateTime(passport.expires_at)}</strong>
                    </div>
                  </div>
                  <div
                    style={{
                      display: "flex",
                      gap: 8,
                      marginTop: 12,
                      flexWrap: "wrap",
                      alignItems: "center",
                    }}
                  >
                    <button
                      className="btn btn-sm"
                      type="button"
                      onClick={() => setPassportOpen((value) => !value)}
                    >
                      {passportOpen ? "收起原始 JSON" : "展开原始 JSON"}
                    </button>
                    <span className="mono" style={{ color: "var(--text-dim)" }}>
                      {passport.passport_id} · {passport.passport_hash.slice(0, 18)}…
                    </span>
                  </div>
                  {passportOpen ? (
                    <pre className="json-view" data-testid="passport-json">
                      {JSON.stringify(passport, null, 2)}
                    </pre>
                  ) : null}
                </>
              ) : (
                <div className="notice" style={{ marginTop: 8 }}>
                  本快照已有多模型稳定性结果。签发后证书将绑定不可变快照
                  {" "}
                  <span className="mono">{shortHash(benchmark.snapshot_hash)}</span>
                  {" "}并标注最低稳定可用模型、兼容等级与已知失效边界。
                </div>
              )}
            </div>
          </div>
            </>
          )}
        </>
      ) : null}

      {toast.node}
    </div>
  );
}