import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, readableError } from "../api/client";
import type { DashboardData, Grade } from "../api/types";
import { EmptyState, ErrorState, LoadingState } from "../components/States";
import { rootCauseColor } from "../api/normalize";
import { isKnownRootCause, ROOT_CAUSE_DISTRIBUTION_LABELS } from "../lib/audit";
import {
  formatPercent,
  formatRate,
  formatScore,
  formatTokens,
  hostOf,
} from "../lib/format";

type GradeFilter = "ALL" | Exclude<Grade, "ERR">;

const GRADE_CHIPS: { value: GradeFilter; label: string }[] = [
  { value: "ALL", label: "全部" },
  { value: "A", label: "Grade A" },
  { value: "B", label: "Grade B" },
  { value: "C", label: "Grade C" },
  { value: "D", label: "Grade D" },
];

const TOP_ISSUE_COLORS = [
  "var(--amber)",
  "var(--red)",
  "var(--amber)",
  "var(--accent)",
  "var(--purple)",
  "var(--cyan)",
];

function topIssueTagTone(tag: string): string {
  if (!tag) return "";
  if (/蓝图/.test(tag)) return "red";
  if (/自测|门禁/.test(tag)) return "purple";
  if (/脚手架|底座|运行/.test(tag)) return "amber";
  if (/前端|客户端/.test(tag)) return "cyan";
  return "";
}

export default function DashboardPage() {
  const navigate = useNavigate();
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const [search, setSearch] = useState("");
  const [scenarioFilter, setScenarioFilter] = useState("");
  const [modelFilter, setModelFilter] = useState("");
  const [gradeFilter, setGradeFilter] = useState<GradeFilter>("ALL");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    api
      .getDashboard()
      .then((result) => {
        if (!active) return;
        setData(result);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(readableError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [reloadToken]);

  const audits = useMemo(() => data?.audits ?? [], [data]);

  // 优先使用后端返回的全局场景 / 模型列表（不受当前记录条数限制影响）。
  const scenarioOptions = useMemo(() => {
    const fromServer = data?.scenarios ?? [];
    if (fromServer.length > 0) return fromServer;
    return Array.from(new Set(audits.map((item) => item.scenario))).filter(Boolean);
  }, [audits, data]);
  const modelOptions = useMemo(() => {
    const fromServer = data?.models ?? [];
    if (fromServer.length > 0) return fromServer;
    return Array.from(new Set(audits.map((item) => item.model))).filter(Boolean);
  }, [audits, data]);

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    return audits.filter((item) => {
      if (gradeFilter !== "ALL" && item.grade !== gradeFilter) return false;
      if (scenarioFilter && item.scenario !== scenarioFilter) return false;
      if (modelFilter && item.model !== modelFilter) return false;
      if (query) {
        const haystack = [
          item.scenario,
          item.baseUrl,
          item.model,
          item.agent,
          item.mode,
          item.summary,
          item.timeLabel,
          item.auditId,
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }, [audits, gradeFilter, scenarioFilter, modelFilter, search]);

  const hasActiveFilter =
    Boolean(search.trim()) || Boolean(scenarioFilter) || Boolean(modelFilter) || gradeFilter !== "ALL";

  function resetFilters() {
    setSearch("");
    setScenarioFilter("");
    setModelFilter("");
    setGradeFilter("ALL");
  }

  function openDetail(auditId: string) {
    navigate(`/audits/${encodeURIComponent(auditId)}`);
  }

  if (loading && !data) {
    return (
      <div className="view-enter">
        <LoadingState label="正在读取体检总览与看板数据…" />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="view-enter">
        <div className="section-head">
          <div>
            <h1>软件工厂制品「生产可用度」总览看板</h1>
            <p>黑盒面向活体 Web 制品本身：只守五条底线，不考大而全合规。</p>
          </div>
        </div>
        <ErrorState message={error} onRetry={() => setReloadToken((value) => value + 1)} />
      </div>
    );
  }

  if (!data) return null;

  const { kpis, topIssues, rootCauses } = data;
  const total = kpis.totalAudits;
  const avgLabel = total > 0 ? formatScore(kpis.avgScore) : "—";
  const deterministicShare = rootCauses
    .filter((item) => ["blueprint_compiler", "scaffold_runtime", "self_test_gap"].includes(item.key))
    .reduce((sum, item) => sum + item.percent, 0);
  const modelShare = rootCauses.find((item) => item.key === "model_impl")?.percent ?? 0;

  return (
    <div className="view-enter">
      <div className="section-head">
        <div>
          <h1>软件工厂制品「生产可用度」总览看板</h1>
          <p>
            黑盒面向活体 Web 制品本身：不考大而全合规，只守「不犯错、不额外建设、不凭空造卡点、主流程跑通、无恶性
            Bug」五条底线。
          </p>
        </div>
        <div className="section-tags">
          <span className="tag">口径：默认 100 分扣分 + P0/P1 熔断</span>
          <span className="tag purple">自动采集可复现步骤与截图</span>
        </div>
      </div>

      {/* ---------- 4 KPI cards ---------- */}
      <div className="grid-4 kpi-grid">
        <div className="card kpi-card">
          <div className="kpi-label">累计体检记录</div>
          <div className="kpi-val">
            <span data-testid="kpi-total-value">{kpis.totalAudits}</span>{" "}
            <span className="kpi-unit">条</span>
          </div>
          <div className="kpi-foot">
            <span className="tag">
              {kpis.scenarioCount} 个场景 · {kpis.modelCount} 个模型
            </span>
          </div>
        </div>

        <div className="card kpi-card">
          <div className="kpi-label">一次生产可用率（Grade A）</div>
          <div className="kpi-val" style={{ color: "var(--amber)" }}>
            <span data-testid="kpi-a-rate-value">{formatRate(kpis.gradeARate)}%</span>
          </div>
          <div className="kpi-foot">
            {total > 0
              ? `${kpis.gradeACount} / ${total} 达到 Grade A · 准生产 B 占 ${kpis.gradeBCount} 条`
              : "暂无体检样本，发起第一次体检后自动统计"}
          </div>
        </div>

        <div className="card kpi-card">
          <div className="kpi-label">触发 P0 熔断拦截（Grade D）</div>
          <div className="kpi-val" style={{ color: "var(--red)" }}>
            <span data-testid="kpi-d-count-value">{kpis.gradeDCount}</span>{" "}
            <span className="kpi-unit">次</span>
          </div>
          <div className="kpi-foot">
            {kpis.gradeDCount > 0
              ? "主要来源：跨角色越权 / 主流程断链 / 白屏崩溃"
              : "当前暂无触发 P0 熔断的体检记录"}
          </div>
        </div>

        <div className="card kpi-card">
          <div className="kpi-label">全部体检平均底线分</div>
          <div className="kpi-val" style={{ color: "var(--cyan)" }}>
            <span data-testid="kpi-avg-score-value">{avgLabel}</span>
            {total > 0 ? <span className="kpi-unit"> / 100</span> : null}
          </div>
          <div className="kpi-foot">
            {kpis.avgTokens != null
              ? `平均生成消耗 ${formatTokens(kpis.avgTokens)} Token（BA 口径）`
              : "按场景 + 模型 + 时间支持同配置多轮复测追踪"}
          </div>
        </div>
      </div>

      {/* ---------- Main audit records table ---------- */}
      <div className="card table-card">
        <div className="card-title table-card-title">
          <span>
            全部体检记录（一次体检一条 · 唯一键：
            <code className="ic">场景 + 模型 + 时间</code>）
          </span>
          <span className="card-sub">
            {audits.length === 0
              ? "发起第一次黑盒体检后，这里会自动汇总全部记录"
              : `当前显示 ${filtered.length} / ${audits.length} 条记录 · 点击任一行查看分数与带截图 Bug 清单`}
          </span>
        </div>

        {audits.length === 0 ? (
          <EmptyState
            title="还没有任何体检记录"
            description="只需贴一条对话链接或手动填写一个活体 Web 地址，约 20~60 秒即可产出五维底线分、评级与带现场截图的 Bug 清单。"
            action={
              <Link className="btn btn-primary" to="/new">
                + 发起第一次体检
              </Link>
            }
          />
        ) : (
          <>
            <div className="table-toolbar">
              <input
                className="toolbar-search"
                type="search"
                aria-label="搜索体检记录"
                placeholder="搜索场景、模型、Agent 或判定结论…"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
              <select
                aria-label="按场景筛选"
                value={scenarioFilter}
                onChange={(event) => setScenarioFilter(event.target.value)}
              >
                <option value="">全部场景</option>
                {scenarioOptions.map((scenario) => (
                  <option key={scenario} value={scenario}>
                    {scenario}
                  </option>
                ))}
              </select>
              <select
                aria-label="按模型筛选"
                value={modelFilter}
                onChange={(event) => setModelFilter(event.target.value)}
              >
                <option value="">全部模型</option>
                {modelOptions.map((model) => (
                  <option key={model} value={model}>
                    {model}
                  </option>
                ))}
              </select>
              <div className="filter-chips" role="group" aria-label="按评级筛选">
                {GRADE_CHIPS.map((chip) => (
                  <button
                    key={chip.value}
                    type="button"
                    className={`chip${gradeFilter === chip.value ? " on" : ""}`}
                    aria-pressed={gradeFilter === chip.value}
                    onClick={() => setGradeFilter(chip.value)}
                  >
                    {chip.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="table-scroll">
              <table className="audit-table">
                <thead>
                  <tr>
                    <th>场景</th>
                    <th>模型</th>
                    <th>体检时间</th>
                    <th>Agent / 模式</th>
                    <th>评级与得分</th>
                    <th>生成 Token</th>
                    <th>缺陷统计</th>
                    <th>核心判定摘要</th>
                    <th style={{ textAlign: "right" }}>详情</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.length === 0 ? (
                    <tr>
                      <td colSpan={9} className="table-empty">
                        <span>当前筛选条件下暂无体检记录。</span>
                        {hasActiveFilter ? (
                          <button type="button" className="btn btn-sm" onClick={resetFilters}>
                            清空筛选
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  ) : (
                    filtered.map((item) => {
                      const detailPath = `/audits/${encodeURIComponent(item.auditId)}`;
                      const sub = hostOf(item.baseUrl) || item.auditId;
                      return (
                        <tr
                          key={item.auditId}
                          className="audit-row"
                          tabIndex={0}
                          onClick={() => openDetail(item.auditId)}
                          onKeyDown={(event) => {
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              openDetail(item.auditId);
                            }
                          }}
                        >
                          <td>
                            <div className="key-cell">
                              <div className="key-title">{item.scenario}</div>
                              <div className="key-sub">{sub}</div>
                            </div>
                          </td>
                          <td>
                            <code className="ic">{item.model}</code>
                          </td>
                          <td>
                            <span className="mono-time">{item.timeLabel}</span>
                          </td>
                          <td>
                            <span className="tag">
                              {item.agent} / {item.mode}
                            </span>
                          </td>
                          <td>
                            <span className={`grade ${item.grade}`}>
                              Grade {item.grade} · {formatScore(item.score)}
                            </span>
                          </td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            {item.token_usage ? (
                              <div className="key-cell" style={{ minWidth: "auto" }}>
                                <div className="key-title">
                                  {formatTokens(item.totalTokens ?? item.token_usage.total_tokens)}
                                </div>
                                <div className="key-sub">
                                  入 {formatTokens(item.token_usage.prompt_tokens)} · 出{" "}
                                  {formatTokens(item.token_usage.completion_tokens)}
                                </div>
                              </div>
                            ) : (
                              <span className="card-sub">—</span>
                            )}
                          </td>
                          <td>
                            <span className="sev-counts">
                              <span className="c0">P0:{item.p0}</span>
                              <span className="c1">P1:{item.p1}</span>
                              <span className="c2">P2:{item.p2}</span>
                            </span>
                          </td>
                          <td className="summary-cell" title={item.summary}>
                            {item.summary}
                          </td>
                          <td style={{ textAlign: "right" }}>
                            <Link
                              className="btn btn-sm"
                              to={detailPath}
                              onClick={(event) => event.stopPropagation()}
                            >
                              详情 →
                            </Link>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      {/* ---------- Bottom 2-column analytics ---------- */}
      <div className="grid-12 analytics-grid">
        <div className="card">
          <div className="card-title">
            <span>高频通病排行榜（按命中率排序，直连研发排期）</span>
            <span className="card-sub">统计口径：全部体检自动归因</span>
          </div>
          {topIssues.length === 0 ? (
            <p className="card-sub analytics-empty">
              暂无通病排行数据，完成更多体检后自动汇总高频问题与命中率。
            </p>
          ) : (
            topIssues.map((issue, index) => (
              <div className="bar-item" key={`${issue.title}-${index}`}>
                <div className="bar-head">
                  <span className="bar-label">
                    {index + 1}. {issue.title}
                  </span>
                  <span className="bar-meta">
                    {issue.severity ? (
                      <span className={`sev ${issue.severity}`}>{issue.severity}</span>
                    ) : null}
                    {issue.tag ? (
                      <span className={`tag ${topIssueTagTone(issue.tag)}`.trim()}>{issue.tag}</span>
                    ) : null}{" "}
                    <b>{formatPercent(issue.percent)}</b>
                    {issue.count !== null && issue.total !== null && issue.total > 0 ? (
                      <span className="bar-count">
                        {" "}
                        ({issue.count}/{issue.total})
                      </span>
                    ) : issue.count !== null ? (
                      <span className="bar-count"> ({issue.count} 次)</span>
                    ) : null}
                    {issue.hits !== null && issue.hits !== issue.count ? (
                      <span className="bar-count"> · 命中 {issue.hits} 次</span>
                    ) : null}
                  </span>
                </div>
                <div className="bar-track">
                  <div
                    className="bar-fill"
                    style={{
                      width: `${Math.max(0, Math.min(100, issue.percent))}%`,
                      background: TOP_ISSUE_COLORS[index % TOP_ISSUE_COLORS.length],
                    }}
                  />
                </div>
              </div>
            ))
          )}
        </div>

        <div className="card">
          <div className="card-title">
            <span>问题根因分布（拆清“模型 vs 工厂底座”）</span>
            <span className="card-sub">避免盲目归咎模型</span>
          </div>
          {rootCauses.length === 0 ? (
            <p className="card-sub analytics-empty">
              暂无根因分布数据，完成体检并归因后自动生成。
            </p>
          ) : (
            <>
              {rootCauses.map((cause) => (
                <div className="bar-item" key={cause.key}>
                  <div className="bar-head">
                    <span className="bar-label">
                      {cause.label}
                      {isKnownRootCause(cause.key) ? (
                        <>
                          {" "}
                          （<code className="ic">{cause.key}</code>）
                        </>
                      ) : null}
                    </span>
                    <span>
                      <b>{formatPercent(cause.percent)}</b>
                      <span className="bar-count"> · {cause.count} 项</span>
                      {cause.p0Count !== null && cause.p0Count > 0 ? (
                        <span className="bar-p0">（含 P0 {cause.p0Count} 项）</span>
                      ) : null}
                    </span>
                  </div>
                  <div className="bar-track">
                    <div
                      className="bar-fill"
                      style={{
                        width: `${Math.max(0, Math.min(100, cause.percent))}%`,
                        background: rootCauseColor(cause.key),
                      }}
                    />
                  </div>
                </div>
              ))}
              <div className="key-conclusion">
                {deterministicShare > 0 ? (
                  <>
                    <b>关键结论：</b>当前约 <b>{Math.round(deterministicShare)}%</b>{" "}
                    的高危与高频失分来自「蓝图编译器 + 脚手架默认坑 + 自测门禁漏检」这三块确定性工程缺口，而非模型智力上限。
                  </>
                ) : (
                  <>
                    <b>关键结论：</b>当前失分主要来自「
                    {ROOT_CAUSE_DISTRIBUTION_LABELS.model_impl}」（约{" "}
                    <b>{Math.round(modelShare)}%</b>），建议结合具体缺陷回流到模型与脚手架联合排查。
                  </>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
