import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, readableError } from "../api/client";
import type {
  AuditReport,
  Finding,
  Layer2Config,
  Layer2Job,
  RunnerNode,
  Severity,
  SupportedAgent,
  TestMission,
} from "../api/types";
import { Lightbox, type LightboxImage } from "../components/Lightbox";
import { ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import {
  conclusionTone,
  dimensionLabel,
  effectiveReproSteps,
  GRADE_CONCLUSION,
  probeStatusClass,
  probeStatusSymbol,
  reproStepsText,
  rootCauseLabel,
  screenshotName,
  screenshotUrl,
  severityText,
} from "../lib/audit";
import {
  copyText,
  downloadJson,
  formatDateTime,
  formatDurationMs,
  formatRate,
  formatScore,
  formatTokens,
} from "../lib/format";

type SeverityFilter = "ALL" | Severity;

const ACTIVE_LAYER2_PHASES: Layer2Job["phase"][] = [
  "queued",
  "preflight",
  "planning",
  "executing",
  "reviewing",
];

function isActiveLayer2Phase(phase: Layer2Job["phase"]): boolean {
  return ACTIVE_LAYER2_PHASES.includes(phase);
}

const LAYER2_STAGES = [
  { key: "preflight", label: "连通性预检" },
  { key: "planning", label: "Leader 规划" },
  { key: "executing", label: "视觉 Worker 并发试跑" },
  { key: "reviewing", label: "Leader 终审合并" },
] as const;

const LAYER2_PHASE_INDEX: Record<Layer2Job["phase"], number> = {
  queued: 0,
  preflight: 0,
  planning: 1,
  executing: 2,
  reviewing: 3,
  completed: 4,
  failed: -1,
};

const MISSION_STATUS_LABEL: Record<TestMission["status"], string> = {
  pending: "待执行",
  running: "执行中",
  done: "已完成",
  failed: "失败",
};

const MISSION_STATUS_TONE: Record<TestMission["status"], string> = {
  pending: "",
  running: "cyan",
  done: "green",
  failed: "red",
};

function logTone(level?: string): "info" | "ok" | "warn" | "err" {
  const normalized = (level ?? "").toLowerCase();
  if (normalized === "error" || normalized === "err" || normalized === "fail") return "err";
  if (normalized === "warn" || normalized === "warning") return "warn";
  if (normalized === "ok" || normalized === "success" || normalized === "done") return "ok";
  return "info";
}

function Layer2ProgressCard({ job }: { job: Layer2Job }) {
  const currentIndex = LAYER2_PHASE_INDEX[job.phase];
  const allDone = job.phase === "completed";
  return (
    <section
      className="card layer2-card"
      aria-label="Layer 2 深度试跑进度"
      data-testid="layer2-job-card"
    >
      <div className="card-title">
        <span>Layer 2 深度试跑进度</span>
        <span className="card-sub">
          {job.job_id ? `任务 ${job.job_id}` : "Layer 2 任务"}
          {job.assigned_runner_id ? ` · 节点 ${job.assigned_runner_id}` : ""}
          {` · 状态 ${job.phase}`}
        </span>
      </div>

      {job.phase === "failed" ? (
        <div className="notice error" role="alert" style={{ marginBottom: 12 }}>
          Layer 2 执行失败：{job.error || "执行节点返回未知错误，请检查制品连通性或更换节点后重试。"}
        </div>
      ) : null}

      <div className="l2-stages" role="list" aria-label="Layer 2 执行阶段">
        {LAYER2_STAGES.map((stage, index) => {
          const state = allDone
            ? "done"
            : currentIndex > index
              ? "done"
              : currentIndex === index
                ? "active"
                : "pending";
          return (
            <div
              key={stage.key}
              role="listitem"
              className={`l2-stage ${state}`}
              data-stage={stage.key}
              data-state={state}
            >
              <span className="l2-stage-index">
                {state === "done" ? "✓" : index + 1}
              </span>
              <span className="l2-stage-label">{stage.label}</span>
            </div>
          );
        })}
      </div>

      {job.findings_added > 0 ? (
        <div className="card-sub" style={{ marginBottom: 10 }}>
          本次 Layer 2 新增 <b>{job.findings_added}</b> 条缺陷证据，已合并入体检报告。
        </div>
      ) : null}

      <div className="layer2-missions-head">
        <span>TestMission 任务卡（{job.missions.length}）</span>
      </div>
      {job.missions.length === 0 ? (
        <p className="card-sub">
          {isActiveLayer2Phase(job.phase)
            ? "Leader 正在规划业务边界测试任务…"
            : "本次任务未产出 TestMission 任务卡。"}
        </p>
      ) : (
        <div className="mission-grid">
          {job.missions.map((mission) => (
            <article
              className="mission-card"
              key={mission.mission_id}
              data-testid={`mission-${mission.mission_id}`}
            >
              <div className="mission-head">
                <span className="mission-title">{mission.title}</span>
                <span className={`tag ${MISSION_STATUS_TONE[mission.status]}`.trim()}>
                  {MISSION_STATUS_LABEL[mission.status]}
                </span>
              </div>
              <div className="mission-role">
                角色：<code className="ic">{mission.role || "—"}</code>
              </div>
              {mission.goal ? <div className="mission-goal">{mission.goal}</div> : null}
              {mission.boundary_checks.length > 0 ? (
                <ul className="mission-checks">
                  {mission.boundary_checks.map((check, index) => (
                    <li key={index}>{check}</li>
                  ))}
                </ul>
              ) : null}
              {mission.expected ? (
                <div className="mission-expected">预期：{mission.expected}</div>
              ) : null}
              {mission.error ? <div className="mission-error">错误：{mission.error}</div> : null}
              <div className="mission-meta">
                <span>步骤 {mission.steps_taken}</span>
                <span>发现 {mission.findings_count}</span>
              </div>
            </article>
          ))}
        </div>
      )}

      <details
        className="adv-details layer2-logs"
        open={isActiveLayer2Phase(job.phase) || undefined}
      >
        <summary>
          <span className="adv-arrow" aria-hidden="true">
            ▸
          </span>
          执行日志（{job.logs.length}）
        </summary>
        {job.logs.length === 0 ? (
          <p className="card-sub">暂无执行日志。</p>
        ) : (
          <div className="run-log" role="log" aria-label="Layer 2 执行日志">
            {job.logs.map((log, index) => (
              <div key={index} className={`run-line ${logTone(log.level)}`}>
                {log.ts ? <span className="log-ts">{log.ts}</span> : null}
                <span>{log.text}</span>
              </div>
            ))}
          </div>
        )}
      </details>
    </section>
  );
}

const SEVERITY_CHIPS: { value: SeverityFilter; label: string }[] = [
  { value: "ALL", label: "全部" },
  { value: "P0", label: "P0 恶性" },
  { value: "P1", label: "P1 严重" },
  { value: "P2", label: "P2 轻微" },
];

interface BugDetailPanelProps {
  bug: Finding;
  auditId: string;
  dimensionText: string;
  onCopy: (bug: Finding) => void;
  onZoom: (image: LightboxImage) => void;
}

function BugDetailPanel({ bug, auditId, dimensionText, onCopy, onZoom }: BugDetailPanelProps) {
  const steps = effectiveReproSteps(bug);

  return (
    <div className="card bug-detail" aria-label={`缺陷详情 ${bug.id}`}>
      <div className="bug-detail-head">
        <div>
          <div className="bug-meta-row">
            <span className={`sev ${bug.severity}`}>
              {bug.severity} · {severityText(bug.severity)}
            </span>
            <code className="ic">{bug.id}</code>
            <span className="tag">
              {dimensionText}（-{bug.deduction}）
            </span>
            <span className="tag purple">{rootCauseLabel(bug.root_cause)}</span>
          </div>
          <h2 className="bug-title">{bug.title}</h2>
        </div>
        <button type="button" className="btn btn-sm" onClick={() => onCopy(bug)}>
          复制复现步骤
        </button>
      </div>

      <p className="bug-detail-text">{bug.detail || "无补充描述"}</p>

      <div className="evidence-box">
        <b>原始证据：</b>
        {bug.evidence || "无"}
      </div>

      <div className="steps-title">可复现步骤与现场截图（共 {steps.length} 步）</div>

      {steps.map((step, index) => {
        const shot = screenshotUrl(auditId, step.screenshot);
        const alt = `${bug.id} 步骤 ${step.step} 现场截图`;
        return (
          <div className="step-card" key={`${bug.id}-${step.step}-${index}`}>
            <div className="step-head">
              <span className="step-num">步骤 {step.step}</span>
              <span className="step-action">{step.action}</span>
            </div>
            <div className="step-kv">
              <span className="k">预期</span>
              <span>{step.expected || "—"}</span>
            </div>
            <div className="step-kv">
              <span className="k">实际</span>
              <span className="actual">{step.actual || "—"}</span>
            </div>
            {shot ? (
              <button
                type="button"
                className="shot-frame"
                aria-label={`放大查看截图：${alt}`}
                onClick={() =>
                  onZoom({
                    src: shot,
                    alt,
                    caption: `${bug.id} · 步骤 ${step.step} 现场截图`,
                  })
                }
              >
                <span className="shot-chrome">
                  <span className="dot dot-red" />
                  <span className="dot dot-amber" />
                  <span className="dot dot-green" />
                  <span className="shot-name">{screenshotName(step.screenshot) || alt}</span>
                  <span className="shot-zoom-hint">点击放大 ↗</span>
                </span>
                <img className="shot-img" src={shot} alt={alt} loading="lazy" />
              </button>
            ) : (
              <div className="shot-empty">该步骤未附现场截图</div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export default function AuditDetailPage() {
  const { auditId = "" } = useParams<{ auditId: string }>();
  const [report, setReport] = useState<AuditReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>("ALL");
  const [selectedBugId, setSelectedBugId] = useState<string | null>(null);
  const [lightbox, setLightbox] = useState<LightboxImage | null>(null);
  const [copyingMarkdown, setCopyingMarkdown] = useState(false);
  const toast = useToast();

  const [layer2Job, setLayer2Job] = useState<Layer2Job | null>(null);
  const [layer2PollToken, setLayer2PollToken] = useState(0);
  const reloadedLayer2JobRef = useRef<string | null>(null);

  const [launchOpen, setLaunchOpen] = useState(false);
  const [launchRunners, setLaunchRunners] = useState<RunnerNode[]>([]);
  const [launchRunnersLoaded, setLaunchRunnersLoaded] = useState(false);
  const [launchRunnerId, setLaunchRunnerId] = useState("");
  const [launchLeaderAgent, setLaunchLeaderAgent] = useState<SupportedAgent>("claude");
  const [launchWorkerAgent, setLaunchWorkerAgent] = useState<SupportedAgent>("agy");
  const [launchMaxSteps, setLaunchMaxSteps] = useState(25);
  const [launching, setLaunching] = useState(false);

  /* ---------- Layer 2 任务状态：首次查询 + 活跃阶段每 2.5s 轮询 ---------- */
  useEffect(() => {
    let active = true;
    let timer: number | null = null;

    const poll = async () => {
      try {
        const job = await api.getAuditLayer2(auditId);
        if (!active) return;
        setLayer2Job((previous) => {
          // 刚触发完而轮询恰好遇到后端尚未落库的 404 时，保留已提交的本地任务。
          if (job === null && previous && isActiveLayer2Phase(previous.phase)) return previous;
          return job ?? previous;
        });
        if (job && job.phase === "completed" && reloadedLayer2JobRef.current !== job.job_id) {
          reloadedLayer2JobRef.current = job.job_id;
          setReloadToken((value) => value + 1);
        }
        if (job && isActiveLayer2Phase(job.phase)) {
          timer = window.setTimeout(() => {
            void poll();
          }, 2500);
        }
      } catch {
        // 查询失败不影响体检报告展示；活跃任务交由下一轮轮询重试。
      }
    };

    void poll();
    return () => {
      active = false;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [auditId, layer2PollToken]);

  /* ---------- 快速发起面板：按需加载在线节点 ---------- */
  useEffect(() => {
    if (!launchOpen) return;
    let active = true;
    setLaunchRunnersLoaded(false);
    api
      .listRunners()
      .then((items) => {
        if (!active) return;
        setLaunchRunners(items);
        const firstOnline = items.find((item) => item.status === "online" && !item.paused);
        if (firstOnline) setLaunchRunnerId(firstOnline.runner_id);
      })
      .catch(() => {
        if (active) setLaunchRunners([]);
      })
      .finally(() => {
        if (active) setLaunchRunnersLoaded(true);
      });
    return () => {
      active = false;
    };
  }, [launchOpen]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    setSeverityFilter("ALL");
    setSelectedBugId(null);
    api
      .getAudit(auditId)
      .then((result) => {
        if (!active) return;
        setReport(result);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setReport(null);
        setError(readableError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [auditId, reloadToken]);

  const findings = useMemo(() => report?.findings ?? [], [report]);
  const filteredBugs = useMemo(
    () => findings.filter((bug) => severityFilter === "ALL" || bug.severity === severityFilter),
    [findings, severityFilter],
  );
  const selectedBug = useMemo(
    () => filteredBugs.find((bug) => bug.id === selectedBugId) ?? filteredBugs[0] ?? null,
    [filteredBugs, selectedBugId],
  );

  const closeLightbox = useCallback(() => setLightbox(null), []);

  if (loading && !report) {
    return (
      <div className="view-enter">
        <LoadingState label="正在读取体检详情、探针回执与 Bug 清单…" />
      </div>
    );
  }

  if (error && !report) {
    return (
      <div className="view-enter">
        <ErrorState message={error} onRetry={() => setReloadToken((value) => value + 1)} />
        <div style={{ marginTop: 12 }}>
          <Link className="btn btn-sm" to="/">
            ← 返回总览看板
          </Link>
        </div>
      </div>
    );
  }

  if (!report) return null;

  const id = report.audit_id || auditId;
  const encodedId = encodeURIComponent(id);
  const timeLabel = formatDateTime(report.created_at);
  const grade = report.grade;
  const conclusion = GRADE_CONCLUSION[grade] ?? GRADE_CONCLUSION.ERR;
  const totalFindings = findings.length;
  const dimText = (key: string) => dimensionLabel(key, report.dimensions);
  const tokenUsage = report.token_usage ?? null;
  const cacheHitPercent =
    tokenUsage?.cache_hit_ratio == null
      ? null
      : tokenUsage.cache_hit_ratio <= 1
        ? tokenUsage.cache_hit_ratio * 100
        : tokenUsage.cache_hit_ratio;

  const hasActiveLayer2 = Boolean(layer2Job && isActiveLayer2Phase(layer2Job.phase));
  const hasIncompleteCoverage = report.dimensions.some((dim) => dim.coverage !== "full");
  const canTriggerLayer2 = !hasActiveLayer2 && hasIncompleteCoverage;
  const onlineLaunchRunners = launchRunners.filter(
    (runner) => runner.status === "online" && !runner.paused,
  );
  const launchRunnerValue = onlineLaunchRunners.some(
    (runner) => runner.runner_id === launchRunnerId,
  )
    ? launchRunnerId
    : "";

  async function handleTriggerLayer2() {
    if (launching) return;
    setLaunching(true);
    const config: Layer2Config = {
      enabled: true,
      runner_id: launchRunnerValue,
      leader_agent: launchLeaderAgent,
      leader_model: "",
      worker_agent: launchWorkerAgent,
      worker_model: "",
      worker_concurrency: 2,
      max_steps_per_mission: Math.max(1, Math.min(100, Math.round(launchMaxSteps) || 25)),
    };
    try {
      const job = await api.triggerAuditLayer2(id, config);
      reloadedLayer2JobRef.current = null;
      setLayer2Job(job);
      setLaunchOpen(false);
      setLayer2PollToken((value) => value + 1);
      toast.show("已提交 Layer 2 深度试跑任务，正在等待执行节点认领");
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setLaunching(false);
    }
  }

  async function handleCopyMarkdown() {
    if (copyingMarkdown) return;
    setCopyingMarkdown(true);
    try {
      const markdown = await api.getReportMarkdown(id);
      const ok = await copyText(markdown);
      if (ok) {
        toast.show("已复制 Markdown 成绩单（可直贴飞书 / PR）");
      } else {
        toast.show("复制失败，请检查浏览器剪贴板权限", "error");
      }
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setCopyingMarkdown(false);
    }
  }

  async function handleCopyBug(bug: Finding) {
    const ok = await copyText(reproStepsText(id, bug));
    if (ok) {
      toast.show(`已复制 ${bug.id} 复现步骤，可直接贴给研发或 Agent 修复`);
    } else {
      toast.show("复制失败，请检查浏览器剪贴板权限", "error");
    }
  }

  function handleExportJson() {
    const ok = downloadJson("audit-report.json", report);
    if (ok) {
      toast.show("已导出 audit-report.json（含完整评分与缺陷明细）");
    } else {
      toast.show("导出失败，请检查浏览器下载权限", "error");
    }
  }

  return (
    <div className="view-enter">
      {/* ---------- Breadcrumb + export bar ---------- */}
      <div className="breadcrumb-bar">
        <div className="breadcrumb-left">
          <Link className="btn btn-sm" to="/">
            ← 返回总览看板
          </Link>
          <span className="key-pill" data-testid="detail-unique-key">
            <span>唯一键：</span>
            <b>{report.target_name}</b>
            <span className="key-sep">·</span>
            <code className="ic">{report.model}</code>
            <span className="key-sep">·</span>
            <span className="mono-time">{timeLabel}</span>
          </span>
        </div>
        <div className="breadcrumb-actions">
          {canTriggerLayer2 ? (
            <button
              type="button"
              className="btn btn-sm btn-layer2"
              aria-expanded={launchOpen}
              onClick={() => setLaunchOpen((value) => !value)}
            >
              ⚡ 补充 Layer 2 深度试跑
            </button>
          ) : null}
          <a
            className="btn btn-sm"
            href={`/api/audits/${encodedId}/bug-list.html`}
            target="_blank"
            rel="noreferrer"
          >
            导出 bug-list.html
          </a>
          <a
            className="btn btn-sm"
            href={`/api/audits/${encodedId}/bug-list.md`}
            download="bug-list.md"
          >
            导出 bug-list.md
          </a>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void handleCopyMarkdown()}
            disabled={copyingMarkdown}
          >
            {copyingMarkdown ? "复制中…" : "复制 Markdown"}
          </button>
          <button type="button" className="btn btn-sm" onClick={handleExportJson}>
            导出 JSON 报告
          </button>
        </div>
      </div>

      {launchOpen && canTriggerLayer2 ? (
        <section
          className="card layer2-launch-card"
          aria-label="补充 Layer 2 深度试跑"
          data-testid="layer2-launch-panel"
        >
          <div className="card-title">
            <span>补充 Layer 2 深度试跑</span>
            <span className="card-sub">
              派单前先做 1 秒连通性预检，不通立即终止且不消耗任何模型 Token
            </span>
          </div>
          <div className="l2-launch-grid">
            <div className="field">
              <label htmlFor="detail-layer2-runner">执行节点</label>
              <select
                id="detail-layer2-runner"
                value={launchRunnerValue}
                onChange={(event) => setLaunchRunnerId(event.target.value)}
                disabled={launching}
              >
                <option value="">任意在线节点（自动分配）</option>
                {onlineLaunchRunners.map((runner) => (
                  <option key={runner.runner_id} value={runner.runner_id}>
                    {runner.name}（{runner.hostname || runner.runner_id}）
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="detail-layer2-leader">Leader CLI</label>
              <select
                id="detail-layer2-leader"
                value={launchLeaderAgent}
                onChange={(event) =>
                  setLaunchLeaderAgent(event.target.value as SupportedAgent)
                }
                disabled={launching}
              >
                <option value="claude">claude</option>
                <option value="codex">codex</option>
                <option value="agy">agy</option>
                <option value="opencode">opencode</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="detail-layer2-worker">Worker CLI</label>
              <select
                id="detail-layer2-worker"
                value={launchWorkerAgent}
                onChange={(event) =>
                  setLaunchWorkerAgent(event.target.value as SupportedAgent)
                }
                disabled={launching}
              >
                <option value="agy">agy</option>
                <option value="opencode">opencode</option>
                <option value="claude">claude</option>
                <option value="codex">codex</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="detail-layer2-max-steps">单任务步数上限</label>
              <input
                id="detail-layer2-max-steps"
                type="number"
                min={1}
                max={100}
                step={1}
                value={launchMaxSteps}
                onChange={(event) => setLaunchMaxSteps(Number(event.target.value))}
                disabled={launching}
              />
            </div>
          </div>
          {launchRunnersLoaded && onlineLaunchRunners.length === 0 ? (
            <div className="notice warn" style={{ marginBottom: 10 }}>
              当前没有在线执行节点：请先前往{" "}
              <Link to="/runners" className="l2-inline-link">
                执行节点页
              </Link>{" "}
              接入一台电脑；也可选择「任意在线节点（自动分配）」等待节点上线。
            </div>
          ) : null}
          <div className="probe-actions" style={{ marginTop: 4 }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void handleTriggerLayer2()}
              disabled={launching}
            >
              {launching ? "提交中…" : "开始"}
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => setLaunchOpen(false)}
              disabled={launching}
            >
              取消
            </button>
          </div>
        </section>
      ) : null}

      {/* ---------- Hero card ---------- */}
      <section className="detail-hero" aria-label="体检结论总览">
        <div className="hero-main">
          <div className="hero-title-row">
            <h2>{report.target_name}</h2>
            <span className={`tag ${conclusionTone(grade)}`}>结论：{conclusion}</span>
            <span className="tag">
              {report.agent} / {report.mode}
            </span>
          </div>
          <div className="hero-meta">
            <span>
              URL: <code className="ic">{report.base_url || "—"}</code>
            </span>
            <span className="hero-meta-sep">·</span>
            <span>
              Model: <code className="ic">{report.model}</code>
            </span>
            <span className="hero-meta-sep">·</span>
            <span>
              体检时间: <span className="mono-time">{timeLabel}</span>
            </span>
          </div>
          <div className="hero-reason">
            <b>判定依据：</b>
            {report.grade_reason}
          </div>
        </div>
        <div className={`hero-grade-box ${grade}`}>
          <div className="hero-grade-big">Grade {grade}</div>
          <div className="hero-grade-score">{formatScore(report.total_score)} / 100</div>
          <div className="hero-grade-hint">{conclusion}</div>
        </div>
      </section>

      {/* ---------- Generation token usage strip (BA stats) ---------- */}
      {tokenUsage ? (
        <section
          className="card token-usage-strip"
          data-testid="token-usage-strip"
          aria-label="生成 Token 开销"
        >
          <div className="token-usage-head">
            <span className="token-usage-title">生成 Token 开销（BA 口径）</span>
            {tokenUsage.source ? (
              <span className="card-sub">来源：{tokenUsage.source}</span>
            ) : null}
          </div>
          <div className="token-usage-items">
            <span className="token-usage-item">
              <span className="k">总计</span>
              <b>{formatTokens(tokenUsage.total_tokens)}</b>
              {!tokenUsage.complete ? (
                <span className="tag amber">（部分采样）</span>
              ) : null}
            </span>
            <span className="token-usage-item">
              <span className="k">输入</span>
              <b>{formatTokens(tokenUsage.prompt_tokens)}</b>
            </span>
            <span className="token-usage-item">
              <span className="k">输出</span>
              <b>{formatTokens(tokenUsage.completion_tokens)}</b>
            </span>
            {cacheHitPercent !== null ? (
              <span className="token-usage-item">
                <span className="k">缓存命中率</span>
                <b>{formatRate(cacheHitPercent)}%</b>
              </span>
            ) : null}
            {tokenUsage.subagent_total_tokens !== null ? (
              <span className="token-usage-item">
                <span className="k">主会话 / 子代理</span>
                <b>
                  {formatTokens(tokenUsage.main_total_tokens)} /{" "}
                  {formatTokens(tokenUsage.subagent_total_tokens)}
                </b>
              </span>
            ) : null}
            <span className="token-usage-item">
              <span className="k">模型请求</span>
              <b>{tokenUsage.model_requests}</b> 次
            </span>
            <span className="token-usage-item">
              <span className="k">耗时</span>
              <b>{formatDurationMs(tokenUsage.duration_ms)}</b>
            </span>
          </div>
        </section>
      ) : null}

      {/* ---------- Layer 2 distributed deep-run progress ---------- */}
      {layer2Job ? <Layer2ProgressCard job={layer2Job} /> : null}

      {/* ---------- 2-column middle row: dimensions + probes ---------- */}
      <div className="grid-12 detail-middle">
        <div className="card">
          <div className="card-title">
            <span>五维底线得分（满分 100，犯错扣分）</span>
            <span className="card-sub">每维最低扣至 0 分</span>
          </div>
          {grade === "ERR" ? (
            <div className="notice warn" style={{ marginBottom: 12 }}>
              本次体检未完成（环境异常或探针未取得有效证据），以下五维得分不参与评级与排名。
            </div>
          ) : null}
          {report.dimensions.map((dim) => {
            const pct =
              dim.max_score > 0 ? Math.round((dim.score / dim.max_score) * 100) : 0;
            const color =
              dim.coverage === "not_tested"
                ? "var(--border-strong)"
                : pct >= 80
                  ? "var(--green)"
                  : pct >= 50
                    ? "var(--amber)"
                    : "var(--red)";
            const covBadge =
              dim.coverage === "partial" ? (
                <span className="tag amber" style={{ fontSize: 10.5, padding: "1px 6px", marginLeft: 6 }}>
                  仅只读巡检
                </span>
              ) : dim.coverage === "not_tested" ? (
                <span className="tag" style={{ fontSize: 10.5, padding: "1px 6px", marginLeft: 6 }}>
                  未覆盖
                </span>
              ) : null;
            return (
              <div className="bar-item" key={dim.key}>
                <div className="bar-head">
                  <span>
                    {dim.label}
                    {covBadge}
                  </span>
                  <span>
                    <b>{dim.score}</b> / {dim.max_score}（扣 {dim.deductions}，
                    {dim.finding_count} 项）
                  </span>
                </div>
                <div className="bar-track">
                  <div
                    className="bar-fill"
                    style={{ width: `${Math.max(0, Math.min(100, pct))}%`, background: color }}
                  />
                </div>
                {dim.coverage_note ? (
                  <div className="card-sub" style={{ marginTop: 3, fontSize: 11.5 }}>
                    {dim.coverage_note}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>

        <div className="card">
          <div className="card-title">
            <span>探针执行回执</span>
            <span className="tag purple">Layer 1 全自动黑盒</span>
          </div>
          {report.probes.length === 0 ? (
            <p className="card-sub">本次体检未记录探针执行回执。</p>
          ) : (
            report.probes.map((probe, index) => (
              <div className="probe-row" key={`${probe.name}-${index}`}>
                <div className="probe-main">
                  <div className="probe-head">
                    <code className="probe-name">{probe.name}</code>
                    <span className={`tag ${probeStatusClass(probe.status)}`.trim()}>
                      {probeStatusSymbol(probe.status)} {probe.status}
                    </span>
                  </div>
                  <div className="card-sub probe-detail">{probe.detail || "无补充说明"}</div>
                </div>
                <span className="probe-ms">{probe.duration_ms}ms</span>
              </div>
            ))
          )}
        </div>
      </div>

      {/* ---------- Embedded Bug list (repro steps + screenshots) ---------- */}
      <section className="bug-section" aria-label="Bug 清单">
        <div className="section-head bug-section-head">
          <div>
            <h1 className="bug-section-title">Bug 清单（可复现步骤 + 每步现场截图）</h1>
            <p>
              本次体检共检出 {totalFindings} 条可复现缺陷（当前展示 {filteredBugs.length}{" "}
              条），左侧切换缺陷，右侧直接查看按步复现指令与现场截图证据。
            </p>
          </div>
          <div className="filter-row" role="group" aria-label="按严重度筛选 Bug">
            {SEVERITY_CHIPS.map((chip) => {
              const count =
                chip.value === "ALL"
                  ? totalFindings
                  : findings.filter((bug) => bug.severity === chip.value).length;
              return (
                <button
                  key={chip.value}
                  type="button"
                  className={`chip${severityFilter === chip.value ? " on" : ""}`}
                  aria-pressed={severityFilter === chip.value}
                  onClick={() => {
                    setSeverityFilter(chip.value);
                    setSelectedBugId(null);
                  }}
                >
                  {chip.label} <span className="chip-count">{count}</span>
                </button>
              );
            })}
          </div>
        </div>

        {totalFindings === 0 ? (
          <div className="card bug-empty">
            <p className="bug-empty-title">本次体检未检出可复现缺陷</p>
            <p className="card-sub">所有已启用的探针均未发现违反底线的可复现问题。</p>
          </div>
        ) : (
          <div className="bug-split">
            <div className="bug-list-panel">
              {filteredBugs.length === 0 ? (
                <div className="card bug-empty">
                  <p className="bug-empty-title">当前严重度筛选下无 Bug</p>
                  <p className="card-sub">请切换上方严重度筛选查看全部缺陷。</p>
                </div>
              ) : (
                filteredBugs.map((bug) => {
                  const stepCount = effectiveReproSteps(bug).length;
                  const selected = selectedBug?.id === bug.id;
                  return (
                    <button
                      key={bug.id}
                      type="button"
                      className={`bug-item${selected ? " selected" : ""}`}
                      aria-pressed={selected}
                      onClick={() => setSelectedBugId(bug.id)}
                    >
                      <div className="bug-item-top">
                        <div className="bug-item-id">
                          <span className={`sev ${bug.severity}`}>{bug.severity}</span>{" "}
                          <code>{bug.id}</code>
                        </div>
                        <span className="bug-deduction">-{bug.deduction} 分</span>
                      </div>
                      <div className="bug-item-title">{bug.title}</div>
                      <div className="bug-item-meta">
                        <span>{dimText(bug.dimension)}</span>
                        <span>·</span>
                        <span>{rootCauseLabel(bug.root_cause)}</span>
                        <span>·</span>
                        <span>{stepCount} 步复现</span>
                      </div>
                    </button>
                  );
                })
              )}
            </div>

            {selectedBug ? (
              <BugDetailPanel
                bug={selectedBug}
                auditId={id}
                dimensionText={dimText(selectedBug.dimension)}
                onCopy={(bug) => void handleCopyBug(bug)}
                onZoom={setLightbox}
              />
            ) : (
              <div className="card bug-empty">
                <p className="bug-empty-title">当前筛选条件下没有可展示的缺陷</p>
                <p className="card-sub">请切换上方严重度筛选查看全部缺陷。</p>
              </div>
            )}
          </div>
        )}
      </section>

      <Lightbox image={lightbox} onClose={closeLightbox} />
      {toast.node}
    </div>
  );
}
