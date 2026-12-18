import { useState } from 'react';
import type {
  ArtifactPreviewBlock,
  ArtifactPreviewContent,
  ArtifactPreviewElement,
  ArtifactPreviewRun,
  ArtifactPreviewSheet,
  ArtifactPreviewSlide,
} from '../../api/types';

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function slideAspect(content: ArtifactPreviewContent): number {
  if (typeof content.aspect_ratio === 'number' && content.aspect_ratio > 0) {
    return content.aspect_ratio;
  }
  if (
    typeof content.width === 'number' &&
    typeof content.height === 'number' &&
    content.height > 0
  ) {
    return content.width / content.height;
  }
  return 16 / 9;
}

function SlideElement({
  element,
  thumb,
}: {
  element: ArtifactPreviewElement;
  thumb: boolean;
}) {
  const style: React.CSSProperties = {
    position: 'absolute',
    left: `${(element.x ?? 0) * 100}%`,
    top: `${(element.y ?? 0) * 100}%`,
    width: `${(element.width ?? 0) * 100}%`,
    height: `${(element.height ?? 0) * 100}%`,
    overflow: 'hidden',
  };

  if (element.kind === 'image' && element.data_uri) {
    return (
      <div style={style}>
        <img
          src={element.data_uri}
          alt=""
          style={{ width: '100%', height: '100%', objectFit: 'contain' }}
        />
      </div>
    );
  }

  if (element.kind === 'table' && element.rows) {
    return (
      <div style={style}>
        <table className="rd-slide-table">
          <tbody>
            {element.rows.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => (
                  <td key={cellIndex}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (element.kind === 'text' && element.text) {
    return (
      <div
        style={{
          ...style,
          fontFamily: 'var(--sans)',
          fontSize: element.font_size
            ? `${Math.max(thumb ? 3 : 8, element.font_size * (thumb ? 0.24 : 1))}pt`
            : thumb
              ? '3pt'
              : '12px',
          lineHeight: 1.3,
          color: '#0f172a',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          background: element.fill ?? undefined,
          padding: thumb ? 1 : 4,
        }}
      >
        {element.text}
      </div>
    );
  }

  return null;
}

function SlideCanvas({
  slide,
  content,
  thumb = false,
}: {
  slide: ArtifactPreviewSlide;
  content: ArtifactPreviewContent;
  thumb?: boolean;
}) {
  const aspectRatio = slideAspect(content);
  return (
    <div
      className={thumb ? 'rd-pptx-thumb-canvas' : 'rd-pptx-slide-canvas'}
      style={{ aspectRatio: String(aspectRatio) }}
    >
      {slide.rendered_image_data_uri ? (
        <img
          src={slide.rendered_image_data_uri}
          alt={`第 ${slide.number} 页`}
          style={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }}
        />
      ) : (
        <>
          {(slide.elements ?? []).map((element, index) => (
            <SlideElement key={index} element={element} thumb={thumb} />
          ))}
          {(slide.elements ?? []).length === 0 ? (
            <div className="rd-pptx-empty-slide">第 {slide.number} 页 · 暂无可渲染元素</div>
          ) : null}
        </>
      )}
    </div>
  );
}

function PresentationPreview({ content }: { content: ArtifactPreviewContent }) {
  const slides = content.slides ?? [];
  const [index, setIndex] = useState(0);
  const [zoom, setZoom] = useState(100);

  if (slides.length === 0) {
    return <p className="small muted">该演示文稿没有可预览的幻灯片。</p>;
  }

  const current = Math.max(0, Math.min(index, slides.length - 1));
  const slide = slides[current];

  return (
    <div className="rd-stack-sm">
      <div className="rd-pptx-toolbar">
        <div className="rd-pptx-ctrl-group">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            disabled={current === 0}
            onClick={() => setIndex(Math.max(0, current - 1))}
          >
            上一页
          </button>
          <span className="small mono num" style={{ padding: '0 6px' }}>
            {current + 1} / {slides.length}
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            disabled={current >= slides.length - 1}
            onClick={() => setIndex(Math.min(slides.length - 1, current + 1))}
          >
            下一页
          </button>
        </div>
        <div className="rd-pptx-ctrl-group">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setZoom(Math.max(65, zoom - 15))}
          >
            －
          </button>
          <span className="small mono num">{zoom}%</span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setZoom(Math.min(145, zoom + 15))}
          >
            ＋
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setZoom(100)}>
            重置
          </button>
        </div>
      </div>

      <div className="rd-pptx-stage-wrap">
        <div className="rd-pptx-thumbs" role="tablist" aria-label="幻灯片缩略图">
          {slides.map((item, slideIndex) => (
            <button
              key={item.number}
              type="button"
              className={`rd-pptx-thumb-btn${slideIndex === current ? ' is-active' : ''}`}
              onClick={() => setIndex(slideIndex)}
              aria-label={`第 ${item.number} 页`}
            >
              <span className="rd-pptx-thumb-num">{item.number}</span>
              <SlideCanvas slide={item} content={content} thumb />
            </button>
          ))}
        </div>
        <div className="rd-stack-sm">
          <div className="rd-pptx-stage-viewport">
            <div
              className="rd-pptx-slide-shell"
              style={{
                width: `min(100%, ${Math.round(720 * (zoom / 100))}px)`,
                minWidth: zoom > 100 ? `${Math.round(720 * (zoom / 100))}px` : undefined,
              }}
            >
              <SlideCanvas slide={slide} content={content} />
            </div>
          </div>
          {slide.notes ? (
            <details className="rd-pptx-notes">
              <summary>演讲者备注（第 {slide.number} 页）</summary>
              <p>{slide.notes}</p>
            </details>
          ) : null}
        </div>
      </div>
      {content.truncated ? (
        <p className="small muted">预览已截断，仅展示前 {slides.length} 页。</p>
      ) : null}
    </div>
  );
}

function Runs({ runs }: { runs: ArtifactPreviewRun[] | undefined }) {
  if (!runs || runs.length === 0) return null;
  return (
    <>
      {runs.map((run, index) => {
        let node: React.ReactNode = run.text;
        if (run.bold) node = <strong>{node}</strong>;
        if (run.italic) node = <em>{node}</em>;
        if (run.href) {
          node = (
            <a href={run.href} target="_blank" rel="noreferrer">
              {node}
            </a>
          );
        }
        return <span key={index}>{node}</span>;
      })}
    </>
  );
}

function DocumentBlock({ block }: { block: ArtifactPreviewBlock }) {
  if (block.kind === 'table' && block.rows) {
    return (
      <table className="rd-csv-table">
        <tbody>
          {block.rows.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.map((cell, cellIndex) => (
                <td key={cellIndex}>
                  {cell.text ||
                    (cell.blocks ?? []).map((inner, innerIndex) => (
                      <span key={innerIndex}>{inner.text}</span>
                    ))}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  const content = (
    <Runs runs={block.runs} />
  );

  if (block.heading) {
    const headingText = block.text || '';
    if (block.heading <= 1) return <h1>{headingText}</h1>;
    if (block.heading === 2) return <h2>{headingText}</h2>;
    if (block.heading === 3) return <h3>{headingText}</h3>;
    return <h4>{headingText}</h4>;
  }
  if (block.list_item) {
    return <li>{content || block.text}</li>;
  }
  return <p>{content || block.text}</p>;
}

function DocumentPreview({ content }: { content: ArtifactPreviewContent }) {
  const blocks = content.blocks ?? [];
  if (blocks.length === 0) {
    return <p className="small muted">该文档没有可预览的正文。</p>;
  }
  return (
    <div className="rd-doc-view">
      {blocks.map((block, index) => (
        <DocumentBlock key={index} block={block} />
      ))}
      {content.headers && content.headers.length > 0 ? (
        <details className="rd-pptx-notes">
          <summary>页眉内容</summary>
          {content.headers.map((block, index) => (
            <DocumentBlock key={index} block={block} />
          ))}
        </details>
      ) : null}
      {content.footers && content.footers.length > 0 ? (
        <details className="rd-pptx-notes">
          <summary>页脚内容</summary>
          {content.footers.map((block, index) => (
            <DocumentBlock key={index} block={block} />
          ))}
        </details>
      ) : null}
      {content.truncated ? <p className="small muted">预览已截断。</p> : null}
    </div>
  );
}

function sheetColumns(sheet: ArtifactPreviewSheet): number {
  let columns = 0;
  for (const row of sheet.rows) {
    for (const cell of row.cells) {
      columns = Math.max(columns, cell.column);
    }
  }
  return Math.min(columns, 24);
}

function WorkbookPreview({ content }: { content: ArtifactPreviewContent }) {
  const sheets = content.sheets ?? [];
  const [active, setActive] = useState(0);
  if (sheets.length === 0) {
    return <p className="small muted">该工作簿没有可预览的工作表。</p>;
  }
  const sheet = sheets[Math.max(0, Math.min(active, sheets.length - 1))];
  const columns = Math.max(1, sheetColumns(sheet));
  const visibleRows = sheet.rows.slice(0, 60);
  const headerCells = Array.from({ length: columns }, (_, index) => index + 1);

  return (
    <div className="rd-stack-sm">
      {sheets.length > 1 ? (
        <div className="rd-sheet-tabs" role="tablist" aria-label="工作表">
          {sheets.map((item, index) => (
            <button
              key={item.name}
              type="button"
              role="tab"
              aria-selected={index === active}
              className={`rd-sheet-tab${index === active ? ' is-active' : ''}`}
              onClick={() => setActive(index)}
            >
              {item.name}
            </button>
          ))}
        </div>
      ) : null}
      <div className="rd-sheet-wrap">
        <table className="rd-sheet-table">
          <thead>
            <tr>
              <th className="rd-sheet-rownum" />
              {headerCells.map((column) => (
                <th key={column}>{column}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((row) => {
              const byColumn = new Map<number, ArtifactPreviewSheet['rows'][number]['cells'][number]>();
              for (const cell of row.cells) byColumn.set(cell.column, cell);
              return (
                <tr key={row.index} className={row.hidden ? 'is-hidden' : ''}>
                  <th className="rd-sheet-rownum">{row.index}</th>
                  {headerCells.map((column) => {
                    const cell = byColumn.get(column);
                    const value = displayValue(cell?.display_value ?? cell?.value);
                    return (
                      <td key={column} title={cell?.formula ? `公式：${cell.formula}` : cell?.ref}>
                        {value}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {sheet.truncated || visibleRows.length < sheet.rows.length || content.truncated ? (
        <p className="small muted">
          预览已截断，仅展示前 {visibleRows.length} 行、{columns} 列。
        </p>
      ) : null}
    </div>
  );
}

export function OfficePreview({ content }: { content: ArtifactPreviewContent }) {
  const kind = content.kind ?? '';
  if (kind === 'presentation') return <PresentationPreview content={content} />;
  if (kind === 'document') return <DocumentPreview content={content} />;
  if (kind === 'workbook') return <WorkbookPreview content={content} />;
  return <p className="small muted">该文件没有可识别的结构化预览内容。</p>;
}