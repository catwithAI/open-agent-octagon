import { useEffect, useMemo, useState } from 'react';
import type { ArtifactFile, ArtifactPreview as ArtifactPreviewPayload } from '../../api/types';
import { artifactUrl, describeError, getArtifactPreview, getArtifactText } from '../../api/client';
import { JsonView } from '../JsonView';
import { ErrorNotice, LoadingState } from '../StateMessage';
import { formatBytes, truncate } from '../../lib/format';
import { artifactKind, isOfficeArtifact, isTextArtifact } from '../../lib/artifacts';
import { OfficePreview } from './OfficePreview';

interface ArtifactPreviewProps {
  runId: string;
  attemptId: string;
  file: ArtifactFile;
  artifactSyncError: string | null;
}

function renderInline(source: string): React.ReactNode[] {
  const parts = source.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).filter(Boolean);
  return parts.map((part, index) => {
    if (part.startsWith('`') && part.endsWith('`')) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    if (part.startsWith('**') && part.endsWith('**')) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }
    return <span key={index}>{part}</span>;
  });
}

function MarkdownView({ source }: { source: string }) {
  const lines = source.split('\n');
  const nodes: React.ReactNode[] = [];
  let listItems: string[] = [];
  let codeLines: string[] = [];
  let inCode = false;

  const flushList = () => {
    if (listItems.length === 0) return;
    nodes.push(
      <ul key={`list-${nodes.length}`}>
        {listItems.map((item, index) => (
          <li key={index}>{renderInline(item)}</li>
        ))}
      </ul>,
    );
    listItems = [];
  };

  const flushCode = () => {
    if (!inCode) return;
    nodes.push(
      <pre key={`code-${nodes.length}`} className="rd-md-code">
        {codeLines.join('\n')}
      </pre>,
    );
    codeLines = [];
    inCode = false;
  };

  lines.forEach((line, index) => {
    const trimmed = line.trim();
    if (trimmed.startsWith('```')) {
      if (inCode) {
        flushCode();
      } else {
        flushList();
        inCode = true;
        codeLines = [];
      }
      return;
    }
    if (inCode) {
      codeLines.push(line);
      return;
    }
    if (!trimmed) {
      flushList();
      return;
    }
    if (trimmed.startsWith('### ')) {
      flushList();
      nodes.push(<h3 key={`h3-${index}`}>{renderInline(trimmed.slice(4))}</h3>);
      return;
    }
    if (trimmed.startsWith('## ')) {
      flushList();
      nodes.push(<h2 key={`h2-${index}`}>{renderInline(trimmed.slice(3))}</h2>);
      return;
    }
    if (trimmed.startsWith('# ')) {
      flushList();
      nodes.push(<h1 key={`h1-${index}`}>{renderInline(trimmed.slice(2))}</h1>);
      return;
    }
    if (trimmed.startsWith('> ')) {
      flushList();
      nodes.push(<blockquote key={`quote-${index}`}>{renderInline(trimmed.slice(2))}</blockquote>);
      return;
    }
    if (trimmed.startsWith('- ') || trimmed.startsWith('* ')) {
      listItems.push(trimmed.slice(2));
      return;
    }
    flushList();
    nodes.push(<p key={`p-${index}`}>{renderInline(trimmed)}</p>);
  });

  flushList();
  flushCode();

  return <div className="rd-md-doc">{nodes}</div>;
}

function parseDelimited(source: string, delimiter: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let index = 0;
  let quoted = false;

  while (index < source.length) {
    const char = source[index];
    if (quoted) {
      if (char === '"' && source[index + 1] === '"') {
        cell += '"';
        index += 2;
        continue;
      }
      if (char === '"') {
        quoted = false;
        index += 1;
        continue;
      }
      cell += char;
      index += 1;
      continue;
    }
    if (char === '"') {
      quoted = true;
      index += 1;
      continue;
    }
    if (char === delimiter) {
      row.push(cell);
      cell = '';
      index += 1;
      continue;
    }
    if (char === '\n' || char === '\r') {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
      if (char === '\r' && source[index + 1] === '\n') index += 1;
      index += 1;
      continue;
    }
    cell += char;
    index += 1;
  }
  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows.filter((item) => item.some((value) => value.trim() !== ''));
}

function CsvView({ source, tabular }: { source: string; tabular: boolean }) {
  const rows = useMemo(() => {
    const firstLine = source.split(/\r?\n/, 1)[0] ?? '';
    const delimiter = tabular || firstLine.includes('\t') ? '\t' : ',';
    return parseDelimited(source, delimiter);
  }, [source, tabular]);

  if (rows.length === 0) return <p className="small muted">文件为空。</p>;
  const [header, ...body] = rows;
  return (
    <div style={{ overflow: 'auto' }}>
      <table className="rd-csv-table">
        <thead>
          <tr>
            {header.slice(0, 24).map((cell, index) => (
              <th key={index}>{cell}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.slice(0, 200).map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.slice(0, 24).map((cell, cellIndex) => (
                <td key={cellIndex}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {body.length > 200 || header.length > 24 ? (
        <p className="small muted" style={{ marginTop: 8 }}>
          表格较大，仅展示前 200 行 / 24 列。
        </p>
      ) : null}
    </div>
  );
}

function JsonArtifactView({ source }: { source: string }) {
  let value: unknown = null;
  let valid = true;
  try {
    value = JSON.parse(source) as unknown;
  } catch {
    try {
      const lines = source
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      value = lines.map((line) => JSON.parse(line) as unknown);
    } catch {
      valid = false;
    }
  }
  if (!valid) return <CodeViewer source={source} />;
  return <JsonView value={value} />;
}

function CodeViewer({ source }: { source: string }) {
  const lines = source.split('\n');
  return (
    <div className="rd-code-viewer">
      <table className="rd-code-table">
        <tbody>
          {lines.map((line, index) => (
            <tr key={index}>
              <td className="rd-code-ln">{index + 1}</td>
              <td className="rd-code-src">{line || ' '}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DownloadFallback({
  file,
  runId,
  attemptId,
  message,
}: {
  file: ArtifactFile;
  runId: string;
  attemptId: string;
  message: string;
}) {
  return (
    <div className="rd-preview-fallback">
      <strong style={{ fontSize: 15 }}>该文件暂不支持在线预览</strong>
      <p className="small muted" style={{ lineHeight: 1.6 }}>
        {message}
      </p>
      <a
        className="btn btn-primary btn-sm"
        href={artifactUrl(runId, attemptId, file.path)}
        target="_blank"
        rel="noreferrer"
      >
        下载原文件
      </a>
    </div>
  );
}

export function ArtifactPreview({
  runId,
  attemptId,
  file,
  artifactSyncError,
}: ArtifactPreviewProps) {
  const kind = artifactKind(file);
  const office = isOfficeArtifact(file);
  const textLike = isTextArtifact(file);
  const [content, setContent] = useState<string | null>(null);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentError, setContentError] = useState<string | null>(null);
  const [preview, setPreview] = useState<ArtifactPreviewPayload | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setContent(null);
    setContentError(null);
    setContentLoading(false);
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);

    if (office) {
      setPreviewLoading(true);
      void getArtifactPreview(runId, attemptId, file.path)
        .then((payload) => {
          if (active) setPreview(payload);
        })
        .catch((error: unknown) => {
          if (active) setPreviewError(describeError(error));
        })
        .finally(() => {
          if (active) setPreviewLoading(false);
        });
    } else if (textLike && kind !== 'image') {
      setContentLoading(true);
      void getArtifactText(runId, attemptId, file.path)
        .then((text) => {
          if (active) setContent(text);
        })
        .catch((error: unknown) => {
          if (active) setContentError(describeError(error));
        })
        .finally(() => {
          if (active) setContentLoading(false);
        });
    }

    return () => {
      active = false;
    };
  }, [runId, attemptId, file.path, office, textLike, kind]);

  // Large Office files are rendered in the background; keep polling while the
  // descriptor reports `rendering` instead of asking the user to refresh.
  useEffect(() => {
    if (!preview || preview.status !== 'rendering') return;
    let active = true;
    const timer = setTimeout(() => {
      void getArtifactPreview(runId, attemptId, file.path)
        .then((payload) => {
          if (active) setPreview(payload);
        })
        .catch((error: unknown) => {
          if (active) setPreviewError(describeError(error));
        });
    }, preview.poll_after_ms ?? 1000);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [preview, runId, attemptId, file.path]);

  if (kind === 'image') {
    return (
      <div className="rd-preview-image-wrap">
        <img
          src={artifactUrl(runId, attemptId, file.path)}
          alt={file.path}
          className="rd-preview-image"
        />
      </div>
    );
  }

  if (kind === 'pdf' && previewError) {
    return (
      <iframe
        className="rd-preview-frame"
        src={artifactUrl(runId, attemptId, file.path)}
        title={`PDF 预览：${file.path}`}
      />
    );
  }

  if (office) {
    if (previewLoading) return <LoadingState label="正在生成 Office 预览…" />;
    if (previewError) {
      return (
        <DownloadFallback
          file={file}
          runId={runId}
          attemptId={attemptId}
          message={`预览服务返回错误：${previewError}`}
        />
      );
    }
    if (!preview) return <p className="small muted">预览不可用。</p>;
    if (preview.status === 'rendering') {
      return (
        <div className="rd-preview-rendering">
          <span className="rd-spinner" aria-hidden="true" />
          <div>
            <strong>Office 预览正在后台渲染</strong>
            <p className="small muted">渲染完成后会自动显示，无需手动刷新。</p>
          </div>
        </div>
      );
    }
    if (preview.status === 'ready' && preview.content) {
      return <OfficePreview content={preview.content} />;
    }
    if (kind === 'pdf') {
      return (
        <iframe
          className="rd-preview-frame"
          src={artifactUrl(runId, attemptId, file.path)}
          title={`PDF 预览：${file.path}`}
        />
      );
    }
    const reason =
      preview.error?.message ||
      preview.error?.code ||
      (preview.status === 'unsupported'
        ? '该文件类型没有可用的在线渲染器，请下载后本地查看。'
        : '预览生成失败。');
    return (
      <DownloadFallback
        file={file}
        runId={runId}
        attemptId={attemptId}
        message={reason}
      />
    );
  }

  if (contentLoading) return <LoadingState label="正在加载文件预览…" />;
  if (contentError) {
    return (
      <div className="rd-stack-sm">
        <ErrorNotice message={contentError} />
        <DownloadFallback
          file={file}
          runId={runId}
          attemptId={attemptId}
          message="在线预览读取失败，可下载原文件后查看。"
        />
      </div>
    );
  }

  if (content === null) {
    if (kind === 'binary') {
      return (
        <DownloadFallback
          file={file}
          runId={runId}
          attemptId={attemptId}
          message="该产物是二进制文件，控制台不内联渲染。"
        />
      );
    }
    return <p className="small muted">预览不可用。</p>;
  }

  if (kind === 'html') {
    return (
      <iframe
        className="rd-preview-frame rd-html-frame"
        sandbox="allow-scripts"
        srcDoc={content}
        title={`HTML 预览：${file.path}`}
      />
    );
  }

  if (kind === 'markdown') return <MarkdownView source={truncate(content, 200_000)} />;
  if (kind === 'csv') {
    return (
      <CsvView source={truncate(content, 200_000)} tabular={file.path.endsWith('.tsv')} />
    );
  }
  if (kind === 'json') return <JsonArtifactView source={truncate(content, 200_000)} />;
  if (kind === 'code' || kind === 'text') {
    return <CodeViewer source={truncate(content, 200_000)} />;
  }

  if (artifactSyncError) {
    return (
      <DownloadFallback
        file={file}
        runId={runId}
        attemptId={attemptId}
        message={`产物同步异常：${artifactSyncError}`}
      />
    );
  }

  return (
    <div className="rd-preview-fallback">
      <strong style={{ fontSize: 15 }}>{file.path.split('/').pop()}</strong>
      <p className="small muted">
        {formatBytes(file.size)} · {kind}
      </p>
      <a
        className="btn btn-primary btn-sm"
        href={artifactUrl(runId, attemptId, file.path)}
        target="_blank"
        rel="noreferrer"
      >
        下载原文件
      </a>
    </div>
  );
}