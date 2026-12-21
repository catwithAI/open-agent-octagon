import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import type { SnapshotFile } from "../api/types";
import type { FileChangeStatus } from "../lib/diff";

interface FileTreeNode {
  type: "dir" | "file";
  name: string;
  path: string;
  children?: FileTreeNode[];
  file?: SnapshotFile;
}

const PINNED_PATH = "SKILL.md";

const TYPE_LABELS: Record<string, string> = {
  md: "MD",
  markdown: "MD",
  py: "PY",
  json: "JSON",
  yaml: "YAML",
  yml: "YAML",
  js: "JS",
  jsx: "JSX",
  ts: "TS",
  tsx: "TSX",
  html: "HTML",
  htm: "HTML",
  css: "CSS",
  txt: "TXT",
  csv: "CSV",
  sh: "SH",
  toml: "TOML",
  xml: "XML",
};

function extensionOf(path: string): string {
  const name = path.split("/").pop() ?? path;
  const dot = name.lastIndexOf(".");
  if (dot < 0 || dot === name.length - 1) return "";
  return name.slice(dot + 1).toLowerCase();
}

export function fileTypeLabel(path: string): string {
  const ext = extensionOf(path);
  if (!ext) return "FILE";
  return TYPE_LABELS[ext] ?? ext.toUpperCase();
}

type FileKind =
  | "md"
  | "py"
  | "json"
  | "yaml"
  | "xml"
  | "js"
  | "html"
  | "css"
  | "text"
  | "binary"
  | "other";

function fileKind(path: string, encoding?: string): FileKind {
  if (encoding === "base64") return "binary";
  switch (extensionOf(path)) {
    case "md":
    case "markdown":
    case "mdx":
      return "md";
    case "py":
    case "pyi":
      return "py";
    case "json":
      return "json";
    case "yaml":
    case "yml":
      return "yaml";
    case "xml":
    case "xsd":
    case "xsl":
      return "xml";
    case "js":
    case "jsx":
    case "ts":
    case "tsx":
    case "mjs":
    case "cjs":
      return "js";
    case "html":
    case "htm":
      return "html";
    case "css":
    case "scss":
    case "less":
      return "css";
    case "txt":
    case "log":
    case "csv":
    case "sh":
    case "toml":
    case "ini":
      return "text";
    default:
      return extensionOf(path) ? "other" : "text";
  }
}

function buildTree(files: SnapshotFile[]): FileTreeNode[] {
  const root: FileTreeNode[] = [];
  const directories = new Map<string, FileTreeNode>();

  const ensureDirectory = (segments: string[]): FileTreeNode[] => {
    let current = root;
    let prefix = "";
    for (const segment of segments) {
      prefix = prefix ? `${prefix}/${segment}` : segment;
      let node = directories.get(prefix);
      if (!node) {
        node = { type: "dir", name: segment, path: prefix, children: [] };
        directories.set(prefix, node);
        current.push(node);
      }
      current = node.children ?? [];
    }
    return current;
  };

  for (const file of files) {
    if (!file || typeof file.path !== "string" || file.path === PINNED_PATH) continue;
    const segments = file.path.split("/").filter(Boolean);
    if (segments.length === 0) continue;
    const name = segments.pop() as string;
    const siblings = ensureDirectory(segments);
    siblings.push({ type: "file", name, path: file.path, file });
  }

  const sortNodes = (nodes: FileTreeNode[]): FileTreeNode[] => {
    nodes.sort((left, right) => {
      if (left.type !== right.type) return left.type === "dir" ? -1 : 1;
      return left.name.localeCompare(right.name);
    });
    for (const node of nodes) {
      if (node.children) sortNodes(node.children);
    }
    return nodes;
  };

  return sortNodes(root);
}

function collectFiles(nodes: FileTreeNode[]): SnapshotFile[] {
  const files: SnapshotFile[] = [];
  for (const node of nodes) {
    if (node.type === "file" && node.file) files.push(node.file);
    if (node.children) files.push(...collectFiles(node.children));
  }
  return files;
}

function collectDirectoryPaths(nodes: FileTreeNode[]): string[] {
  const paths: string[] = [];
  for (const node of nodes) {
    if (node.type === "dir") {
      paths.push(node.path);
      if (node.children) paths.push(...collectDirectoryPaths(node.children));
    }
  }
  return paths;
}

/** 极简文件类型图标：文档轮廓 + 按扩展名着色的矢量线条。 */
export function FileTypeGlyph({
  path,
  encoding,
}: {
  path: string;
  encoding?: string;
}) {
  return (
    <span
      className={`ftb-glyph ftb-glyph-${fileKind(path, encoding)}`}
      aria-hidden="true"
    >
      <svg viewBox="0 0 16 16" width="13" height="13" focusable="false">
        <path d="M4 1.6h5.2L12.8 5v9.4H4z" fill="none" stroke="currentColor" strokeWidth="1.15" />
        <path d="M9.2 1.7V5h3.5" fill="none" stroke="currentColor" strokeWidth="1.15" />
      </svg>
    </span>
  );
}

function StatusLetter({ status }: { status?: FileChangeStatus }) {
  if (!status) return null;
  return (
    <span className={`ftb-status ftb-status-${status}`} aria-hidden="true">
      {status}
    </span>
  );
}

function FileRow({
  file,
  depth,
  active,
  status,
  onSelect,
  onDeleteFile,
}: {
  file: SnapshotFile;
  depth: number;
  active: boolean;
  status?: FileChangeStatus;
  onSelect: (path: string) => void;
  onDeleteFile?: (path: string) => void;
}) {
  const name = file.path.split("/").pop() ?? file.path;
  return (
    <div
      className={`ftb-row${active ? " ftb-row-active" : ""}`}
      style={{ paddingLeft: 6 + depth * 12 }}
    >
      {depth > 0 ? (
        <span
          className="ftb-indent"
          style={{ left: 6, width: depth * 12 }}
          aria-hidden="true"
        />
      ) : null}
      <button
        type="button"
        className="ftb-item"
        title={file.path}
        onClick={() => onSelect(file.path)}
      >
        <FileTypeGlyph path={file.path} encoding={file.encoding} />
        <span className="ftb-name">{name}</span>
        <span className="ftb-meta">
          <StatusLetter status={status} />
        </span>
      </button>
      {onDeleteFile && file.path !== PINNED_PATH ? (
        <button
          className="ftb-delete"
          type="button"
          title={`删除 ${file.path}`}
          aria-label={`删除文件 ${file.path}`}
          onClick={() => onDeleteFile(file.path)}
        >
          ×
        </button>
      ) : null}
    </div>
  );
}

function DirectoryRows({
  nodes,
  depth,
  collapsed,
  toggle,
  selectedPath,
  statusMap,
  onSelect,
  onDeleteFile,
}: {
  nodes: FileTreeNode[];
  depth: number;
  collapsed: Set<string>;
  toggle: (path: string) => void;
  selectedPath: string;
  statusMap: Record<string, FileChangeStatus>;
  onSelect: (path: string) => void;
  onDeleteFile?: (path: string) => void;
}) {
  return (
    <>
      {nodes.map((node) => {
        if (node.type === "dir") {
          const isCollapsed = collapsed.has(node.path);
          return (
            <div key={`dir-${node.path}`}>
              <div className="ftb-row ftb-row-dir" style={{ paddingLeft: 6 + depth * 12 }}>
                {depth > 0 ? (
                  <span
                    className="ftb-indent"
                    style={{ left: 6, width: depth * 12 }}
                    aria-hidden="true"
                  />
                ) : null}
                <button
                  type="button"
                  className="ftb-dir"
                  aria-expanded={!isCollapsed}
                  onClick={() => toggle(node.path)}
                >
                  <span className="ftb-caret" aria-hidden="true">
                    {isCollapsed ? "▸" : "▾"}
                  </span>
                  <span className="ftb-dir-name">{node.name}/</span>
                  <span className="ftb-dir-count">
                    {collectFiles(node.children ?? []).length}
                  </span>
                </button>
              </div>
              {isCollapsed ? null : (
                <DirectoryRows
                  nodes={node.children ?? []}
                  depth={depth + 1}
                  collapsed={collapsed}
                  toggle={toggle}
                  selectedPath={selectedPath}
                  statusMap={statusMap}
                  onSelect={onSelect}
                  onDeleteFile={onDeleteFile}
                />
              )}
            </div>
          );
        }
        return (
          <FileRow
            key={`file-${node.path}`}
            file={node.file ?? { path: node.path, content: "" }}
            depth={depth}
            active={node.path === selectedPath}
            status={statusMap[node.path]}
            onSelect={onSelect}
            onDeleteFile={onDeleteFile}
          />
        );
      })}
    </>
  );
}

export interface FileTreeHandle {
  /** 打开面板头「+」触发的内联新建输入框。 */
  beginAdd: () => void;
  /** 全部折叠 / 全部展开目录。 */
  toggleAll: () => void;
}

export interface FileTreeProps {
  files: SnapshotFile[];
  selectedPath: string;
  modifiedPaths?: string[];
  /** 逐文件变更状态（M / A / D），优先于 modifiedPaths。 */
  statusMap?: Record<string, FileChangeStatus>;
  onSelect: (path: string) => void;
  onAddFile?: (path: string) => void;
  onDeleteFile?: (path: string) => void;
  searchPlaceholder?: string;
  emptyHint?: string;
  /** IDE 模式下由独立 Search 视图接管，可隐藏树内搜索框。 */
  showSearch?: boolean;
  /** 是否显示底部轻量「新建文件」入口（抽屉内使用）。 */
  showAddFooter?: boolean;
}

const FileTree = forwardRef<FileTreeHandle, FileTreeProps>(function FileTree(
  {
    files,
    selectedPath,
    modifiedPaths = [],
    statusMap,
    onSelect,
    onAddFile,
    onDeleteFile,
    searchPlaceholder = "搜索文件名…",
    emptyHint = "快照中还没有文件。",
    showSearch = true,
    showAddFooter = true,
  },
  ref,
) {
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [newFileName, setNewFileName] = useState("");
  const [addError, setAddError] = useState<string | null>(null);
  const addInputRef = useRef<HTMLInputElement | null>(null);

  const tree = useMemo(() => buildTree(files), [files]);
  const directoryPaths = useMemo(() => collectDirectoryPaths(tree), [tree]);
  const pinned = files.find((file) => file.path === PINNED_PATH) ?? null;
  const normalized = query.trim().toLowerCase();
  const searchResults = useMemo(
    () =>
      normalized
        ? files.filter((file) => file.path.toLowerCase().includes(normalized))
        : [],
    [files, normalized],
  );

  const resolvedStatus = useMemo<Record<string, FileChangeStatus>>(() => {
    if (statusMap) return statusMap;
    const fallback: Record<string, FileChangeStatus> = {};
    for (const path of modifiedPaths) fallback[path] = "M";
    return fallback;
  }, [modifiedPaths, statusMap]);

  useEffect(() => {
    if (!adding) return;
    addInputRef.current?.focus();
  }, [adding]);

  useImperativeHandle(
    ref,
    () => ({
      beginAdd: () => {
        if (!onAddFile) return;
        setAdding(true);
        setAddError(null);
      },
      toggleAll: () => {
        setCollapsed((current) =>
          current.size > 0 ? new Set() : new Set(directoryPaths),
        );
      },
    }),
    [directoryPaths, onAddFile],
  );

  function toggle(path: string) {
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function handleAdd() {
    const path = newFileName.trim().replace(/^\/+/, "");
    if (!path) {
      setAddError("请填写新文件路径，例如 scripts/check.py");
      return;
    }
    if (path.includes("..") || path.includes("\\")) {
      setAddError("文件路径不合法：不允许绝对路径或路径穿越");
      return;
    }
    if (files.some((file) => file.path === path)) {
      onSelect(path);
      setNewFileName("");
      setAddError(null);
      setAdding(false);
      return;
    }
    onAddFile?.(path);
    setNewFileName("");
    setAddError(null);
    setAdding(false);
  }

  return (
    <div className="ftb-root" data-testid="file-tree">
      {showSearch ? (
        <div className="ftb-search">
          <input
            className="field-input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={searchPlaceholder}
            aria-label="搜索文件名"
          />
        </div>
      ) : null}

      {adding ? (
        <div className="ftb-add">
          <input
            ref={addInputRef}
            className="field-input ftb-add-input"
            value={newFileName}
            onChange={(event) => setNewFileName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                handleAdd();
              }
              if (event.key === "Escape") {
                setAdding(false);
                setAddError(null);
              }
            }}
            placeholder="scripts/check.py"
            aria-label="新文件路径"
          />
          <button
            className="ftb-add-ok"
            type="button"
            title="确认新建文件"
            aria-label="确认新建文件"
            onClick={handleAdd}
          >
            ↵
          </button>
        </div>
      ) : null}

      <div className="ftb-scroll" role="tree" aria-label="快照文件树">
        {normalized ? (
          searchResults.length ? (
            searchResults.map((file) => (
              <FileRow
                key={`search-${file.path}`}
                file={file}
                depth={0}
                active={file.path === selectedPath}
                status={resolvedStatus[file.path]}
                onSelect={onSelect}
                onDeleteFile={onDeleteFile}
              />
            ))
          ) : (
            <div className="notice">没有匹配「{query.trim()}」的文件。</div>
          )
        ) : files.length === 0 ? (
          <div className="notice">{emptyHint}</div>
        ) : (
          <>
            {pinned ? (
              <FileRow
                file={pinned}
                depth={0}
                active={pinned.path === selectedPath}
                status={resolvedStatus[pinned.path]}
                onSelect={onSelect}
              />
            ) : null}
            <DirectoryRows
              nodes={tree}
              depth={0}
              collapsed={collapsed}
              toggle={toggle}
              selectedPath={selectedPath}
              statusMap={resolvedStatus}
              onSelect={onSelect}
              onDeleteFile={onDeleteFile}
            />
          </>
        )}
      </div>

      {onAddFile && showAddFooter && !adding ? (
        <button
          className="ftb-add-trigger"
          type="button"
          onClick={() => {
            setAdding(true);
            setAddError(null);
          }}
        >
          <span aria-hidden="true">+</span> 新建文件
        </button>
      ) : null}
      {addError ? (
        <div className="ftb-add-error" role="alert">
          {addError}
        </div>
      ) : null}
    </div>
  );
});

export default FileTree;