import { Fragment, useEffect, useState } from 'react';
import type { ArtifactFile, ArtifactTreeNode, ArtifactTree } from '../../api/types';
import { artifactUrl, describeError, getArtifactTree } from '../../api/client';
import { EmptyState, ErrorNotice, LoadingState } from '../StateMessage';
import { formatBytes } from '../../lib/format';
import {
  artifactIcon,
  artifactKind,
  groupArtifactTree,
  isInsideDirectory,
} from '../../lib/artifacts';
import { ArtifactPreview } from './ArtifactPreview';

interface ArtifactsTabProps {
  runId: string;
  attemptId: string;
  artifactSyncError: string | null;
}

function FileRow({
  file,
  depth,
  active,
  onSelect,
}: {
  file: ArtifactFile;
  depth: number;
  active: boolean;
  onSelect: (path: string) => void;
}) {
  const icon = artifactIcon(artifactKind(file));
  return (
    <button
      type="button"
      className={`rd-tree-item${active ? ' is-active' : ''}`}
      onClick={() => onSelect(file.path)}
      title={file.path}
      style={{ paddingLeft: 9 + depth * 12 }}
    >
      <span className="rd-tree-item-left">
        <span className={`rd-file-icon ${icon.className}`}>{icon.label}</span>
        <span className="mono small truncate">{file.name || file.path.split('/').pop()}</span>
      </span>
      <span className="xs muted num" style={{ flexShrink: 0 }}>
        {formatBytes(file.size)}
      </span>
    </button>
  );
}

function TreeBranch({
  node,
  depth,
  collapsed,
  onToggle,
  selectedPath,
  onSelect,
}: {
  node: ArtifactTreeNode;
  depth: number;
  collapsed: Record<string, boolean>;
  onToggle: (path: string) => void;
  selectedPath: string | null;
  onSelect: (path: string) => void;
}) {
  return (
    <>
      {node.files.map((file) => (
        <FileRow
          key={file.path}
          file={file}
          depth={depth}
          active={file.path === selectedPath}
          onSelect={onSelect}
        />
      ))}
      {node.dirs.map((dir) => {
        const isCollapsed = collapsed[dir.path] === true;
        return (
          <Fragment key={dir.path}>
            <button
              type="button"
              className="rd-tree-dir"
              onClick={() => onToggle(dir.path)}
              style={{ paddingLeft: 9 + depth * 12 }}
              title={dir.path}
            >
              <span className="truncate">
                <span aria-hidden="true">{isCollapsed ? '▸' : '▾'}</span> {dir.name}
              </span>
              <span className="xs muted num">{dir.file_count}</span>
            </button>
            {!isCollapsed ? (
              <TreeBranch
                node={dir}
                depth={depth + 1}
                collapsed={collapsed}
                onToggle={onToggle}
                selectedPath={selectedPath}
                onSelect={onSelect}
              />
            ) : null}
          </Fragment>
        );
      })}
    </>
  );
}

function SyncErrorCard({ error }: { error: string }) {
  return (
    <div className="rd-sync-error-box">
      <div className="rd-sync-error-title">
        <span className="rd-root-cause-icon" aria-hidden="true">
          !
        </span>
        <strong>交付产物未能同步至执行内核</strong>
      </div>
      <div className="rd-sync-err-cmd">{error}</div>
      <p className="small" style={{ lineHeight: 1.65 }}>
        远端 Agent 可能已在沙箱内完成文件生成，但产物回传阶段被权限或网络异常阻断。请检查远端沙箱输出目录与
        <span className="mono"> artifact_sync </span>
        进程的 UID/GID 映射，或直接前往原会话取回文件。
      </p>
    </div>
  );
}

export function ArtifactsTab({ runId, attemptId, artifactSyncError }: ArtifactsTabProps) {
  const [tree, setTree] = useState<ArtifactTree | null>(null);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    setTree(null);
    setSelectedPath(null);
    setCollapsed({});
    void getArtifactTree(runId, attemptId)
      .then((loaded) => {
        if (!active) return;
        setTree(loaded);
        const delivery = loaded.files.find(
          (file) =>
            isInsideDirectory(file.path, 'outputs') ||
            isInsideDirectory(file.path, 'deliverables'),
        );
        // With a failed artifact sync and no delivery file, leave the preview
        // empty so the diagnostic card (not a random work script) is shown.
        const preferred = delivery ?? (artifactSyncError ? undefined : loaded.files[0]);
        setSelectedPath(preferred?.path ?? null);
      })
      .catch((loadError: unknown) => {
        if (!active) return;
        setError(describeError(loadError));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId, artifactSyncError]);

  const selectedFile =
    tree?.files.find((file) => file.path === selectedPath) ?? null;
  const groups = tree ? groupArtifactTree(tree.root, artifactSyncError) : [];
  const toggle = (path: string) => {
    setCollapsed((current) => ({ ...current, [path]: !current[path] }));
  };

  return (
    <div className="rd-artifacts-layout">
      <aside className="rd-tree-pane" aria-label="产物目录树">
        <div className="rd-tree-head">
          <span>产物文件</span>
          <span className="xs muted mono">{tree?.fileCount ?? 0}</span>
        </div>
        {loading ? <LoadingState label="正在扫描产物…" /> : null}
        {error ? <ErrorNotice message={error} /> : null}
        {!loading && !error && (tree?.fileCount ?? 0) === 0 ? (
          <p className="small muted" style={{ padding: '8px 6px' }}>
            未产出任何产物文件。
          </p>
        ) : null}
        {!loading && !error
          ? groups.map((group) => {
              const missing =
                Boolean(artifactSyncError) &&
                group.node !== null &&
                ['outputs', 'deliverables', 'out'].includes(
                  group.node.name.toLowerCase(),
                ) &&
                group.fileCount === 0;
              return (
                <div className="rd-tree-group" key={group.key}>
                  <div className="rd-tree-group-head">
                    <span>{group.title}</span>
                    {missing ? (
                      <span className="rd-tree-count is-err">缺失</span>
                    ) : (
                      <span className="rd-tree-count">{group.fileCount}</span>
                    )}
                  </div>
                  {group.node ? (
                    <TreeBranch
                      node={group.node}
                      depth={0}
                      collapsed={collapsed}
                      onToggle={toggle}
                      selectedPath={selectedPath}
                      onSelect={setSelectedPath}
                    />
                  ) : (
                    <>
                      {group.files.map((file) => (
                        <FileRow
                          key={file.path}
                          file={file}
                          depth={0}
                          active={file.path === selectedPath}
                          onSelect={setSelectedPath}
                        />
                      ))}
                      {group.missing ? (
                        <div className="rd-tree-missing">交付文件未同步回来</div>
                      ) : null}
                    </>
                  )}
                </div>
              );
            })
          : null}
        {tree?.truncated ? (
          <p className="small muted" style={{ padding: '6px' }}>
            产物扫描已截断，仅展示部分文件。
          </p>
        ) : null}
      </aside>

      <section className="rd-preview-pane">
        <div className="rd-preview-head">
          <div className="rd-preview-head-left">
            <span className="mono" style={{ fontWeight: 600, fontSize: 13 }}>
              {selectedFile ? selectedFile.path : '产物预览'}
            </span>
            {selectedFile ? (
              <span className="small muted">
                {formatBytes(selectedFile.size)}
                {selectedFile.type ? ` · ${selectedFile.type}` : ''}
              </span>
            ) : null}
          </div>
          {selectedFile ? (
            <a
              className="btn btn-ghost btn-sm"
              href={artifactUrl(runId, attemptId, selectedFile.path)}
              target="_blank"
              rel="noreferrer"
            >
              下载原文件
            </a>
          ) : null}
        </div>
        <div className="rd-preview-body">
          {selectedFile ? (
            <ArtifactPreview
              runId={runId}
              attemptId={attemptId}
              file={selectedFile}
              artifactSyncError={artifactSyncError}
            />
          ) : loading ? (
            <LoadingState label="正在加载产物…" />
          ) : error ? (
            <ErrorNotice message={error} />
          ) : artifactSyncError ? (
            <SyncErrorCard error={artifactSyncError} />
          ) : (
            <EmptyState title="未选择文件" detail="选择左侧目录中的一个产物以预览内容。" />
          )}
        </div>
      </section>
    </div>
  );
}