import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, readableError } from "../api/client";
import type {
  ArtifactFile,
  ArtifactItem,
  BenchmarkArtifacts,
  BenchmarkIssue,
  IssueSeverity,
} from "../api/types";
import { Badge, decisionTone } from "./Badge";
import { IssueCountBadges, IssueSeverityBadge } from "./IssueBadges";
import {
  ISSUE_SEVERITIES,
  ISSUE_SEVERITY_LABELS,
  countIssues,
  issuesOfModel,
} from "../lib/issues";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const KIND_ICONS: Record<string, string> = {
  office: "📊",
  markdown: "📝",
  html: "🌐",
  image: "🖼️",
  code: "⌨️",
  text: "📄",
  binary: "📦",
};

const CATEGORY_LABELS: Record<string, string> = {
  deliverable: "交付物",
  auxiliary: "辅助文件",
  noise: "构建/噪声",
};

interface OfficeRun {
  text: string;
  bold?: boolean;
  italic?: boolean;
  href?: string | null;
}

interface OfficeBlock {
  kind: string;
  text?: string;
  heading?: number | null;
  list_item?: boolean;
  runs?: OfficeRun[];
  rows?: Array<Array<{ text?: string; blocks?: OfficeBlock[] }>>;
}

interface OfficeSlide {
  number: number;
  image?: string | null;
  texts: string[];
  notes?: string | null;
}

interface OfficeSheet {
  name: string;
  rows: string[][];
  truncated?: boolean;
}

interface PreviewDescriptor {
  pages: string[];
  text: string | null;
  html: string | null;
  blocks: OfficeBlock[];
  slides: OfficeSlide[];
  sheets: OfficeSheet[];
  status: string | null;
}

function formatBytes(size: number | null): string {
  if (size === null || size === undefined || Number.isNaN(size)) return "—";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * 契约里 error 是 string | null，但旧版内核聚合可能返回 {code, message}；
 * 统一转成可渲染字符串，避免 React 直接渲染对象。
 */
function errorTextOf(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "string") return value;
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const message = typeof record.message === "string" ? record.message : "";
    const code = typeof record.code === "string" ? record.code : "";
    if (message) return code ? `${message}（${code}）` : message;
    if (code) return code;
    try {
      return JSON.stringify(value);
    } catch {
      return "产物读取失败";
    }
  }
  return String(value);
}

function asPageSource(value: unknown): string | null {
  if (typeof value === "string" && value.trim()) return value;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    for (const key of ["image_url", "url", "src", "image", "data_url"]) {
      const candidate = record[key];
      if (typeof candidate === "string" && candidate.trim()) return candidate;
    }
  }
  return null;
}

function normalizeDescriptor(raw: unknown): PreviewDescriptor {
  const empty: PreviewDescriptor = {
    pages: [],
    text: null,
    html: null,
    blocks: [],
    slides: [],
    sheets: [],
    status: null,
  };
  if (raw === null || raw === undefined) return empty;

  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return empty;
    if (trimmed.startsWith("<")) return { ...empty, html: trimmed };
    if (/^data:image\//i.test(trimmed) || /\.(png|jpe?g|webp|gif|bmp|svg)$/i.test(trimmed)) {
      return { ...empty, pages: [trimmed] };
    }
    return { ...empty, text: trimmed };
  }

  if (Array.isArray(raw)) {
    const pages = raw
      .map(asPageSource)
      .filter((page): page is string => Boolean(page));
    return { ...empty, pages };
  }

  const record = raw as Record<string, unknown>;
  const status = typeof record.status === "string" ? record.status : null;
  const pagesRaw = Array.isArray(record.pages)
    ? record.pages
    : Array.isArray(record.renders)
      ? record.renders
      : Array.isArray(record.images)
        ? record.images
        : null;
  const pages = pagesRaw
    ? pagesRaw.map(asPageSource).filter((page): page is string => Boolean(page))
    : [];
  const direct = asPageSource(record);
  if (pages.length === 0 && direct) pages.push(direct);

  const text =
    typeof record.text === "string"
      ? record.text
      : typeof record.content === "string"
        ? record.content
        : null;
  const html = typeof record.html === "string" ? record.html : null;

  // 兼容 octagon-artifact-preview-v1 的结构化 content（document / presentation / workbook）
  const blocks: OfficeBlock[] = [];
  const slides: OfficeSlide[] = [];
  const sheets: OfficeSheet[] = [];
  if (record.content && typeof record.content === "object" && !Array.isArray(record.content)) {
    const content = record.content as Record<string, unknown>;
    if (Array.isArray(content.blocks)) {
      for (const item of content.blocks) {
        if (item && typeof item === "object") {
          blocks.push(item as OfficeBlock);
        }
      }
    }
    if (Array.isArray(content.slides)) {
      for (let i = 0; i < content.slides.length; i += 1) {
        const s = content.slides[i];
        if (!s || typeof s !== "object") continue;
        const slideObj = s as Record<string, unknown>;
        const image =
          typeof slideObj.rendered_image_data_uri === "string" && slideObj.rendered_image_data_uri
            ? slideObj.rendered_image_data_uri
            : asPageSource(slideObj);
        if (image) pages.push(image);
        const texts: string[] = [];
        if (Array.isArray(slideObj.elements)) {
          for (const el of slideObj.elements) {
            if (el && typeof el === "object") {
              const elText = (el as Record<string, unknown>).text;
              if (typeof elText === "string" && elText.trim()) texts.push(elText.trim());
            }
          }
        }
        slides.push({
          number: typeof slideObj.number === "number" ? slideObj.number : i + 1,
          image,
          texts,
          notes: typeof slideObj.notes === "string" ? slideObj.notes : null,
        });
      }
    }
    if (Array.isArray(content.sheets)) {
      for (const sh of content.sheets) {
        if (!sh || typeof sh !== "object") continue;
        const sheetObj = sh as Record<string, unknown>;
        const rows: string[][] = [];
        if (Array.isArray(sheetObj.rows)) {
          for (const r of sheetObj.rows) {
            if (!r || typeof r !== "object") continue;
            const cells = (r as Record<string, unknown>).cells;
            if (!Array.isArray(cells)) continue;
            rows.push(
              cells.map((c) => {
                if (!c || typeof c !== "object") return "";
                const cell = c as Record<string, unknown>;
                const val = cell.display_value ?? cell.value ?? cell.raw_value ?? "";
                return val === null || val === undefined ? "" : String(val);
              }),
            );
          }
        }
        sheets.push({
          name: typeof sheetObj.name === "string" ? sheetObj.name : `Sheet ${sheets.length + 1}`,
          rows,
          truncated: Boolean(sheetObj.truncated),
        });
      }
    }
  }

  return { pages, text, html, blocks, slides, sheets, status };
}

function useRemoteText(url: string, enabled = true) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(enabled);

  useEffect(() => {
    if (!enabled) {
      setLoading(false);
      return;
    }
    if (!url) {
      setLoading(false);
      setError("缺少内容地址，请直接下载原文件查看。");
      return;
    }
    let cancelled = false;
    setLoading(true);
    setContent(null);
    setError(null);
    fetch(url)
      .then(async (response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.text();
      })
      .then((text) => {
        if (!cancelled) setContent(text);
      })
      .catch(() => {
        if (!cancelled) setError("内容拉取失败，请直接下载原文件查看。");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [url, enabled]);

  return { content, error, loading };
}

function useOfficeDescriptor(url: string, enabled: boolean) {
  const [descriptor, setDescriptor] = useState<PreviewDescriptor | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(enabled);

  useEffect(() => {
    if (!enabled) {
      setLoading(false);
      return;
    }
    if (!url) {
      setLoading(false);
      setError("缺少预览地址，请直接下载原文件查看。");
      return;
    }
    let cancelled = false;
    setLoading(true);
    setDescriptor(null);
    setError(null);
    fetch(url)
      .then(async (response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const raw = await response.text();
        try {
          return JSON.parse(raw) as unknown;
        } catch {
          return raw;
        }
      })
      .then((raw) => {
        if (!cancelled) setDescriptor(normalizeDescriptor(raw));
      })
      .catch(() => {
        if (!cancelled) setError("预览 descriptor 拉取失败，请直接下载原文件查看。");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [url, enabled]);

  return { descriptor, error, loading };
}

function DownloadButton({ file, compact = false }: { file: ArtifactFile; compact?: boolean }) {
  return (
    <a
      className={`btn btn-sm${compact ? " artifact-download" : ""}`}
      href={file.content_url}
      download={file.name}
      target="_blank"
      rel="noreferrer"
      aria-label={`下载 ${file.name}`}
    >
      下载{compact ? "" : "原文件"}
    </a>
  );
}

function renderOfficeRuns(block: OfficeBlock) {
  if (Array.isArray(block.runs) && block.runs.length > 0) {
    return block.runs.map((run, idx) => {
      let node: ReactNode = run.text;
      if (run.bold) node = <strong key={`b-${idx}`}>{node}</strong>;
      if (run.italic) node = <em key={`i-${idx}`}>{node}</em>;
      return <span key={idx}>{node}</span>;
    });
  }
  return block.text ?? "";
}

function OfficePreview({ file }: { file: ArtifactFile }) {
  const { descriptor, error, loading } = useOfficeDescriptor(file.preview_url, true);
  const [page, setPage] = useState(0);
  const [sheetIdx, setSheetIdx] = useState(0);

  useEffect(() => {
    setPage(0);
    setSheetIdx(0);
  }, [file.path]);

  const pages = descriptor?.pages ?? [];
  const blocks = descriptor?.blocks ?? [];
  const slides = descriptor?.slides ?? [];
  const sheets = descriptor?.sheets ?? [];
  const current = pages[Math.min(page, Math.max(pages.length - 1, 0))];

  if (loading) {
    return <div className="artifact-preview-empty">正在读取 Office 预览…</div>;
  }
  if (error) {
    return (
      <div className="artifact-preview-empty">
        <p>{error}</p>
        <DownloadButton file={file} />
      </div>
    );
  }
  if (pages.length > 0 && current) {
    return (
      <div className="office-preview" data-testid="office-preview">
        <div className="office-page">
          <img src={current} alt={`${file.name} 第 ${page + 1} 页`} />
        </div>
        <div className="office-pager">
          <button
            className="btn btn-sm"
            type="button"
            onClick={() => setPage((value) => Math.max(0, value - 1))}
            disabled={page <= 0}
          >
            上一页
          </button>
          <span className="mono">
            第 {Math.min(page + 1, pages.length)} / {pages.length} 页
          </span>
          <button
            className="btn btn-sm"
            type="button"
            onClick={() => setPage((value) => Math.min(pages.length - 1, value + 1))}
            disabled={page >= pages.length - 1}
          >
            下一页
          </button>
          <DownloadButton file={file} compact />
        </div>
      </div>
    );
  }
  if (blocks.length > 0) {
    const totalChars = blocks.reduce((acc, b) => acc + (b.text?.length ?? 0), 0);
    return (
      <div className="office-preview" data-testid="office-doc-preview">
        <div className="artifact-preview-toolbar" style={{ marginBottom: 8 }}>
          <span className="card-sub mono" style={{ marginRight: "auto" }}>
            Word 结构化预览 · {blocks.length} 段 · 约 {totalChars} 字
          </span>
          <DownloadButton file={file} compact />
        </div>
        <div
          className="markdown-preview"
          style={{
            maxHeight: 360,
            overflowY: "auto",
            padding: "12px 14px",
            borderRadius: 8,
            background: "var(--bg-subtle)",
            border: "1px solid var(--border)",
            fontSize: 13,
            lineHeight: 1.7,
          }}
        >
          {blocks.map((block, idx) => {
            if (block.kind === "table" && Array.isArray(block.rows)) {
              return (
                <div key={idx} style={{ overflowX: "auto", margin: "8px 0" }}>
                  <table className="data-table" style={{ fontSize: 12 }}>
                    <tbody>
                      {block.rows.map((row, rIdx) => (
                        <tr key={rIdx}>
                          {row.map((cell, cIdx) => (
                            <td key={cIdx}>
                              {cell.text ??
                                (Array.isArray(cell.blocks)
                                  ? cell.blocks.map((b) => b.text ?? "").join(" ")
                                  : "")}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              );
            }
            const heading = block.heading;
            if (heading === 1) {
              return (
                <h2 key={idx} style={{ fontSize: 16, fontWeight: 700, margin: "10px 0 6px" }}>
                  {renderOfficeRuns(block)}
                </h2>
              );
            }
            if (heading === 2) {
              return (
                <h3 key={idx} style={{ fontSize: 14.5, fontWeight: 700, margin: "10px 0 4px" }}>
                  {renderOfficeRuns(block)}
                </h3>
              );
            }
            if (heading && heading >= 3) {
              return (
                <h4 key={idx} style={{ fontSize: 13.5, fontWeight: 600, margin: "8px 0 4px" }}>
                  {renderOfficeRuns(block)}
                </h4>
              );
            }
            if (block.list_item) {
              return (
                <div key={idx} style={{ paddingLeft: 14, margin: "3px 0" }}>
                  • {renderOfficeRuns(block)}
                </div>
              );
            }
            const text = block.text?.trim();
            if (!text && (!block.runs || block.runs.length === 0)) return null;
            return (
              <p key={idx} style={{ margin: "6px 0" }}>
                {renderOfficeRuns(block)}
              </p>
            );
          })}
        </div>
      </div>
    );
  }
  if (slides.length > 0) {
    const activeSlide = slides[Math.min(page, slides.length - 1)];
    return (
      <div className="office-preview" data-testid="office-slide-preview">
        <div
          style={{
            maxHeight: 320,
            overflowY: "auto",
            padding: "12px 14px",
            borderRadius: 8,
            background: "var(--bg-subtle)",
            border: "1px solid var(--border)",
            fontSize: 13,
            lineHeight: 1.6,
          }}
        >
          {activeSlide.texts.length > 0 ? (
            activeSlide.texts.map((t, idx) => (
              <p key={idx} style={{ margin: "6px 0" }}>
                {t}
              </p>
            ))
          ) : (
            <div className="card-sub">该页无文本元素</div>
          )}
          {activeSlide.notes ? (
            <div className="card-sub" style={{ marginTop: 10, borderTop: "1px solid var(--border)", paddingTop: 6 }}>
              备注：{activeSlide.notes}
            </div>
          ) : null}
        </div>
        <div className="office-pager">
          <button
            className="btn btn-sm"
            type="button"
            onClick={() => setPage((value) => Math.max(0, value - 1))}
            disabled={page <= 0}
          >
            上一页
          </button>
          <span className="mono">
            第 {Math.min(page + 1, slides.length)} / {slides.length} 页
          </span>
          <button
            className="btn btn-sm"
            type="button"
            onClick={() => setPage((value) => Math.min(slides.length - 1, value + 1))}
            disabled={page >= slides.length - 1}
          >
            下一页
          </button>
          <DownloadButton file={file} compact />
        </div>
      </div>
    );
  }
  if (sheets.length > 0) {
    const activeSheet = sheets[Math.min(sheetIdx, sheets.length - 1)];
    return (
      <div className="office-preview" data-testid="office-sheet-preview">
        <div className="artifact-preview-toolbar" style={{ marginBottom: 8, flexWrap: "wrap" }}>
          {sheets.map((sh, idx) => (
            <button
              key={sh.name}
              type="button"
              className={`btn btn-sm${idx === sheetIdx ? " btn-primary" : ""}`}
              onClick={() => setSheetIdx(idx)}
            >
              {sh.name}
            </button>
          ))}
          <DownloadButton file={file} compact />
        </div>
        <div style={{ maxHeight: 320, overflow: "auto", border: "1px solid var(--border)", borderRadius: 8 }}>
          <table className="data-table" style={{ fontSize: 12 }}>
            <tbody>
              {activeSheet.rows.slice(0, 60).map((row, rIdx) => (
                <tr key={rIdx}>
                  {row.map((cell, cIdx) => (
                    <td key={cIdx}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    );
  }
  if (descriptor?.html) {
    return (
      <iframe
        className="artifact-iframe"
        title={`${file.name} 预览`}
        sandbox=""
        srcDoc={descriptor.html}
      />
    );
  }
  if (descriptor?.text) {
    return <pre className="artifact-code">{descriptor.text.slice(0, 4000)}</pre>;
  }
  return (
    <div className="artifact-preview-empty" data-testid="office-no-pages">
      <p>后端暂未返回该 Office 文件的预览内容。</p>
      <DownloadButton file={file} />
    </div>
  );
}

function MarkdownPreview({ file }: { file: ArtifactFile }) {
  const { content, error, loading } = useRemoteText(file.content_url);
  const [source, setSource] = useState(false);

  if (loading) return <div className="artifact-preview-empty">正在读取 Markdown…</div>;
  if (error) {
    return (
      <div className="artifact-preview-empty">
        <p>{error}</p>
        <DownloadButton file={file} />
      </div>
    );
  }
  const text = content ?? "";
  return (
    <div className="artifact-markdown" data-testid="markdown-artifact-preview">
      <div className="artifact-preview-toolbar">
        <button
          type="button"
          className={`btn btn-sm${source ? "" : " btn-primary"}`}
          aria-pressed={!source}
          onClick={() => setSource(false)}
        >
          渲染
        </button>
        <button
          type="button"
          className={`btn btn-sm${source ? " btn-primary" : ""}`}
          aria-pressed={source}
          onClick={() => setSource(true)}
        >
          源码
        </button>
        <DownloadButton file={file} compact />
      </div>
      {source ? (
        <pre className="artifact-code">{text.slice(0, 12000)}</pre>
      ) : (
        <div className="markdown-preview">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
        </div>
      )}
    </div>
  );
}

function HtmlPreview({ file }: { file: ArtifactFile }) {
  const { content, error, loading } = useRemoteText(file.content_url);
  const [source, setSource] = useState(false);

  if (loading) return <div className="artifact-preview-empty">正在读取 HTML…</div>;
  if (error) {
    return (
      <div className="artifact-preview-empty">
        <p>{error}</p>
        <DownloadButton file={file} />
      </div>
    );
  }
  const text = content ?? "";
  return (
    <div className="artifact-html" data-testid="html-artifact-preview">
      <div className="artifact-preview-toolbar">
        <button
          type="button"
          className={`btn btn-sm${source ? "" : " btn-primary"}`}
          aria-pressed={!source}
          onClick={() => setSource(false)}
        >
          预览
        </button>
        <button
          type="button"
          className={`btn btn-sm${source ? " btn-primary" : ""}`}
          aria-pressed={source}
          onClick={() => setSource(true)}
        >
          源码
        </button>
        <DownloadButton file={file} compact />
      </div>
      {source ? (
        <pre className="artifact-code">{text.slice(0, 12000)}</pre>
      ) : (
        <iframe
          className="artifact-iframe"
          title={`${file.name} 预览`}
          sandbox=""
          srcDoc={text}
        />
      )}
    </div>
  );
}

function TextPreview({ file }: { file: ArtifactFile }) {
  const { content, error, loading } = useRemoteText(file.content_url);
  if (loading) return <div className="artifact-preview-empty">正在读取文本内容…</div>;
  if (error) {
    return (
      <div className="artifact-preview-empty">
        <p>{error}</p>
        <DownloadButton file={file} />
      </div>
    );
  }
  const text = content ?? "";
  const limit = 4000;
  return (
    <div className="artifact-text" data-testid="text-artifact-preview">
      <pre className="artifact-code">{text.slice(0, limit)}</pre>
      {text.length > limit ? (
        <div className="artifact-preview-empty">
          内容较长，已截断前 {limit} 字符。
          <DownloadButton file={file} compact />
        </div>
      ) : null}
    </div>
  );
}

function ArtifactPreview({ file }: { file: ArtifactFile | null }) {
  if (!file) {
    return <div className="artifact-preview-empty">该模型本次没有可预览产物。</div>;
  }
  if (file.kind === "office") return <OfficePreview file={file} />;
  if (file.kind === "markdown") return <MarkdownPreview file={file} />;
  if (file.kind === "html") return <HtmlPreview file={file} />;
  if (file.kind === "image") {
    return (
      <div className="artifact-image">
        <img src={file.content_url} alt={file.name} />
        <DownloadButton file={file} compact />
      </div>
    );
  }
  if (file.kind === "binary") {
    return (
      <div className="artifact-preview-empty">
        <p>二进制产物不支持在线预览，请下载后查看。</p>
        <DownloadButton file={file} />
      </div>
    );
  }
  return <TextPreview file={file} />;
}

function sourceFiles(files: ArtifactFile[], includeNoise: boolean): ArtifactFile[] {
  return files.filter((file) => includeNoise || file.category !== "noise");
}

function defaultFile(files: ArtifactFile[]): ArtifactFile | null {
  return (
    files.find((file) => file.category === "deliverable") ??
    files.find((file) => file.category !== "noise") ??
    files[0] ??
    null
  );
}

interface ModelGroup {
  key: string;
  agent: string;
  model: string;
  items: ArtifactItem[];
}

function groupArtifacts(items: ArtifactItem[]): ModelGroup[] {
  const groups = new Map<string, ModelGroup>();
  for (const item of items) {
    const agent = item.agent || "unknown-agent";
    const model = item.model || "unknown-model";
    const key = `${agent}|${model}`;
    const group = groups.get(key);
    if (group) group.items.push(item);
    else groups.set(key, { key, agent, model, items: [item] });
  }
  for (const group of groups.values()) {
    group.items.sort((left, right) => left.repeat - right.repeat);
  }
  return [...groups.values()];
}

function decisionLabel(decision: string): string {
  if (decision === "pass") return "L1 通过";
  if (decision === "warn") return "L1 告警";
  if (decision === "block") return "L1 未通过";
  if (decision === "infra_error") return "基建异常";
  return `L1 ${decision || "未知"}`;
}

export interface ArtifactEditRequest {
  attemptId: string;
  model: string;
  agent: string;
  repeat: number;
  note: string;
}

export interface ArtifactCompareSectionProps {
  benchmarkId: string;
  kernelBase: string;
  issues: BenchmarkIssue[];
  onIssueCreated: (issue: BenchmarkIssue) => void;
  onIssueUpdated: (issue: BenchmarkIssue) => void;
  onIssueDeleted: (issueId: string) => void;
  onEditSkill: (request: ArtifactEditRequest) => void;
}

function ModelCard({
  group,
  kernelBase,
  benchmarkId,
  issues,
  onIssueCreated,
  onIssueUpdated,
  onIssueDeleted,
  onEditSkill,
}: {
  group: ModelGroup;
  kernelBase: string;
  benchmarkId: string;
  issues: BenchmarkIssue[];
  onIssueCreated: (issue: BenchmarkIssue) => void;
  onIssueUpdated: (issue: BenchmarkIssue) => void;
  onIssueDeleted: (issueId: string) => void;
  onEditSkill: (request: ArtifactEditRequest) => void;
}) {
  const latestRepeat = group.items[group.items.length - 1]?.repeat ?? 0;
  const [repeat, setRepeat] = useState(latestRepeat);
  const [selectedPath, setSelectedPath] = useState<string>("");
  const [showNoise, setShowNoise] = useState(false);
  const [severity, setSeverity] = useState<IssueSeverity>("P1");
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    setRepeat((current) =>
      group.items.some((item) => item.repeat === current) ? current : latestRepeat,
    );
  }, [group.items, latestRepeat]);

  const item = group.items.find((entry) => entry.repeat === repeat) ?? group.items[0];
  const modelIssues = useMemo(
    () => issuesOfModel(issues, group.model, item?.attempt_id),
    [issues, group.model, item?.attempt_id],
  );
  const modelCounts = useMemo(() => countIssues(modelIssues), [modelIssues]);

  const selected = useMemo(() => {
    const files = item?.files ?? [];
    return files.find((file) => file.path === selectedPath) ?? defaultFile(files);
  }, [item, selectedPath]);

  const visibleFiles = sourceFiles(item?.files ?? [], showNoise);
  const noiseCount = (item?.files ?? []).filter((file) => file.category === "noise").length;

  if (!item) {
    return null;
  }

  async function submitIssue(event?: { preventDefault: () => void }) {
    event?.preventDefault();
    const trimmed = title.trim();
    if (!trimmed || saving) return;
    setSaving(true);
    setSaveError(null);
    try {
      const created = await api.createIssue(benchmarkId, {
        severity,
        title: trimmed,
        detail: detail.trim(),
        attempt_id: item.attempt_id,
        agent: item.agent,
        model: item.model,
        artifact_path: selected?.path ?? null,
      });
      onIssueCreated(created);
      setTitle("");
      setDetail("");
    } catch (cause) {
      setSaveError(readableError(cause));
    } finally {
      setSaving(false);
    }
  }

  async function toggleIssue(issue: BenchmarkIssue) {
    setSaveError(null);
    try {
      const updated = await api.updateIssue(benchmarkId, issue.id, {
        status: issue.status === "resolved" ? "open" : "resolved",
      });
      onIssueUpdated(updated);
    } catch (cause) {
      setSaveError(readableError(cause));
    }
  }

  async function removeIssue(issue: BenchmarkIssue) {
    setSaveError(null);
    try {
      await api.deleteIssue(benchmarkId, issue.id);
      onIssueDeleted(issue.id);
    } catch (cause) {
      setSaveError(readableError(cause));
    }
  }

  return (
    <article className="artifact-card" data-testid={`artifact-card-${group.model}`}>
      <header className="artifact-card-head">
        <div className="artifact-card-title">
          <strong>{group.model}</strong>
          <Badge tone={decisionTone(item.decision)}>{decisionLabel(item.decision)}</Badge>
        </div>
        <div className="artifact-card-meta">
          <span>{item.deliverable_count} 个交付物</span>
          <span>{item.total_count} 个文件</span>
          {item.run_id ? (
            <a
              className="artifact-run-link"
              href={`${kernelBase.replace(/\/+$/, "")}/runs/${encodeURIComponent(item.run_id)}`}
              target="_blank"
              rel="noreferrer"
            >
              打开 Kernel 轨迹 ↗
            </a>
          ) : null}
        </div>
        {group.items.length > 1 ? (
          <div className="repeat-switch" role="group" aria-label={`${group.model} 轮次切换`}>
            {group.items.map((entry) => (
              <button
                key={entry.attempt_id}
                type="button"
                className={`btn btn-sm${entry.repeat === repeat ? " btn-primary" : ""}`}
                aria-pressed={entry.repeat === repeat}
                onClick={() => {
                  setRepeat(entry.repeat);
                  setSelectedPath("");
                }}
              >
                第 {entry.repeat + 1} 次
              </button>
            ))}
          </div>
        ) : null}
      </header>

      {item.error ? <div className="notice artifact-error">{item.error}</div> : null}

      <div className="artifact-files">
        {visibleFiles.length === 0 ? (
          <div className="artifact-preview-empty">本次没有产物文件。</div>
        ) : (
          visibleFiles.map((file) => (
            <div
              key={file.path}
              className={`artifact-file-row${
                selected?.path === file.path ? " artifact-file-row-active" : ""
              }`}
            >
              <button
                type="button"
                className="artifact-file-main"
                title={file.path}
                onClick={() => setSelectedPath(file.path)}
              >
                <span aria-hidden="true">{KIND_ICONS[file.kind] ?? "📄"}</span>
                <span className="artifact-file-name">{file.name}</span>
                <span className="artifact-file-size">{formatBytes(file.size_bytes)}</span>
                <span className="artifact-file-category">
                  {CATEGORY_LABELS[file.category] ?? file.category}
                </span>
              </button>
              <DownloadButton file={file} compact />
            </div>
          ))
        )}
        {noiseCount > 0 ? (
          <button
            className="btn btn-sm artifact-noise-toggle"
            type="button"
            aria-expanded={showNoise}
            onClick={() => setShowNoise((value) => !value)}
          >
            {showNoise ? "收起" : "展开"}构建/噪声文件 ({noiseCount})
          </button>
        ) : null}
      </div>

      <section className="artifact-preview" aria-label={`${group.model} 产物预览`}>
        <div className="artifact-preview-title">
          <span className="mono">{selected?.path ?? "无选中文件"}</span>
          {selected ? <Badge tone="muted">{selected.kind}</Badge> : null}
        </div>
        <ArtifactPreview file={selected} />
      </section>

      <section
        className="bug-panel"
        aria-label={`${group.model} 登记问题`}
        data-testid={`issue-panel-${group.model}`}
      >
        <div className="bug-panel-head">
          <strong>登记问题（Bug 列表）</strong>
          <IssueCountBadges counts={modelCounts} />
          <button
            className="btn btn-sm"
            type="button"
            onClick={() =>
              onEditSkill({
                attemptId: item.attempt_id,
                model: group.model,
                agent: item.agent,
                repeat: item.repeat,
                note: modelIssues.length
                  ? modelIssues
                      .map((issue) => `[${issue.severity}] ${issue.title}`)
                      .join("\n")
                  : "",
              })
            }
          >
            针对此问题改 Skill →
          </button>
        </div>

        {modelIssues.length ? (
          <ul className="bug-list" data-testid={`issue-list-${group.model}`}>
            {modelIssues.map((issue) => (
              <li
                key={issue.id}
                className={`bug-item${issue.status === "resolved" ? " bug-item-resolved" : ""}`}
                data-testid={`issue-item-${issue.id}`}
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
                  {issue.artifact_path ? (
                    <span className="bug-item-artifact mono">{issue.artifact_path}</span>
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
                    className="btn btn-sm bug-delete"
                    type="button"
                    onClick={() => void removeIssue(issue)}
                    aria-label={`删除问题 ${issue.title}`}
                  >
                    删除
                  </button>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <div className="bug-empty">还没有登记问题；发现几条就记几条，迭代后逐条划掉。</div>
        )}

        <form className="bug-form" onSubmit={(event) => void submitIssue(event)}>
          <div className="bug-sev-row" role="group" aria-label={`${group.model} 问题分级`}>
            {ISSUE_SEVERITIES.map((option) => (
              <button
                key={option}
                type="button"
                className={`bug-sev-btn bug-sev-${option.toLowerCase()}${
                  severity === option ? " bug-sev-active" : ""
                }`}
                aria-pressed={severity === option}
                onClick={() => setSeverity(option)}
              >
                {ISSUE_SEVERITY_LABELS[option]}
              </button>
            ))}
          </div>
          <input
            className="field-input bug-input"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void submitIssue();
              }
            }}
            placeholder="描述发现的问题，例如：漏写第 3 篇策论文 / 标题字号不统一"
            aria-label={`问题标题 ${group.model}`}
          />
          <div className="bug-form-row">
            <input
              className="field-input bug-input"
              value={detail}
              onChange={(event) => setDetail(event.target.value)}
              placeholder={
                selected
                  ? `补充详情（可选，自动关联 ${selected.path}）`
                  : "补充详情（可选）"
              }
              aria-label={`问题详情 ${group.model}`}
            />
            <button
              className="btn btn-sm btn-primary"
              type="submit"
              disabled={!title.trim() || saving}
            >
              {saving ? "正在登记…" : "+ 登记问题"}
            </button>
          </div>
        </form>
        {saveError ? (
          <div className="bug-error" role="alert">
            {saveError}
          </div>
        ) : null}
      </section>
    </article>
  );
}

export default function ArtifactCompareSection({
  benchmarkId,
  kernelBase,
  issues,
  onIssueCreated,
  onIssueUpdated,
  onIssueDeleted,
  onEditSkill,
}: ArtifactCompareSectionProps) {
  const [data, setData] = useState<BenchmarkArtifacts | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string> | null>(null);

  const load = useCallback(async () => {
    if (!benchmarkId) return;
    setLoading(true);
    try {
      const result = await api.getBenchmarkArtifacts(benchmarkId);
      setData({
        benchmark_id: result.benchmark_id || benchmarkId,
        items: (Array.isArray(result.items) ? result.items : []).map((item) => ({
          ...item,
          files: Array.isArray(item.files) ? item.files : [],
          error: errorTextOf(item.error),
        })),
      });
      setError(null);
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setLoading(false);
    }
  }, [benchmarkId]);

  useEffect(() => {
    void load();
  }, [load]);

  const groups = useMemo(() => groupArtifacts(data?.items ?? []), [data]);
  const activeKeys = selected ?? new Set(groups.map((group) => group.key));

  return (
    <div className="card artifact-compare" data-testid="artifact-compare">
      <div className="card-header">
        <div>
          <div className="card-title">产物并排对比 · Bug 登记</div>
          <div className="card-sub">
            直接对照各模型真实产物，把发现的问题按 P0 / P1 / P2 逐条登记；下次复测对比问题数量是否收敛。
          </div>
        </div>
        <div className="artifact-compare-head">
          <Badge tone={groups.length ? "blue" : "muted"}>
            {groups.length} 个模型 · {data?.items?.length ?? 0} 轮产物
          </Badge>
          <button className="btn btn-sm" type="button" onClick={() => void load()}>
            刷新产物
          </button>
        </div>
      </div>

      {loading ? (
        <div className="notice">正在读取各模型产物清单…</div>
      ) : error ? (
        <div className="notice" role="alert">
          产物清单暂不可用：{error}
          <div style={{ marginTop: 8 }}>
            <button className="btn btn-sm" type="button" onClick={() => void load()}>
              重试
            </button>
          </div>
        </div>
      ) : groups.length === 0 ? (
        <div className="notice">本次评测没有可对比的产物文件。</div>
      ) : (
        <>
          {groups.length > 3 ? (
            <div className="artifact-model-picker" role="group" aria-label="选择对比模型">
              <span className="card-sub">选择对比模型：</span>
              {groups.map((group) => {
                const checked = activeKeys.has(group.key);
                return (
                  <label
                    key={group.key}
                    className={`artifact-model-chip${checked ? " artifact-model-chip-on" : ""}`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      aria-label={`对比 ${group.model}`}
                      onChange={() => {
                        const next = new Set(activeKeys);
                        if (checked) next.delete(group.key);
                        else next.add(group.key);
                        setSelected(next);
                      }}
                    />
                    {group.model}
                  </label>
                );
              })}
            </div>
          ) : null}

          <div className="artifact-grid">
            {groups
              .filter((group) => activeKeys.has(group.key))
              .map((group) => (
                <ModelCard
                  key={group.key}
                  group={group}
                  kernelBase={kernelBase}
                  benchmarkId={benchmarkId}
                  issues={issues}
                  onIssueCreated={onIssueCreated}
                  onIssueUpdated={onIssueUpdated}
                  onIssueDeleted={onIssueDeleted}
                  onEditSkill={onEditSkill}
                />
              ))}
          </div>
          {activeKeys.size === 0 ? (
            <div className="notice">请至少勾选一个模型进行对比。</div>
          ) : null}
        </>
      )}
    </div>
  );
}