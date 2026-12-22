import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, readableError } from "../api/client";
import type { BenchmarkIssue, Snapshot, SnapshotFile } from "../api/types";
import FileTree from "./FileTree";
import SkillCodeEditor from "./SkillCodeEditor";
import { Badge } from "./Badge";
import { IssueCountBadges, IssueSeverityBadge } from "./IssueBadges";
import { useToast } from "./Toast";
import { changedPaths } from "../lib/diff";
import { shortHash } from "../lib/format";
import {
  countIssues,
  issueTodoSnippet,
  sortIssues,
} from "../lib/issues";
import { LoadingState } from "./States";

export interface InlineSkillEditorDrawerProps {
  assetId: string;
  benchmarkId: string;
  snapshotHash?: string;
  problemNote?: string;
  problemModel?: string;
  /** 父组件每次登记/切换/删除问题后递增，触发 Bug 清单刷新。 */
  issuesVersion?: number;
  onIssuesChanged?: () => void;
  onClose: () => void;
  onSaved?: (snapshot: Snapshot) => void;
  onRetest?: (benchmarkId: string) => void;
}

function orderFiles(files: SnapshotFile[]): SnapshotFile[] {
  return [...files].sort((left, right) => {
    if (left.path === "SKILL.md") return -1;
    if (right.path === "SKILL.md") return 1;
    return left.path.localeCompare(right.path);
  });
}

export default function InlineSkillEditorDrawer({
  assetId,
  benchmarkId,
  snapshotHash,
  problemNote = "",
  problemModel = "",
  issuesVersion = 0,
  onIssuesChanged,
  onClose,
  onSaved,
  onRetest,
}: InlineSkillEditorDrawerProps) {
  const toast = useToast();
  const navigate = useNavigate();
  const [baseSnapshot, setBaseSnapshot] = useState<Snapshot | null>(null);
  const [files, setFiles] = useState<SnapshotFile[]>([]);
  const [selectedPath, setSelectedPath] = useState("SKILL.md");
  const [issues, setIssues] = useState<BenchmarkIssue[]>([]);
  const [note, setNote] = useState(
    problemNote ? `针对登记问题：${problemNote}` : "",
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"none" | "failed_only" | "all" | null>(null);

  useEffect(() => {
    if (!benchmarkId) return;
    let cancelled = false;
    api
      .listIssues(benchmarkId)
      .then((result) => {
        if (!cancelled) {
          setIssues(Array.isArray(result.items) ? sortIssues(result.items) : []);
        }
      })
      .catch(() => {
        if (!cancelled) setIssues([]);
      });
    return () => {
      cancelled = true;
    };
  }, [benchmarkId, issuesVersion]);

  const issueCounts = useMemo(() => countIssues(issues), [issues]);

  const loadData = useCallback(async () => {
    if (!assetId) return;
    setLoading(true);
    try {
      let targetHash = snapshotHash ?? null;
      if (!targetHash) {
        const asset = await api.getAsset(assetId);
        const list = [...(asset.snapshots ?? [])].sort((left, right) =>
          left.created_at.localeCompare(right.created_at),
        );
        targetHash = list[list.length - 1]?.snapshot_hash ?? null;
      }
      if (!targetHash) {
        setError("该 Skill 还没有任何快照，无法对照改写。");
        return;
      }
      const snapshot = await api.getSnapshot(targetHash);
      const ordered = orderFiles(
        Array.isArray(snapshot.content?.files) ? snapshot.content.files : [],
      );
      setBaseSnapshot(snapshot);
      setFiles(ordered);
      setSelectedPath(ordered[0]?.path ?? "SKILL.md");
      setError(null);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setLoading(false);
    }
  }, [assetId, snapshotHash]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const baseFiles = baseSnapshot?.content?.files ?? [];
  const currentFile = files.find((file) => file.path === selectedPath) ?? files[0];
  const modifiedPaths = useMemo(
    () => changedPaths(baseFiles, files),
    [baseFiles, files],
  );
  const dirty = modifiedPaths.length > 0;

  const updateContent = useCallback(
    (value: string) => {
      if (!currentFile) return;
      setFiles((current) =>
        current.map((file) =>
          file.path === currentFile.path ? { ...file, content: value } : file,
        ),
      );
    },
    [currentFile],
  );

  function handleAddFile(path: string) {
    setFiles((current) => [...current, { path, content: "" }]);
    setSelectedPath(path);
  }

  function handleDeleteFile(path: string) {
    setFiles((current) => {
      const next = current.filter((file) => file.path !== path);
      if (path === selectedPath) {
        setSelectedPath(next[0]?.path ?? "SKILL.md");
      }
      return next;
    });
  }

  function insertProblemClause() {
    if (!problemNote.trim()) {
      toast.show("还没有可插入的问题备注，请先在上方产物卡片中填写", "error");
      return;
    }
    const skill = files.find((file) => file.path === "SKILL.md");
    if (!skill) {
      toast.show("当前快照缺少 SKILL.md，无法插入验收条款", "error");
      return;
    }
    const clause = `\n\n## 本次验收条款（来自登记问题）\n- ${problemNote
      .trim()
      .split("\n")
      .join("\n- ")}\n`;
    setFiles((current) =>
      current.map((file) =>
        file.path === "SKILL.md"
          ? { ...file, content: `${file.content ?? ""}${clause}` }
          : file,
      ),
    );
    setSelectedPath("SKILL.md");
    toast.show("已把问题备注插入 SKILL.md 末尾，可继续微调");
  }

  async function toggleIssue(issue: BenchmarkIssue) {
    try {
      const updated = await api.updateIssue(benchmarkId, issue.id, {
        status: issue.status === "resolved" ? "open" : "resolved",
      });
      setIssues((current) =>
        sortIssues(current.map((item) => (item.id === updated.id ? updated : item))),
      );
      onIssuesChanged?.();
      toast.show(
        updated.status === "resolved"
          ? `已划掉 [${updated.severity}] ${updated.title}`
          : `已重新打开 [${updated.severity}] ${updated.title}`,
      );
    } catch (cause) {
      toast.show(readableError(cause), "error");
    }
  }

  function insertIssueTodo(issue: BenchmarkIssue) {
    const target =
      (currentFile && currentFile.encoding !== "base64" ? currentFile : null) ??
      files.find((file) => file.path === "SKILL.md" && file.encoding !== "base64") ??
      files[0];
    if (!target) {
      toast.show("当前快照没有可插入注释的文本文件", "error");
      return;
    }
    const snippet = issueTodoSnippet(target.path, issue);
    setFiles((current) =>
      current.map((file) =>
        file.path === target.path
          ? { ...file, content: `${file.content ?? ""}${snippet}` }
          : file,
      ),
    );
    setSelectedPath(target.path);
    toast.show(`已在 ${target.path} 插入 [${issue.severity}] 待办注释`);
  }

  async function handleSave(scope: "none" | "failed_only" | "all") {
    if (!baseSnapshot) return;
    setBusy(scope);
    try {
      const merged = files.map((file) => ({
        ...file,
        content: file.content ?? "",
      }));
      const created = await api.createSnapshot(assetId, {
        content: { ...baseSnapshot.content, files: merged },
        parent_snapshot_hash: baseSnapshot.snapshot_hash,
        note:
          note.trim() ||
          (scope === "failed_only"
            ? "对照产物问题改写后仅复测问题模型"
            : scope === "all"
              ? "对照产物问题改写后全矩阵复测"
              : "对照产物问题手动保存新快照"),
      });
      onSaved?.(created);

      if (scope === "none") {
        const savedFiles = Array.isArray(created.content?.files)
          ? orderFiles(created.content.files)
          : files;
        setBaseSnapshot(created);
        setFiles(savedFiles);
        setSelectedPath((current) =>
          savedFiles.some((file) => file.path === current)
            ? current
            : savedFiles[0]?.path ?? "SKILL.md",
        );
        toast.show(`已保存不可变快照 ${shortHash(created.snapshot_hash)}`);
        return;
      }

      const retest = await api.retestBenchmark(benchmarkId, {
        snapshot_hash: created.snapshot_hash,
        scope,
        async_mode: true,
      });
      toast.show(
        `已保存 ${shortHash(created.snapshot_hash)}，正在${
          scope === "failed_only" ? "仅复测问题模型" : "全矩阵复测"
        }（${retest.benchmark_id}）`,
      );
      onRetest?.(retest.benchmark_id);
      navigate(`/benchmarks/${retest.benchmark_id}`);
    } catch (cause) {
      toast.show(readableError(cause), "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <aside className="inline-editor" data-testid="inline-skill-editor" aria-label="对照问题编辑 Skill">
      <div className="inline-editor-head">
        <div>
          <div className="card-title" style={{ fontSize: 14 }}>
            对照问题编辑 Skill
            {problemModel ? (
              <Badge tone="amber">问题模型 · {problemModel}</Badge>
            ) : null}
          </div>
          <div className="card-sub">
            左侧看产物与问题，右侧直接改 SKILL.md；保存生成不可变新快照。
          </div>
        </div>
        <button className="btn btn-sm" type="button" onClick={onClose}>
          退出分屏
        </button>
      </div>

      {loading ? (
        <LoadingState label="正在读取 Skill 快照…" />
      ) : error || !baseSnapshot ? (
        <div className="card" role="alert">
          <div className="card-title" style={{ color: "var(--red)" }}>
            快照加载失败
          </div>
          <p className="card-sub" style={{ marginTop: 6 }}>
            {error ?? "未知错误"}
          </p>
          <button className="btn btn-sm" type="button" onClick={() => void loadData()}>
            重新加载
          </button>
        </div>
      ) : (
        <div className="inline-editor-body">
          <div className="inline-editor-tree">
            <div className="inline-editor-tree-title">
              {assetId ? "Skill 快照文件树" : "文件树"}
              <span className="mono">{shortHash(baseSnapshot.snapshot_hash)}</span>
            </div>
            <FileTree
              files={files}
              selectedPath={currentFile?.path ?? "SKILL.md"}
              modifiedPaths={modifiedPaths}
              onSelect={setSelectedPath}
              onAddFile={handleAddFile}
              onDeleteFile={handleDeleteFile}
            />
          </div>

          <div className="inline-editor-main">
            {currentFile ? (
              <SkillCodeEditor
                key={currentFile.path}
                path={currentFile.path}
                value={currentFile.content ?? ""}
                baseValue={
                  baseFiles.find((file) => file.path === currentFile.path)?.content ?? ""
                }
                encoding={currentFile.encoding}
                onChange={updateContent}
                onSaveShortcut={() => void handleSave("none")}
                height="360px"
                minHeight={280}
              />
            ) : (
              <div className="notice">快照中没有文件，请先在左侧新建 SKILL.md。</div>
            )}

            <div className="field" style={{ marginTop: 10 }}>
              <label htmlFor="inline-snapshot-note">修改说明（写入快照 note）</label>
              <input
                id="inline-snapshot-note"
                className="field-input"
                value={note}
                onChange={(event) => setNote(event.target.value)}
                placeholder="例如：把「尽量检查」改为强制验收条款"
              />
            </div>

            {problemNote ? (
              <button
                className="btn btn-sm"
                type="button"
                style={{ marginTop: 8 }}
                onClick={insertProblemClause}
              >
                将问题备注插入 SKILL.md 作为验收条款
              </button>
            ) : null}

            <section
              className="bug-panel inline-editor-issues"
              aria-label="本次评测 Bug 清单"
              data-testid="inline-issue-panel"
            >
              <div className="bug-panel-head">
                <strong>本次评测 Bug 清单</strong>
                <IssueCountBadges counts={issueCounts} />
              </div>
              {issues.length === 0 ? (
                <div className="bug-empty">
                  本次评测还没有登记问题；可在左侧产物卡片底部逐条登记。
                </div>
              ) : (
                <ul className="bug-list">
                  {issues.map((issue) => (
                    <li
                      key={issue.id}
                      className={`bug-item${issue.status === "resolved" ? " bug-item-resolved" : ""}`}
                      data-testid={`inline-issue-${issue.id}`}
                    >
                      <IssueSeverityBadge severity={issue.severity} />
                      <div className="bug-item-main">
                        <div className="bug-item-title">
                          {issue.status === "resolved" ? (
                            <span className="bug-check" aria-label="已处理">
                              ✓
                            </span>
                          ) : null}
                          <span>{issue.title}</span>
                        </div>
                        <span className="bug-item-model mono">{issue.model}</span>
                        {issue.artifact_path ? (
                          <span className="bug-item-artifact mono">
                            {issue.artifact_path}
                          </span>
                        ) : null}
                        {issue.detail ? (
                          <p className="bug-item-detail">{issue.detail}</p>
                        ) : null}
                      </div>
                      <div className="bug-item-actions">
                        <button
                          className="btn btn-sm"
                          type="button"
                          onClick={() => void toggleIssue(issue)}
                          aria-label={
                            issue.status === "resolved"
                              ? `标记待修 ${issue.title}`
                              : `标记已处理 ${issue.title}`
                          }
                        >
                          {issue.status === "resolved" ? "标记待修" : "标记已处理"}
                        </button>
                        <button
                          className="btn btn-sm"
                          type="button"
                          onClick={() => insertIssueTodo(issue)}
                          aria-label={`插入待办注释 ${issue.title}`}
                        >
                          插入待办注释
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <div className="inline-editor-actions">
              <button
                className="btn btn-sm"
                type="button"
                onClick={() => void handleSave("none")}
                disabled={busy !== null}
              >
                {busy === "none" ? "正在保存…" : "保存新快照"}
              </button>
              <button
                className="btn btn-sm btn-green"
                type="button"
                onClick={() => void handleSave("failed_only")}
                disabled={busy !== null}
              >
                {busy === "failed_only" ? "正在保存并复测…" : "保存并仅复测问题模型"}
              </button>
              <button
                className="btn btn-sm btn-primary"
                type="button"
                onClick={() => void handleSave("all")}
                disabled={busy !== null}
              >
                {busy === "all" ? "正在保存并复测…" : "保存并全矩阵复测"}
              </button>
              <span className="card-sub">
                {dirty ? `${modifiedPaths.length} 个文件已修改` : "尚未修改任何文件"}
              </span>
            </div>
          </div>
        </div>
      )}

      {toast.node}
    </aside>
  );
}