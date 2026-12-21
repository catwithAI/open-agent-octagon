import { useMemo, useState } from "react";
import type { SnapshotFile } from "../api/types";
import { Badge } from "./Badge";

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

export function fileTypeLabel(path: string): string {
  const name = path.split("/").pop() ?? path;
  const dot = name.lastIndexOf(".");
  if (dot < 0 || dot === name.length - 1) return "FILE";
  return TYPE_LABELS[name.slice(dot + 1).toLowerCase()] ?? name.slice(dot + 1).toUpperCase();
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

export interface FileTreeProps {
  files: SnapshotFile[];
  selectedPath: string;
  modifiedPaths?: string[];
  onSelect: (path: string) => void;
  onAddFile?: (path: string) => void;
  onDeleteFile?: (path: string) => void;
  searchPlaceholder?: string;
  emptyHint?: string;
}

function FileRow({
  file,
  depth,
  active,
  modified,
  onSelect,
  onDeleteFile,
}: {
  file: SnapshotFile;
  depth: number;
  active: boolean;
  modified: boolean;
  onSelect: (path: string) => void;
  onDeleteFile?: (path: string) => void;
}) {
  return (
    <div className="file-row" style={{ paddingLeft: depth * 12 }}>
      <button
        type="button"
        className={`file-item${active ? " file-item-active" : ""}`}
        title={file.path}
        onClick={() => onSelect(file.path)}
      >
        <span className="file-item-name">{file.path.split("/").pop() ?? file.path}</span>
        <span className="file-item-meta">
          {modified ? <Badge tone="amber">已修改</Badge> : null}
          {file.encoding === "base64" ? (
            <Badge tone="muted">二进制</Badge>
          ) : (
            <span className="file-type">{fileTypeLabel(file.path)}</span>
          )}
        </span>
      </button>
      {onDeleteFile && file.path !== PINNED_PATH ? (
        <button
          className="file-delete"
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
  modifiedPaths,
  onSelect,
  onDeleteFile,
}: {
  nodes: FileTreeNode[];
  depth: number;
  collapsed: Set<string>;
  toggle: (path: string) => void;
  selectedPath: string;
  modifiedPaths: string[];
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
              <button
                type="button"
                className="file-dir"
                style={{ paddingLeft: depth * 12 + 4 }}
                aria-expanded={!isCollapsed}
                onClick={() => toggle(node.path)}
              >
                <span className="file-dir-caret" aria-hidden="true">
                  {isCollapsed ? "▸" : "▾"}
                </span>
                <span className="file-item-name">{node.name}/</span>
                <span className="file-dir-count">{collectFiles(node.children ?? []).length}</span>
              </button>
              {isCollapsed ? null : (
                <DirectoryRows
                  nodes={node.children ?? []}
                  depth={depth + 1}
                  collapsed={collapsed}
                  toggle={toggle}
                  selectedPath={selectedPath}
                  modifiedPaths={modifiedPaths}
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
            modified={modifiedPaths.includes(node.path)}
            onSelect={onSelect}
            onDeleteFile={onDeleteFile}
          />
        );
      })}
    </>
  );
}

export default function FileTree({
  files,
  selectedPath,
  modifiedPaths = [],
  onSelect,
  onAddFile,
  onDeleteFile,
  searchPlaceholder = "搜索文件名…",
  emptyHint = "快照中还没有文件。",
}: FileTreeProps) {
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [newFileName, setNewFileName] = useState("");
  const [addError, setAddError] = useState<string | null>(null);

  const tree = useMemo(() => buildTree(files), [files]);
  const pinned = files.find((file) => file.path === PINNED_PATH) ?? null;
  const normalized = query.trim().toLowerCase();
  const searchResults = useMemo(
    () =>
      normalized
        ? files.filter((file) => file.path.toLowerCase().includes(normalized))
        : [],
    [files, normalized],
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
      return;
    }
    onAddFile?.(path);
    setNewFileName("");
    setAddError(null);
  }

  return (
    <div className="file-tree" data-testid="file-tree">
      <div className="file-tree-search">
        <input
          className="field-input"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={searchPlaceholder}
          aria-label="搜索文件名"
        />
      </div>

      <div className="file-tree-scroll" role="tree" aria-label="快照文件树">
        {normalized ? (
          searchResults.length ? (
            searchResults.map((file) => (
              <FileRow
                key={`search-${file.path}`}
                file={file}
                depth={0}
                active={file.path === selectedPath}
                modified={modifiedPaths.includes(file.path)}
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
                modified={modifiedPaths.includes(pinned.path)}
                onSelect={onSelect}
              />
            ) : null}
            <DirectoryRows
              nodes={tree}
              depth={0}
              collapsed={collapsed}
              toggle={toggle}
              selectedPath={selectedPath}
              modifiedPaths={modifiedPaths}
              onSelect={onSelect}
              onDeleteFile={onDeleteFile}
            />
          </>
        )}
      </div>

      {onAddFile ? (
        <div className="file-tree-add">
          <input
            className="field-input"
            value={newFileName}
            onChange={(event) => setNewFileName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                handleAdd();
              }
            }}
            placeholder="scripts/check.py"
            aria-label="新文件路径"
          />
          <button className="btn btn-sm" type="button" onClick={handleAdd}>
            + 添加文件
          </button>
        </div>
      ) : null}
      {addError ? (
        <div style={{ color: "var(--red)", fontSize: 11.5, marginTop: 6 }} role="alert">
          {addError}
        </div>
      ) : null}
    </div>
  );
}