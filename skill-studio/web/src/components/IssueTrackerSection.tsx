import { useMemo, useState } from "react";
import { api, readableError } from "../api/client";
import type {
  BenchmarkIssue,
  IssuePatchBody,
  IssueSeverity,
  IssueStatus,
} from "../api/types";
import type { ArtifactEditRequest } from "./ArtifactCompareSection";
import {
  ISSUE_SEVERITIES,
  ISSUE_SEVERITY_LABELS,
  countIssues,
  nextIssueSeverity,
  sortIssues,
} from "../lib/issues";

type StatusFilter = "all" | IssueStatus;
type SeverityFilter = "all" | IssueSeverity;

const STATUS_TABS: Array<{ key: StatusFilter; label: string }> = [
  { key: "all", label: "全部" },
  { key: "open", label: "待修复" },
  { key: "resolved", label: "已处理" },
];

function fileNameOf(path: string | null): string | null {
  if (!path) return null;
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

export interface IssueTrackerSectionProps {
  benchmarkId: string;
  issues: BenchmarkIssue[];
  /** 本次评测出现的模型，用于筛选与新建问题归属。 */
  models: string[];
  onIssueCreated: (issue: BenchmarkIssue) => void;
  onIssueUpdated: (issue: BenchmarkIssue) => void;
  onIssueDeleted: (issueId: string) => void;
  onEditSkill: (request: ArtifactEditRequest) => void;
}

interface IssueDraft {
  id: string;
  title: string;
  detail: string;
}

/**
 * Linear / Plane 风格的全宽 Issue Tracker：
 * 状态 Tab + 优先级筛选 + 模型筛选 + 搜索 + 行内快捷操作 + 展开详情编辑。
 */
export default function IssueTrackerSection({
  benchmarkId,
  issues,
  models,
  onIssueCreated,
  onIssueUpdated,
  onIssueDeleted,
  onEditSkill,
}: IssueTrackerSectionProps) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>("all");
  const [modelFilter, setModelFilter] = useState<string>("all");
  const [query, setQuery] = useState("");

  const [creating, setCreating] = useState(false);
  const [createSeverity, setCreateSeverity] = useState<IssueSeverity>("P1");
  const [createModel, setCreateModel] = useState<string>("");
  const [createTitle, setCreateTitle] = useState("");
  const [createDetail, setCreateDetail] = useState("");
  const [creatingBusy, setCreatingBusy] = useState(false);

  const [draft, setDraft] = useState<IssueDraft | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const counts = useMemo(() => countIssues(issues), [issues]);

  const modelOptions = useMemo(() => {
    const set = new Set<string>();
    for (const model of models) {
      if (model) set.add(model);
    }
    for (const issue of issues) {
      if (issue.model) set.add(issue.model);
    }
    return [...set].sort((left, right) => left.localeCompare(right));
  }, [issues, models]);

  const statusCounts: Record<StatusFilter, number> = {
    all: counts.total,
    open: counts.open,
    resolved: counts.resolved,
  };

  const filtered = useMemo(() => {
    const trimmedQuery = query.trim().toLowerCase();
    return sortIssues(issues).filter((issue) => {
      if (statusFilter !== "all" && issue.status !== statusFilter) return false;
      if (severityFilter !== "all" && issue.severity !== severityFilter) return false;
      if (modelFilter !== "all" && issue.model !== modelFilter) return false;
      if (trimmedQuery) {
        const haystack = [
          issue.title,
          issue.detail,
          issue.model,
          issue.artifact_path ?? "",
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(trimmedQuery)) return false;
      }
      return true;
    });
  }, [issues, modelFilter, query, severityFilter, statusFilter]);

  async function patchIssue(issue: BenchmarkIssue, body: IssuePatchBody) {
    setBusyId(issue.id);
    setError(null);
    try {
      const updated = await api.updateIssue(benchmarkId, issue.id, body);
      onIssueUpdated(updated);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function removeIssue(issue: BenchmarkIssue) {
    setBusyId(issue.id);
    setError(null);
    try {
      await api.deleteIssue(benchmarkId, issue.id);
      if (draft?.id === issue.id) setDraft(null);
      onIssueDeleted(issue.id);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setBusyId(null);
    }
  }

  async function createIssue(event?: { preventDefault: () => void }) {
    event?.preventDefault();
    const trimmed = createTitle.trim();
    if (!trimmed || creatingBusy) return;
    setCreatingBusy(true);
    setError(null);
    try {
      const created = await api.createIssue(benchmarkId, {
        severity: createSeverity,
        title: trimmed,
        detail: createDetail.trim(),
        ...(createModel ? { model: createModel } : {}),
      });
      onIssueCreated(created);
      setCreateTitle("");
      setCreateDetail("");
      setCreateSeverity("P1");
      setCreating(false);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setCreatingBusy(false);
    }
  }

  async function saveDraft(issue: BenchmarkIssue) {
    if (!draft || draft.id !== issue.id || !draft.title.trim()) return;
    await patchIssue(issue, {
      title: draft.title.trim(),
      detail: draft.detail.trim(),
    });
    setDraft(null);
  }

  function toggleDraft(issue: BenchmarkIssue) {
    if (draft?.id === issue.id) {
      setDraft(null);
      return;
    }
    setDraft({ id: issue.id, title: issue.title, detail: issue.detail });
  }

  function editSkill(issue: BenchmarkIssue) {
    onEditSkill({
      attemptId: issue.attempt_id ?? `issue:${issue.id}`,
      model: issue.model,
      agent: issue.agent,
      repeat: 0,
      note: `[${issue.severity}] ${issue.title}${issue.detail ? `：${issue.detail}` : ""}`,
    });
  }

  return (
    <section className="card issue-tracker" data-testid="issue-tracker">
      <div className="issue-tracker-head">
        <div>
          <div className="card-title">问题跟踪 · Issue Tracker</div>
          <div className="card-sub">
            像 Linear 一样集中管理本次运行的问题：点圆圈勾选已处理、点 P0/P1/P2 循环切换优先级，点标题展开详情编辑。
          </div>
        </div>
        <div className="issue-tracker-head-actions">
          <span className="issue-tracker-total">
            {counts.open} 待修复 · {counts.resolved} 已处理
          </span>
          <button
            className={`btn btn-sm${creating ? "" : " btn-primary"}`}
            type="button"
            aria-expanded={creating}
            onClick={() => setCreating((value) => !value)}
          >
            {creating ? "取消新建" : "+ 新建问题"}
          </button>
        </div>
      </div>

      <div className="issue-tracker-toolbar">
        <div className="issue-tracker-tabs" role="tablist" aria-label="按状态筛选问题">
          {STATUS_TABS.map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={statusFilter === tab.key}
              className={`issue-tracker-tab${
                statusFilter === tab.key ? " issue-tracker-tab-active" : ""
              }`}
              data-testid={`tracker-tab-${tab.key}`}
              onClick={() => setStatusFilter(tab.key)}
            >
              {tab.label}
              <span className="issue-tracker-tab-count">{statusCounts[tab.key]}</span>
            </button>
          ))}
        </div>

        <div className="issue-tracker-filters">
          <div className="issue-tracker-sev-filter" role="group" aria-label="按优先级筛选">
            <button
              type="button"
              className={`issue-tracker-pill${
                severityFilter === "all" ? " issue-tracker-pill-active" : ""
              }`}
              aria-pressed={severityFilter === "all"}
              data-testid="tracker-sev-all"
              onClick={() => setSeverityFilter("all")}
            >
              全部
              <span className="issue-tracker-pill-count">{counts.total}</span>
            </button>
            {ISSUE_SEVERITIES.map((option) => (
              <button
                key={option}
                type="button"
                className={`issue-tracker-pill issue-tracker-pill-${option.toLowerCase()}${
                  severityFilter === option ? " issue-tracker-pill-active" : ""
                }`}
                aria-pressed={severityFilter === option}
                data-testid={`tracker-sev-${option}`}
                onClick={() => setSeverityFilter(option)}
              >
                {ISSUE_SEVERITY_LABELS[option]}
                <span className="issue-tracker-pill-count">{counts[option]}</span>
              </button>
            ))}
          </div>

          <select
            className="field-select issue-tracker-select"
            aria-label="按模型筛选"
            value={modelFilter}
            onChange={(event) => setModelFilter(event.target.value)}
          >
            <option value="all">全部模型</option>
            {modelOptions.map((model) => (
              <option key={model} value={model}>
                {model}
              </option>
            ))}
          </select>

          <input
            className="field-input issue-tracker-search"
            aria-label="搜索问题"
            placeholder="搜索标题 / 详情 / 产物…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      </div>

      {creating ? (
        <form
          className="issue-tracker-create"
          data-testid="issue-tracker-create"
          onSubmit={(event) => void createIssue(event)}
        >
          <div className="issue-tracker-create-row">
            <select
              className="field-select issue-tracker-select"
              aria-label="新问题优先级"
              value={createSeverity}
              onChange={(event) => setCreateSeverity(event.target.value as IssueSeverity)}
            >
              {ISSUE_SEVERITIES.map((option) => (
                <option key={option} value={option}>
                  {ISSUE_SEVERITY_LABELS[option]}
                </option>
              ))}
            </select>
            <select
              className="field-select issue-tracker-select"
              aria-label="新问题归属模型"
              value={createModel}
              onChange={(event) => setCreateModel(event.target.value)}
            >
              <option value="">共性问题（不限模型）</option>
              {modelOptions.map((model) => (
                <option key={model} value={model}>
                  {model}
                </option>
              ))}
            </select>
            <input
              className="field-input issue-tracker-create-title"
              aria-label="新问题标题"
              placeholder="问题标题（必填）"
              value={createTitle}
              autoFocus
              onChange={(event) => setCreateTitle(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                  event.preventDefault();
                  void createIssue();
                }
              }}
            />
          </div>
          <textarea
            className="field-input issue-tracker-textarea"
            aria-label="新问题详情"
            placeholder="补充详情（可选），⌘ + Enter 快速创建"
            value={createDetail}
            onChange={(event) => setCreateDetail(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                event.preventDefault();
                void createIssue();
              }
            }}
          />
          <div className="issue-tracker-create-actions">
            <span className="issue-tracker-hint">⌘ + Enter 快速创建</span>
            <button className="btn btn-sm" type="button" onClick={() => setCreating(false)}>
              取消
            </button>
            <button
              className="btn btn-sm btn-primary"
              type="submit"
              disabled={!createTitle.trim() || creatingBusy}
            >
              {creatingBusy ? "创建中…" : "创建"}
            </button>
          </div>
        </form>
      ) : null}

      {error ? (
        <div className="issue-tracker-error" role="alert">
          {error}
        </div>
      ) : null}

      {issues.length === 0 ? (
        <div className="issue-tracker-empty" data-testid="issue-tracker-empty">
          <span className="issue-tracker-empty-icon" aria-hidden="true">
            ✓
          </span>
          <span>本次运行暂无登记问题，可在上方产物卡片一键速记或点击右上角新建。</span>
        </div>
      ) : filtered.length === 0 ? (
        <div className="issue-tracker-empty" data-testid="issue-tracker-filtered-empty">
          <span className="issue-tracker-empty-icon" aria-hidden="true">
            ⌕
          </span>
          <span>没有符合当前筛选条件的问题，试试清空筛选或调整搜索词。</span>
        </div>
      ) : (
        <ul className="issue-tracker-list" data-testid="issue-tracker-list">
          {filtered.map((issue, index) => {
            const resolved = issue.status === "resolved";
            const expanded = draft?.id === issue.id;
            const busy = busyId === issue.id;
            const file = fileNameOf(issue.artifact_path);
            return (
              <li
                key={issue.id}
                className={`issue-tracker-row${resolved ? " issue-tracker-row-resolved" : ""}${
                  expanded ? " issue-tracker-row-open" : ""
                }`}
                data-testid={`issue-row-${issue.id}`}
              >
                <div className="issue-tracker-row-main">
                  <button
                    type="button"
                    className={`issue-tracker-status${
                      resolved ? " issue-tracker-status-resolved" : ""
                    }`}
                    disabled={busy}
                    aria-label={
                      resolved ? `标记待修 ${issue.title}` : `标记已处理 ${issue.title}`
                    }
                    title={resolved ? "标记待修" : "标记已处理"}
                    data-testid={`issue-status-${issue.id}`}
                    onClick={() =>
                      void patchIssue(issue, {
                        status: resolved ? "open" : "resolved",
                      })
                    }
                  >
                    {resolved ? "✓" : ""}
                  </button>

                  <button
                    type="button"
                    className={`issue-sev issue-sev-${issue.severity.toLowerCase()} issue-sev-clickable`}
                    disabled={busy}
                    aria-label={`优先级 ${issue.severity}，点击切换优先级`}
                    title="点击循环切换：P0 → P1 → P2"
                    data-testid={`issue-sev-${issue.id}`}
                    onClick={() =>
                      void patchIssue(issue, {
                        severity: nextIssueSeverity(issue.severity),
                      })
                    }
                  >
                    {issue.severity}
                  </button>

                  <span className="issue-tracker-index mono">#{index + 1}</span>

                  <button
                    type="button"
                    className={`issue-tracker-title${
                      resolved ? " issue-tracker-title-resolved" : ""
                    }`}
                    aria-expanded={expanded}
                    title={issue.title}
                    onClick={() => toggleDraft(issue)}
                  >
                    {issue.title}
                  </button>

                  <span className="issue-tracker-chips">
                    <span className="issue-tracker-chip mono">
                      {issue.model || "共性问题"}
                    </span>
                    {file ? (
                      <span className="issue-tracker-chip issue-tracker-chip-file">
                        📄 {file}
                      </span>
                    ) : null}
                  </span>

                  <span className="issue-tracker-row-actions">
                    <button
                      type="button"
                      className="issue-tracker-action"
                      onClick={() => editSkill(issue)}
                    >
                      改 Skill →
                    </button>
                    <button
                      type="button"
                      className="issue-tracker-action issue-tracker-action-danger"
                      aria-label={`删除问题 ${issue.title}`}
                      onClick={() => void removeIssue(issue)}
                    >
                      删除
                    </button>
                  </span>
                </div>

                {expanded && draft ? (
                  <div className="issue-tracker-detail">
                    <label className="issue-tracker-field">
                      <span>标题</span>
                      <input
                        className="field-input"
                        aria-label="编辑问题标题"
                        value={draft.title}
                        onChange={(event) =>
                          setDraft({ ...draft, title: event.target.value })
                        }
                      />
                    </label>
                    <label className="issue-tracker-field">
                      <span>详情</span>
                      <textarea
                        className="field-input issue-tracker-textarea"
                        aria-label="编辑问题详情"
                        value={draft.detail}
                        placeholder="补充复现步骤、期望效果或验收标准…"
                        onChange={(event) =>
                          setDraft({ ...draft, detail: event.target.value })
                        }
                        onKeyDown={(event) => {
                          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                            event.preventDefault();
                            void saveDraft(issue);
                          }
                        }}
                      />
                    </label>
                    <div className="issue-tracker-detail-actions">
                      <span className="issue-tracker-hint">⌘ + Enter 保存</span>
                      <button
                        className="btn btn-sm"
                        type="button"
                        onClick={() => setDraft(null)}
                      >
                        取消
                      </button>
                      <button
                        className="btn btn-sm btn-primary"
                        type="button"
                        disabled={!draft.title.trim() || busy}
                        onClick={() => void saveDraft(issue)}
                      >
                        保存
                      </button>
                    </div>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}