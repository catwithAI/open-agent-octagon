import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, readableError } from "../api/client";
import type { AuditReport, Finding, Severity } from "../api/types";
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
