import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, readableError } from "../api/client";
import type {
  AssetSnapshotSummary,
  BenchmarkIssue,
  Diagnosis,
  Snapshot,
  SnapshotFile,
  StudioAsset,
} from "../api/types";
import { Badge, passTone } from "../components/Badge";
import FileTree, {
  FileTypeGlyph,
  type FileTreeHandle,
} from "../components/FileTree";
import { IssueSeverityBadge } from "../components/IssueBadges";
import SkillCodeEditor, {
  isMarkdownPath,
  languageLabel,
  type CursorPosition,
  type EditorMode,
  type RevealTarget,
} from "../components/SkillCodeEditor";
import { ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import { normalizeDiagnosis } from "../lib/diagnosis";
import { changeStatusMap, type FileChangeStatus } from "../lib/diff";
import {
  chronologicalVersions,
  shortHash,
  versionLabel,
} from "../lib/format";
import { issueTodoSnippet, openIssueSummary, sortIssues } from "../lib/issues";

type ActivityView = "explorer" | "search" | "changes";

const ACTIVITY_ITEMS: Array<{
  id: ActivityView;
  label: string;
  title: string;
  icon: GlyphName;
}> = [
  { id: "explorer", label: "资源管理器（Explorer）", title: "资源管理器", icon: "explorer" },
  { id: "search", label: "全局搜索（Search）", title: "全局搜索", icon: "search" },
  { id: "changes", label: "源代码变更（Changes）", title: "源代码变更", icon: "changes" },
];

const VIEW_MODES: Array<{ mode: EditorMode; label: string; title: string }> = [
  { mode: "edit", label: "源码", title: "编辑源码" },
  { mode: "preview", label: "Markdown 预览", title: "Markdown 预览（.md 文件）" },
  { mode: "diff", label: "并排 Diff", title: "与基准快照并排 Diff" },
];

const STATUS_LABEL: Record<FileChangeStatus, string> = {
  M: "修改",
  A: "新增",
  D: "删除",
};

type GlyphName =
  | "explorer"
  | "search"
  | "changes"
  | "save"
  | "play"
  | "matrix"
  | "back"
  | "home"
  | "panel"
  | "plus"
  | "fold"
  | "close"
  | "branch";

const GLYPHS: Record<GlyphName, ReactNode> = {
  explorer: (
    <>
      <path d="M4 1.6h5.2L12.8 5v9.4H4z" />
      <path d="M9.2 1.7V5h3.5" />
    </>
  ),
  search: (
    <>
      <circle cx="6.8" cy="6.8" r="4.1" />
      <path d="M9.9 9.9l3.5 3.5" />
    </>
  ),
  changes: (
    <>
      <circle cx="4.3" cy="3.4" r="1.5" />
      <circle cx="4.3" cy="12.6" r="1.5" />
      <circle cx="11.6" cy="6.1" r="1.5" />
      <path d="M4.3 4.9v6.2" />
      <path d="M4.3 6.4h3.7a3.6 3.6 0 0 1 3.6 3.6v.4" />
    </>
  ),
  save: (
    <>
      <path d="M3 2.2h7.6L13 4.6v9.2H3z" />
      <path d="M5.2 2.4v3.4h5.2V2.4" />
      <path d="M5 13.6V9.2h6v4.4" />
    </>
  ),
  play: <path d="M5 3.2l7 4.8-7 4.8z" />,
  matrix: (
    <>
      <rect x="2.4" y="2.4" width="4.6" height="4.6" rx=".7" />
      <rect x="9" y="2.4" width="4.6" height="4.6" rx=".7" />
      <rect x="2.4" y="9" width="4.6" height="4.6" rx=".7" />
      <rect x="9" y="9" width="4.6" height="4.6" rx=".7" />
    </>
  ),
  back: (
    <>
      <path d="M13 8H3.4" />
      <path d="M6.8 4.4L3.2 8l3.6 3.6" />
    </>
  ),
  home: (
    <>
      <path d="M2.6 7.4L8 2.6l5.4 4.8" />
      <path d="M4.2 6.6v7h7.6v-7" />
    </>
  ),
  panel: (
    <>
      <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1" />
      <path d="M9.6 2.8v10.4" />
    </>
  ),
  plus: (
    <>
      <path d="M8 3.2v9.6" />
      <path d="M3.2 8h9.6" />
    </>
  ),
  fold: (
    <>
      <path d="M4 5.2L8 2.4l4 2.8" />
      <path d="M4 10.8L8 13.6l4-2.8" />
      <path d="M8 5.4v5.2" />
    </>
  ),
  close: (
    <>
      <path d="M4 4l8 8" />
      <path d="M12 4l-8 8" />
    </>
  ),
  branch: (
    <>
      <circle cx="4.4" cy="3.4" r="1.5" />
      <circle cx="4.4" cy="12.6" r="1.5" />
      <circle cx="11.6" cy="6.1" r="1.5" />
      <path d="M4.4 4.9v6.2" />
      <path d="M4.4 6.4h3.7a3.5 3.5 0 0 1 3.5 3.5v.2" />
    </>
  ),
};

function Glyph({ name, size = 15 }: { name: GlyphName; size?: number }) {
  return (
    <svg
      viewBox="0 0 16 16"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.25"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {GLYPHS[name]}
    </svg>
  );
}

function orderFiles(files: SnapshotFile[]): SnapshotFile[] {
  return [...files].sort((left, right) => {
    if (left.path === "SKILL.md") return -1;
    if (right.path === "SKILL.md") return 1;
    return left.path.localeCompare(right.path);
  });
}

function latestBenchmarkId(snapshots: AssetSnapshotSummary[]): string | null {
  for (let index = snapshots.length - 1; index >= 0; index -= 1) {
    const id = snapshots[index].latest_benchmark_id;
    if (id) return id;
  }
  return null;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function baseName(path: string): string {
  return path.split("/").pop() ?? path;
}

interface SearchHit {
  path: string;
  line: number;
  before: string;
  match: string;
  after: string;
}

/** 按文件类型生成待办注释片段。 */
function todoSnippet(path: string, text: string): string {
  const clean = text.replace(/--+/g, "—").replace(/\s+/g, " ").trim().slice(0, 180);
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  if (["md", "markdown", "mdx", "html", "htm", "xml"].includes(ext)) {
    return `\n\n<!-- TODO: ${clean} -->\n`;
  }
  if (["py", "sh", "bash", "yaml", "yml", "toml", "rb"].includes(ext)) {
    return `\n# TODO: ${clean}\n`;
  }
  if (["js", "jsx", "ts", "tsx", "css", "scss", "json", "java", "go"].includes(ext)) {
    return `\n// TODO: ${clean}\n`;
  }
  return `\nTODO: ${clean}\n`;
}

export default function SkillEditorPage() {
  const { id } = useParams<{ id: string }>();
  const assetId = id ?? "";
  const [searchParams] = useSearchParams();
  const fromBenchmark = searchParams.get("fromBenchmark");
  const navigate = useNavigate();
  const toast = useToast();
  const treeRef = useRef<FileTreeHandle>(null);

  const [asset, setAsset] = useState<StudioAsset | null>(null);
  const [snapshots, setSnapshots] = useState<AssetSnapshotSummary[]>([]);
  const [baseSnapshot, setBaseSnapshot] = useState<Snapshot | null>(null);
  const [files, setFiles] = useState<SnapshotFile[]>([]);
  const [selectedPath, setSelectedPath] = useState("SKILL.md");
  const [openTabs, setOpenTabs] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null);
  const [issues, setIssues] = useState<BenchmarkIssue[]>([]);
  const [issueBusyId, setIssueBusyId] = useState<string | null>(null);
  const [retestBenchmarkId, setRetestBenchmarkId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"none" | "failed_only" | "all" | null>(null);

  // ---- VS Code Web 工作台状态 ----
  const [activity, setActivity] = useState<ActivityView>("explorer");
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [sidebarWidth, setSidebarWidth] = useState(256);
  const [auxOpen, setAuxOpen] = useState(true);
  const [auxWidth, setAuxWidth] = useState(300);
  const [viewMode, setViewMode] = useState<EditorMode>("edit");
  const [cursor, setCursor] = useState<CursorPosition>({
    line: 1,
    column: 1,
    col: 1,
    lines: 1,
  });
  const [searchQuery, setSearchQuery] = useState("");
  const [revealLine, setRevealLine] = useState<RevealTarget | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const detail = await api.getAsset(assetId);
      setAsset(detail);
      const list = chronologicalVersions(detail.snapshots);
      setSnapshots(list);
      const latest = list[list.length - 1];
      if (!latest) {
        setError("该 Skill 还没有任何快照，请先在工作台导入 ZIP 或新建 Skill。");
        setLoading(false);
        return;
      }
      const snapshot = await api.getSnapshot(latest.snapshot_hash);
      const ordered = orderFiles(
        Array.isArray(snapshot.content?.files) ? snapshot.content.files : [],
      );
      setBaseSnapshot(snapshot);
      setFiles(ordered);
      const first = ordered[0]?.path ?? "SKILL.md";
      setSelectedPath(first);
      setOpenTabs(ordered.length ? [first] : []);
      setViewMode("edit");
      setRevealLine(null);
      setError(null);

      const targetBenchmarkId = fromBenchmark ?? latestBenchmarkId(list);
      if (targetBenchmarkId) {
        try {
          const benchmark = await api.getBenchmark(targetBenchmarkId);
          if (benchmark.status === "completed") {
            setRetestBenchmarkId(benchmark.benchmark_id);
            try {
              const payload = await api.getBenchmarkDiagnosis(benchmark.benchmark_id);
              setDiagnosis(normalizeDiagnosis(payload, benchmark));
            } catch {
              setDiagnosis(normalizeDiagnosis(null, benchmark));
            }
            try {
              const issueList = await api.listIssues(benchmark.benchmark_id);
              setIssues(Array.isArray(issueList.items) ? issueList.items : []);
            } catch {
              // 问题清单接口不可用时仍可基于 L1 归因改写。
            }
          }
        } catch {
          // 诊断上下文加载失败不阻塞改写，仍可保存快照。
        }
      }
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setLoading(false);
    }
  }, [assetId, fromBenchmark]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const baseFiles = useMemo(
    () => baseSnapshot?.content?.files ?? [],
    [baseSnapshot],
  );
  const statusMap = useMemo(
    () => changeStatusMap(baseFiles, files),
    [baseFiles, files],
  );
  const modifiedPaths = useMemo(() => Object.keys(statusMap).sort(), [statusMap]);
  const dirty = modifiedPaths.length > 0;
  const currentFile = files.find((file) => file.path === selectedPath);
  const baseFile = baseFiles.find((file) => file.path === selectedPath);
  const editorPath = currentFile?.path ?? baseFile?.path ?? selectedPath;
  const failedModels = useMemo(
    () =>
      (diagnosis?.perModel ?? []).filter(
        (model) => model.passRate !== null && model.passRate < 1,
      ),
    [diagnosis],
  );
  const sortedIssues = useMemo(() => sortIssues(issues), [issues]);
  const openIssues = useMemo(
    () => sortedIssues.filter((issue) => issue.status === "open"),
    [sortedIssues],
  );
  const statusIssueLabel = useMemo(() => openIssueSummary(issues), [issues]);

  async function handleToggleIssue(issue: BenchmarkIssue) {
    if (!retestBenchmarkId) return;
    const nextStatus = issue.status === "resolved" ? "open" : "resolved";
    setIssueBusyId(issue.id);
    try {
      const updated = await api.updateIssue(retestBenchmarkId, issue.id, {
        status: nextStatus,
      });
      setIssues((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      toast.show(
        nextStatus === "resolved"
          ? `已标记处理完成：${issue.title}`
          : `已重新打开：${issue.title}`,
      );
    } catch (cause) {
      toast.show(readableError(cause), "error");
    } finally {
      setIssueBusyId(null);
    }
  }

  const changeEntries = useMemo(
    () =>
      (Object.keys(statusMap) as string[])
        .sort((left, right) => {
          if (left === "SKILL.md") return -1;
          if (right === "SKILL.md") return 1;
          return left.localeCompare(right);
        })
        .map((path) => ({ path, status: statusMap[path] })),
    [statusMap],
  );

  const searchHits = useMemo<SearchHit[]>(() => {
    const raw = searchQuery.trim();
    if (!raw) return [];
    const needle = raw.toLowerCase();
    const hits: SearchHit[] = [];
    for (const file of files) {
      if (file.encoding === "base64" || typeof file.content !== "string") continue;
      const lines = file.content.replace(/\r\n/g, "\n").split("\n");
      for (let index = 0; index < lines.length; index += 1) {
        const source = lines[index];
        const matchAt = source.toLowerCase().indexOf(needle);
        if (matchAt < 0) continue;
        hits.push({
          path: file.path,
          line: index + 1,
          before: source.slice(Math.max(0, matchAt - 26), matchAt),
          match: source.slice(matchAt, matchAt + raw.length),
          after: source.slice(matchAt + raw.length, matchAt + raw.length + 58),
        });
        if (hits.length >= 200) return hits;
      }
    }
    return hits;
  }, [files, searchQuery]);

  function openFile(path: string, nextMode?: EditorMode) {
    if (!path) return;
    setSelectedPath(path);
    setOpenTabs((current) =>
      current.includes(path) ? current : [...current, path],
    );
    if (nextMode) {
      setViewMode(nextMode);
    } else if (viewMode === "preview" && !isMarkdownPath(path)) {
      setViewMode("edit");
    }
  }

  function closeTab(path: string) {
    setOpenTabs((current) => {
      const index = current.indexOf(path);
      const next = current.filter((item) => item !== path);
      if (path === selectedPath) {
        const fallback = next[Math.max(0, index - 1)] ?? next[0] ?? "";
        setSelectedPath(fallback);
      }
      return next;
    });
  }

  function toggleActivity(next: ActivityView) {
    if (activity === next && sidebarOpen) {
      setSidebarOpen(false);
      return;
    }
    setActivity(next);
    setSidebarOpen(true);
  }

  function updateContent(value: string) {
    if (!currentFile) return;
    setFiles((current) =>
      current.map((file) =>
        file.path === currentFile.path ? { ...file, content: value } : file,
      ),
    );
  }

  function handleAddFile(path: string) {
    setFiles((current) => [...current, { path, content: "" }]);
    openFile(path, "edit");
    toast.show(`已新建 ${path}，保存快照后生效`);
  }

  function handleDeleteFile(path: string) {
    const next = files.filter((file) => file.path !== path);
    setFiles(next);
    setOpenTabs((current) => current.filter((item) => item !== path));
    if (path === selectedPath) setSelectedPath(next[0]?.path ?? "");
    toast.show(`已标记删除 ${path}，保存快照后生效`);
  }

  function insertTodo(text: string) {
    const target =
      (currentFile && currentFile.encoding !== "base64" ? currentFile : null) ??
      files.find((file) => file.path === "SKILL.md" && file.encoding !== "base64") ??
      files.find((file) => file.encoding !== "base64");
    if (!target) {
      toast.show("当前快照没有可插入注释的文本文件", "error");
      return;
    }
    const snippet = todoSnippet(target.path, text);
    setFiles((current) =>
      current.map((file) =>
        file.path === target.path
          ? { ...file, content: `${file.content ?? ""}${snippet}` }
          : file,
      ),
    );
    if (viewMode === "preview") setViewMode("edit");
    openFile(target.path);
    toast.show(`已在 ${target.path} 末尾插入待办注释`);
  }

  function revealHit(hit: SearchHit) {
    openFile(hit.path, "edit");
    setRevealLine({ line: hit.line, nonce: Date.now() });
  }

  function startResize(
    side: "sidebar" | "aux",
    event: { clientX: number; preventDefault: () => void },
  ) {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = side === "sidebar" ? sidebarWidth : auxWidth;
    const onMove = (moveEvent: PointerEvent) => {
      const delta = moveEvent.clientX - startX;
      if (side === "sidebar") {
        setSidebarWidth(clamp(startWidth + delta, 180, 440));
      } else {
        setAuxWidth(clamp(startWidth - delta, 240, 520));
      }
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  async function handleSave(scope: "none" | "failed_only" | "all") {
    if (!baseSnapshot) return;
    if (scope !== "none" && !retestBenchmarkId) {
      toast.show("该 Skill 还没有已完成的评测，无法复测；请先在工作台发起稳定性评测", "error");
      return;
    }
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
            ? "改写后仅复测失败模型"
            : scope === "all"
              ? "改写后全矩阵复测"
              : "手动保存新快照"),
      });

      if (scope === "none") {
        toast.show(`已保存不可变快照 ${shortHash(created.snapshot_hash)}`);
        await loadData();
        return;
      }

      const retest = await api.retestBenchmark(retestBenchmarkId as string, {
        snapshot_hash: created.snapshot_hash,
        scope,
        async_mode: true,
      });
      toast.show(
        `已保存 ${shortHash(created.snapshot_hash)}，正在${
          scope === "failed_only" ? "仅复测失败模型" : "全矩阵复测"
        }（${retest.benchmark_id}）`,
      );
      navigate(`/benchmarks/${retest.benchmark_id}`);
    } catch (cause) {
      toast.show(readableError(cause), "error");
    } finally {
      setBusy(null);
    }
  }

  if (loading) {
    return <LoadingState label="正在读取快照文件树…" />;
  }

  if (error || !baseSnapshot) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 16, padding: 24 }}>
        <ErrorState
          message={error ?? "快照加载失败"}
          onRetry={() => {
            void loadData();
          }}
        />
        <div className="card">
          <Link className="btn" to="/">
            返回工作台
          </Link>
        </div>
      </div>
    );
  }

  const currentVersionNumber = snapshots.length;
  const nextVersionNumber = currentVersionNumber + 1;
  const fromVersion = versionLabel(currentVersionNumber - 1);
  const toVersion = versionLabel(nextVersionNumber - 1);
  const assetName = asset?.name ?? baseSnapshot.asset_id;
  const breadcrumb = ["assets", ...(editorPath ? editorPath.split("/") : [])];
  const previewDisabled = !isMarkdownPath(editorPath);

  const activityBadge = (view: ActivityView): number => {
    if (view === "changes") return modifiedPaths.length;
    return 0;
  };

  return (
    <div className="wb" data-testid="skill-ide">
      {/* ① 顶部极简命令条 */}
      <div className="wb-commandbar">
        <div className="wb-command-left">
          <Link className="wb-icon-btn" to="/" aria-label="返回工作台" title="返回工作台">
            <Glyph name="home" />
          </Link>
          {retestBenchmarkId ? (
            <Link
              className="wb-icon-btn"
              to={`/benchmarks/${retestBenchmarkId}`}
              aria-label="返回评测矩阵"
              title="查看上次评测矩阵"
            >
              <Glyph name="matrix" />
            </Link>
          ) : null}
          <span className="wb-cmd-divider" aria-hidden="true" />
          <span className="wb-cmd-asset" title={assetName}>
            {assetName}
          </span>
          <span className="wb-cmd-version">
            {fromVersion} <span aria-hidden="true">→</span> {toVersion}
          </span>
          <span className="wb-cmd-hash mono" title={baseSnapshot.snapshot_hash}>
            {shortHash(baseSnapshot.snapshot_hash)}
          </span>
        </div>

        <div className="wb-command-right">
          <button
            type="button"
            className="wb-cmd-pill"
            title="打开源代码变更面板"
            aria-label="查看未保存修改"
            onClick={() => {
              setActivity("changes");
              setSidebarOpen(true);
            }}
          >
            <span className={`wb-cmd-dot${dirty ? " wb-cmd-dot-on" : ""}`} aria-hidden="true" />
            已修改 {modifiedPaths.length}
          </button>
          <button
            type="button"
            className="wb-icon-btn"
            title="保存新快照（⌘S）"
            aria-label="保存快照"
            disabled={busy !== null}
            onClick={() => void handleSave("none")}
          >
            <Glyph name="save" />
          </button>
          <button
            type="button"
            className="wb-icon-btn"
            title="保存并仅复测失败模型"
            aria-label="仅复测失败模型"
            disabled={busy !== null || !retestBenchmarkId}
            onClick={() => void handleSave("failed_only")}
          >
            <Glyph name="play" />
          </button>
          <button
            type="button"
            className="wb-icon-btn wb-icon-btn-accent"
            title="保存并全矩阵复测"
            aria-label="全矩阵复测"
            disabled={busy !== null || !retestBenchmarkId}
            onClick={() => void handleSave("all")}
          >
            <Glyph name="matrix" />
          </button>
          <span className="wb-cmd-divider" aria-hidden="true" />
          <button
            type="button"
            className={`wb-icon-btn${auxOpen ? " wb-icon-btn-on" : ""}`}
            title={auxOpen ? "收起问题与发版辅助栏" : "展开问题与发版辅助栏"}
            aria-label={auxOpen ? "收起问题辅助栏" : "展开问题辅助栏"}
            onClick={() => setAuxOpen((value) => !value)}
          >
            <Glyph name="panel" />
          </button>
        </div>
      </div>

      {/* ②③④⑤ 主体五区 */}
      <div className="wb-body">
        <nav className="wb-activitybar" aria-label="IDE 活动栏" data-testid="activity-bar">
          {ACTIVITY_ITEMS.map((item) => {
            const active = activity === item.id && sidebarOpen;
            const badge = activityBadge(item.id);
            return (
              <button
                key={item.id}
                type="button"
                className={`wb-activity-btn${active ? " wb-activity-btn-active" : ""}`}
                aria-label={item.label}
                title={item.title}
                aria-pressed={active}
                data-testid={`activity-${item.id}`}
                onClick={() => toggleActivity(item.id)}
              >
                <Glyph name={item.icon} size={18} />
                {badge > 0 ? (
                  <span className="wb-activity-badge" aria-hidden="true">
                    {badge > 9 ? "9+" : badge}
                  </span>
                ) : null}
              </button>
            );
          })}
        </nav>

        {sidebarOpen ? (
          <>
            <aside
              className="wb-sidebar"
              style={{ width: sidebarWidth }}
              data-testid="ide-sidebar"
            >
              {activity === "explorer" ? (
                <>
                  <div className="wb-panel-head">
                    <span className="wb-panel-title">资源管理器</span>
                    <span className="wb-panel-actions">
                      <button
                        type="button"
                        className="wb-panel-btn"
                        title="新建文件"
                        aria-label="新建文件"
                        onClick={() => treeRef.current?.beginAdd()}
                      >
                        <Glyph name="plus" size={14} />
                      </button>
                      <button
                        type="button"
                        className="wb-panel-btn"
                        title="全部折叠/展开"
                        aria-label="全部折叠/展开"
                        onClick={() => treeRef.current?.toggleAll()}
                      >
                        <Glyph name="fold" size={14} />
                      </button>
                    </span>
                  </div>
                  <div className="wb-panel-sub">
                    {assetName} · {fromVersion}
                  </div>
                  <div className="wb-sidebar-scroll">
                    <FileTree
                      ref={treeRef}
                      files={files}
                      selectedPath={selectedPath}
                      modifiedPaths={modifiedPaths}
                      statusMap={statusMap}
                      onSelect={(path) => openFile(path)}
                      onAddFile={handleAddFile}
                      onDeleteFile={handleDeleteFile}
                      showSearch={false}
                      showAddFooter={false}
                      emptyHint="快照中没有文件，请新建 SKILL.md。"
                    />
                  </div>
                </>
              ) : null}

              {activity === "search" ? (
                <div className="wb-panel-vertical" data-testid="global-search">
                  <div className="wb-panel-head">
                    <span className="wb-panel-title">搜索</span>
                    {searchQuery ? (
                      <span className="wb-panel-count">{searchHits.length}</span>
                    ) : null}
                  </div>
                  <div className="wb-search-box">
                    <input
                      className="wb-search-input"
                      value={searchQuery}
                      onChange={(event) => setSearchQuery(event.target.value)}
                      placeholder="跨全部快照文件搜索…"
                      aria-label="跨快照全文搜索"
                    />
                  </div>
                  <div className="wb-sidebar-scroll" data-testid="search-results">
                    {!searchQuery.trim() ? (
                      <div className="wb-panel-hint">
                        输入关键词，即时检索全部快照文件内容；点击结果直接打开对应行。
                      </div>
                    ) : searchHits.length === 0 ? (
                      <div className="wb-panel-hint">没有匹配「{searchQuery.trim()}」的内容。</div>
                    ) : (
                      searchHits.map((hit) => (
                        <button
                          key={`${hit.path}:${hit.line}`}
                          type="button"
                          className="wb-search-hit"
                          onClick={() => revealHit(hit)}
                          aria-label={`打开 ${hit.path} 第 ${hit.line} 行`}
                        >
                          <span className="wb-search-hit-head">
                            <span className="wb-search-hit-file" title={hit.path}>
                              {hit.path}
                            </span>
                            <span className="wb-search-hit-line">L{hit.line}</span>
                          </span>
                          <span className="wb-search-hit-snippet">
                            {hit.before}
                            <mark>{hit.match}</mark>
                            {hit.after}
                          </span>
                        </button>
                      ))
                    )}
                  </div>
                </div>
              ) : null}

              {activity === "changes" ? (
                <div className="wb-panel-vertical" data-testid="changes-panel">
                  <div className="wb-panel-head">
                    <span className="wb-panel-title">源代码变更</span>
                    <span className="wb-panel-count">{changeEntries.length}</span>
                  </div>
                  <div className="wb-sidebar-scroll">
                    {changeEntries.length === 0 ? (
                      <div className="wb-panel-hint">
                        当前与基准快照一致。编辑或新建文件后，这里会列出 M / A / D 变更。
                      </div>
                    ) : (
                      changeEntries.map((entry) => (
                        <button
                          key={`change-${entry.path}`}
                          type="button"
                          className="wb-change-row"
                          title={`${STATUS_LABEL[entry.status]} · ${entry.path}`}
                          aria-label={`打开 Diff ${entry.path}`}
                          onClick={() => openFile(entry.path, "diff")}
                        >
                          <span
                            className={`wb-status-letter wb-status-${entry.status}`}
                            aria-hidden="true"
                          >
                            {entry.status}
                          </span>
                          <span className="wb-change-path">{entry.path}</span>
                          <span className="wb-change-stat">
                            {entry.status === "A" ? "+" : entry.status === "D" ? "−" : "±"}
                          </span>
                        </button>
                      ))
                    )}
                  </div>
                </div>
              ) : null}
            </aside>
            <div
              className="wb-resizer"
              role="separator"
              aria-orientation="vertical"
              aria-label="调整侧栏宽度"
              title="拖拽调整侧栏宽度"
              onPointerDown={(event) => startResize("sidebar", event)}
            />
          </>
        ) : null}

        <section className="wb-main">
          <div className="wb-tabs" data-testid="editor-tabs">
            <div className="wb-tablist" role="tablist" aria-label="已打开文件">
              {openTabs.length === 0 ? (
                <span className="wb-tab-empty">未打开文件</span>
              ) : (
                openTabs.map((path) => {
                  const active = path === selectedPath;
                  const status = statusMap[path];
                  return (
                    <div
                      key={`tab-${path}`}
                      role="tab"
                      tabIndex={0}
                      aria-selected={active}
                      aria-label={path}
                      className={`wb-tab${active ? " wb-tab-active" : ""}`}
                      title={path}
                      onClick={() => openFile(path)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          openFile(path);
                        }
                      }}
                    >
                      <FileTypeGlyph
                        path={path}
                        encoding={
                          files.find((file) => file.path === path)?.encoding ??
                          baseFiles.find((file) => file.path === path)?.encoding
                        }
                      />
                      <span className="wb-tab-name">{baseName(path)}</span>
                      <span className={`wb-tab-dot wb-tab-dot-${status ? "dirty" : "clean"}`} aria-hidden="true">
                        {status ? "●" : ""}
                      </span>
                      <button
                        type="button"
                        className="wb-tab-close"
                        aria-label={`关闭 ${path}`}
                        title={`关闭 ${path}`}
                        onClick={(event) => {
                          event.stopPropagation();
                          closeTab(path);
                        }}
                      >
                        <Glyph name="close" size={11} />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
            <div className="wb-view-switch" role="tablist" aria-label="编辑器视图">
              {VIEW_MODES.map((item) => {
                const disabled = item.mode === "preview" && previewDisabled;
                return (
                  <button
                    key={item.mode}
                    type="button"
                    role="tab"
                    aria-selected={viewMode === item.mode}
                    aria-label={item.mode === "edit" ? "编辑源码" : item.label}
                    disabled={disabled}
                    title={item.title}
                    className={`wb-view-btn${viewMode === item.mode ? " wb-view-btn-active" : ""}`}
                    onClick={() => setViewMode(item.mode)}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="wb-breadcrumb" aria-label="当前文件路径">
            {breadcrumb.map((segment, index) => (
              <span key={`${segment}-${index}`} className="wb-breadcrumb-item">
                {index > 0 ? (
                  <span className="wb-breadcrumb-sep" aria-hidden="true">
                    ›
                  </span>
                ) : null}
                <span
                  className={
                    index === breadcrumb.length - 1
                      ? "wb-breadcrumb-seg wb-breadcrumb-current"
                      : "wb-breadcrumb-seg"
                  }
                >
                  {segment}
                </span>
              </span>
            ))}
          </div>

          <div className="wb-editor">
            {editorPath ? (
              <SkillCodeEditor
                key={editorPath}
                path={editorPath}
                value={currentFile?.content ?? ""}
                baseValue={baseFile?.content ?? ""}
                encoding={currentFile?.encoding ?? baseFile?.encoding}
                onChange={updateContent}
                onSaveShortcut={() => void handleSave("none")}
                readOnly={!currentFile}
                fillContainer
                hideHeader
                viewMode={viewMode}
                onViewModeChange={setViewMode}
                onCursorChange={setCursor}
                revealLine={revealLine}
              />
            ) : (
              <div className="wb-editor-empty" data-testid="editor-empty">
                <p>没有打开的文件</p>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setActivity("explorer");
                    setSidebarOpen(true);
                  }}
                >
                  打开资源管理器
                </button>
              </div>
            )}
          </div>
        </section>

        {auxOpen ? (
          <>
            <div
              className="wb-resizer"
              role="separator"
              aria-orientation="vertical"
              aria-label="调整问题辅助栏宽度"
              title="拖拽调整辅助栏宽度"
              onPointerDown={(event) => startResize("aux", event)}
            />
            <aside
              className="wb-aux"
              style={{ width: auxWidth }}
              data-testid="aux-panel"
              aria-label="问题与发版"
            >
              <div className="wb-aux-head">
                <span className="wb-panel-title">问题与发版</span>
                <button
                  type="button"
                  className="wb-panel-btn"
                  title="收起辅助栏"
                  aria-label="收起问题辅助栏"
                  onClick={() => setAuxOpen(false)}
                >
                  <Glyph name="close" size={13} />
                </button>
              </div>

              <div className="wb-aux-scroll">
                <div className="wb-issue-group">
                  <div className="wb-issue-title">
                    失败模型
                    <span className="wb-issue-count">{failedModels.length}</span>
                  </div>
                  {retestBenchmarkId ? (
                    <div className="wb-issue-meta">
                      来自评测{" "}
                      <span className="mono">{shortHash(retestBenchmarkId, 8)}</span>
                    </div>
                  ) : (
                    <div className="wb-panel-hint">等待首次稳定性评测结果。</div>
                  )}
                  {failedModels.map((model) => (
                    <div className="wb-issue" key={`${model.agent}-${model.model}`}>
                      <div className="wb-issue-head">
                        <span className="mono wb-issue-model" title={model.model}>
                          {model.model}
                        </span>
                        <Badge tone={passTone(model.passRate)}>
                          {model.passed}/{model.capability} 通过
                        </Badge>
                      </div>
                      {model.failedGates.length ? (
                        <div className="wb-issue-gates">
                          {model.failedGates.map((gate) => (
                            <span key={gate} className="wb-gate-chip">
                              {gate}
                            </span>
                          ))}
                        </div>
                      ) : null}
                      <div className="wb-issue-actions">
                        <button
                          type="button"
                          className="wb-link-btn"
                          onClick={() =>
                            insertTodo(
                              `${model.model} 未稳定通过：${
                                model.failedGates.join("、") || "硬门禁"
                              }`,
                            )
                          }
                        >
                          插入待办注释
                        </button>
                        {retestBenchmarkId ? (
                          <Link
                            className="wb-link-btn"
                            to={`/benchmarks/${retestBenchmarkId}`}
                          >
                            查看评测矩阵
                          </Link>
                        ) : null}
                      </div>
                    </div>
                  ))}
                </div>

                {sortedIssues.length ? (
                  <div className="wb-issue-group" data-testid="editor-issues-list">
                    <div className="wb-issue-title">
                      已登记问题（P0 → P1 → P2）
                      <span className="wb-issue-count">
                        {openIssues.length}/{sortedIssues.length}
                      </span>
                    </div>
                    {sortedIssues.map((issue) => {
                      const resolved = issue.status === "resolved";
                      return (
                        <div
                          className={`wb-issue${resolved ? " wb-issue-resolved" : ""}`}
                          key={`issue-${issue.id}`}
                        >
                          <div className="wb-issue-head">
                            <IssueSeverityBadge severity={issue.severity} />
                            {issue.model ? (
                              <span className="mono wb-issue-model" title={issue.model}>
                                {issue.model}
                              </span>
                            ) : null}
                            {issue.artifact_path ? (
                              <span className="mono" style={{ fontSize: 11, color: "var(--text-dim)" }}>
                                {issue.artifact_path}
                              </span>
                            ) : null}
                          </div>
                          <p
                            className="wb-issue-text"
                            style={resolved ? { textDecoration: "line-through", opacity: 0.65 } : undefined}
                          >
                            {issue.title}
                            {issue.detail ? ` — ${issue.detail}` : ""}
                          </p>
                          <div className="wb-issue-actions">
                            <button
                              type="button"
                              className="wb-link-btn"
                              disabled={issueBusyId === issue.id}
                              onClick={() => void handleToggleIssue(issue)}
                            >
                              {resolved ? "重新打开" : "✓ 标记已处理"}
                            </button>
                            <button
                              type="button"
                              className="wb-link-btn"
                              onClick={() => {
                                if (!currentFile) return;
                                updateContent(
                                  `${currentFile.content ?? ""}${issueTodoSnippet(currentFile.path, issue)}`,
                                );
                                toast.show(`已插入 [${issue.severity}] 待办注释`);
                              }}
                            >
                              插入待办注释
                            </button>
                            <Link
                              className="wb-link-btn"
                              to={`/benchmarks/${issue.benchmark_id}`}
                            >
                              查看评测矩阵
                            </Link>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : null}

                <div className="wb-issue-group">
                  <div className="wb-issue-title">
                    L1 归因建议
                    <span className="wb-issue-count">
                      {diagnosis?.attributions.length ?? 0}
                    </span>
                  </div>
                  {!diagnosis ? (
                    <div className="wb-panel-hint">
                      还没有可用的评测归因。先在工作台发起一次多模型稳定性评测，失败模型与改写建议会自动出现在这里。
                    </div>
                  ) : diagnosis.attributions.length === 0 ? (
                    <div className="wb-panel-hint">L1 未检测到能力性失败，无需改写。</div>
                  ) : (
                    diagnosis.attributions.slice(0, 4).map((attribution) => (
                      <div className="wb-issue" key={attribution.id}>
                        <div className="wb-issue-head">
                          <strong className="wb-issue-title-text">
                            {attribution.title}
                          </strong>
                          <Badge
                            tone={
                              attribution.severity === "high"
                                ? "red"
                                : attribution.severity === "medium"
                                  ? "amber"
                                  : "blue"
                            }
                          >
                            {attribution.severity === "high"
                              ? "必修"
                              : attribution.severity === "medium"
                                ? "建议"
                                : "可选"}
                          </Badge>
                        </div>
                        <p className="wb-issue-text">{attribution.suggestion}</p>
                        {attribution.acceptance ? (
                          <div className="wb-issue-signal">
                            验收信号：{attribution.acceptance}
                          </div>
                        ) : null}
                        <div className="wb-issue-actions">
                          <button
                            type="button"
                            className="wb-link-btn"
                            onClick={() =>
                              insertTodo(`${attribution.title}：${attribution.suggestion}`)
                            }
                          >
                            插入待办注释
                          </button>
                          {retestBenchmarkId ? (
                            <Link
                              className="wb-link-btn"
                              to={`/benchmarks/${retestBenchmarkId}`}
                            >
                              查看评测矩阵
                            </Link>
                          ) : null}
                        </div>
                      </div>
                    ))
                  )}
                </div>

                {!retestBenchmarkId ? (
                  <div className="wb-panel-hint">
                    L1 全部通过但如需回归验证，请回到工作台发起一次评测后再保存并复测。
                  </div>
                ) : null}
              </div>

              <div className="wb-aux-footer">
                <label className="wb-note-label" htmlFor="snapshot-note">
                  快照说明（note）
                </label>
                <input
                  id="snapshot-note"
                  className="wb-note-input"
                  value={note}
                  onChange={(event) => setNote(event.target.value)}
                  placeholder="例如：精简指令 + 把 check_layout.py 校验改为强制 Step 3"
                />
                <div className="wb-aux-actions">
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
                    disabled={busy !== null || !retestBenchmarkId}
                  >
                    {busy === "failed_only" ? "正在保存并复测…" : "保存并仅复测失败模型"}
                  </button>
                  <button
                    className="btn btn-sm btn-primary"
                    type="button"
                    onClick={() => void handleSave("all")}
                    disabled={busy !== null || !retestBenchmarkId}
                  >
                    {busy === "all" ? "正在保存并复测…" : "保存并全矩阵复测"}
                  </button>
                </div>
                <div className="wb-aux-hint">
                  {dirty ? `${modifiedPaths.length} 个文件已修改` : "尚未修改任何文件"}
                  {!retestBenchmarkId ? " · 还没有可复测的已完成评测" : ""}
                </div>
              </div>
            </aside>
          </>
        ) : null}
      </div>

      {/* ⑥ 底部状态栏 */}
      <footer className="wb-statusbar" data-testid="editor-statusbar">
        <div className="wb-status-left">
          <span className="wb-status-item" title="版本演进">
            <Glyph name="branch" size={12} />
            {fromVersion} → {toVersion}
          </span>
          <span className="wb-status-item mono" title={baseSnapshot.snapshot_hash}>
            {shortHash(baseSnapshot.snapshot_hash)}
          </span>
          <button
            type="button"
            className="wb-status-item wb-status-btn"
            title="打开源代码变更面板"
            onClick={() => {
              setActivity("changes");
              setSidebarOpen(true);
            }}
          >
            {modifiedPaths.length} 个修改
          </button>
          <button
            type="button"
            className="wb-status-item wb-status-btn"
            title={auxOpen ? "收起问题辅助栏" : "展开问题辅助栏"}
            onClick={() => setAuxOpen((value) => !value)}
          >
            {statusIssueLabel}
          </button>
        </div>
        <div className="wb-status-right">
          <span className="wb-status-item">
            Ln {cursor.line}, Col {cursor.col}
          </span>
          <span className="wb-status-item">{cursor.lines} 行</span>
          <span className="wb-status-item">{languageLabel(editorPath)}</span>
          <span className="wb-status-item">UTF-8</span>
          <span className="wb-status-item">LF</span>
          <span className="wb-status-item">Spaces: 2</span>
          <span className="wb-status-item">⌘S 保存</span>
        </div>
      </footer>

      {toast.node}
    </div>
  );
}