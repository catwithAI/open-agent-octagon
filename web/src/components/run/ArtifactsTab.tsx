import { useEffect, useState } from 'react';
import { artifactUrl, describeError, getArtifactText, getArtifacts } from '../../api/client';
import type { ArtifactFile } from '../../api/types';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../StateMessage';
import { formatBytes, isPreviewableArtifact, truncate } from '../../lib/format';

interface ArtifactsTabProps {
  runId: string;
  attemptId: string;
}

export function ArtifactsTab({ runId, attemptId }: ArtifactsTabProps) {
  const [files, setFiles] = useState<ArtifactFile[]>([]);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [content, setContent] = useState<string | null>(null);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentError, setContentError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setListLoading(true);
    setListError(null);
    setFiles([]);
    setSelectedPath(null);
    void getArtifacts(runId, attemptId)
      .then((loaded) => {
        if (!active) return;
        setFiles(loaded);
        const first = loaded.find(isPreviewableArtifact) ?? loaded[0];
        setSelectedPath(first?.path ?? null);
      })
      .catch((error: unknown) => {
        if (!active) return;
        setListError(describeError(error));
      })
      .finally(() => {
        if (active) setListLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId]);

  const selectedFile = files.find((file) => file.path === selectedPath) ?? null;
  const previewable = isPreviewableArtifact(selectedFile);

  useEffect(() => {
    let active = true;
    if (!selectedFile || !previewable) {
      setContent(null);
      setContentError(null);
      setContentLoading(false);
      return;
    }
    setContentLoading(true);
    setContentError(null);
    setContent(null);
    void getArtifactText(runId, attemptId, selectedFile.path)
      .then((text) => {
        if (active) setContent(text);
      })
      .catch((error: unknown) => {
        if (active) setContentError(describeError(error));
      })
      .finally(() => {
        if (active) setContentLoading(false);
      });
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, attemptId, selectedPath, previewable]);

  return (
    <section className="panel artifacts">
      <aside className="file-pane">
        <div className="card-head">
          <h2 className="card-title">产物文件</h2>
          <span className="small muted mono">{files.length}</span>
        </div>
        {listLoading ? <LoadingState label="正在扫描产物…" /> : null}
        {listError ? <ErrorNotice message={listError} /> : null}
        {!listLoading && !listError && files.length === 0 ? (
          <p className="small muted">未产出任何产物文件。</p>
        ) : null}
        {files.length > 0 ? (
          <ul className="file-list">
            {files.map((file) => (
              <li key={file.path}>
                <button
                  type="button"
                  className={`file-row ${file.path === selectedPath ? 'is-active' : ''}`}
                  onClick={() => setSelectedPath(file.path)}
                  title={file.path}
                >
                  <span className="mono file-path">{file.path}</span>
                  <span className="small muted">{formatBytes(file.size)}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : null}
      </aside>

      <div className="preview-pane">
        {!selectedFile ? (
          <EmptyState
            title="未选择文件"
            detail="选择一个产物以预览其内容。"
          />
        ) : (
          <>
            <div className="card-head preview-head">
              <div className="cell-stack">
                <span className="mono">{selectedFile.path}</span>
                <span className="small muted">
                  {formatBytes(selectedFile.size)}
                  {selectedFile.type ? ` · ${selectedFile.type}` : ''}
                </span>
              </div>
              <a
                className="btn btn-ghost btn-sm"
                href={artifactUrl(runId, attemptId, selectedFile.path)}
                target="_blank"
                rel="noreferrer"
              >
                下载
              </a>
            </div>

            {!previewable ? (
              <Notice tone="neutral">
                该产物不是文本格式，请下载后本地查看。
              </Notice>
            ) : contentLoading ? (
              <LoadingState label="正在加载预览…" />
            ) : contentError ? (
              <ErrorNotice message={contentError} />
            ) : content !== null ? (
              <pre className="code-block artifact-code">{truncate(content, 200_000)}</pre>
            ) : (
              <p className="small muted">预览不可用。</p>
            )}
          </>
        )}
      </div>
    </section>
  );
}