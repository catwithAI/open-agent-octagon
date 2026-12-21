import { useEffect, useMemo, useRef, useState } from "react";
import CodeMirror, { type ReactCodeMirrorProps } from "@uiw/react-codemirror";
import type { EditorView } from "@codemirror/view";
import type { Extension } from "@codemirror/state";
import { keymap } from "@codemirror/view";
import { markdown } from "@codemirror/lang-markdown";
import { python } from "@codemirror/lang-python";
import { json } from "@codemirror/lang-json";
import { yaml } from "@codemirror/lang-yaml";
import { javascript } from "@codemirror/lang-javascript";
import { html } from "@codemirror/lang-html";
import { css } from "@codemirror/lang-css";
import { oneDark } from "@codemirror/theme-one-dark";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { buildDualDiff } from "../lib/diff";

export type EditorMode = "edit" | "preview" | "diff";

export const EDITOR_MODE_LABELS: Record<EditorMode, string> = {
  edit: "编辑源码",
  preview: "Markdown 预览",
  diff: "并排 Diff",
};

export interface CursorPosition {
  line: number;
  column: number;
  /** 1-based 列号别名，便于状态栏直接读取。 */
  col: number;
  /** 文档总行数。 */
  lines: number;
}

export interface RevealTarget {
  line: number;
  /** 每次点击同一行时也要能重新定位。 */
  nonce: number;
}

function extensionOf(path: string): string {
  const name = path.split("/").pop() ?? path;
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "";
}

export function isMarkdownPath(path: string): boolean {
  return ["md", "markdown", "mdx"].includes(extensionOf(path));
}

/** 状态栏右侧展示的语言名。 */
export function languageLabel(path: string): string {
  switch (extensionOf(path)) {
    case "md":
    case "markdown":
    case "mdx":
      return "Markdown";
    case "py":
    case "pyi":
      return "Python";
    case "json":
    case "jsonc":
      return "JSON";
    case "yaml":
    case "yml":
      return "YAML";
    case "ts":
    case "tsx":
    case "js":
    case "jsx":
    case "mjs":
    case "cjs":
      return "JavaScript";
    case "html":
    case "htm":
      return "HTML";
    case "css":
    case "scss":
      return "CSS";
    case "xml":
    case "xsd":
      return "XML";
    case "sh":
    case "bash":
    case "zsh":
      return "Shell";
    default:
      return "Plain Text";
  }
}

function languageExtension(path: string): Extension | null {
  switch (extensionOf(path)) {
    case "md":
    case "markdown":
    case "mdx":
      return markdown();
    case "py":
    case "pyi":
      return python();
    case "json":
    case "jsonc":
      return json();
    case "yaml":
    case "yml":
      return yaml();
    case "js":
    case "jsx":
    case "mjs":
    case "cjs":
    case "ts":
    case "tsx":
      return javascript({ jsx: true, typescript: extensionOf(path).startsWith("t") });
    case "html":
    case "htm":
      return html();
    case "css":
    case "scss":
      return css();
    default:
      return null;
  }
}

function currentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function useDocumentTheme(): "light" | "dark" {
  const [theme, setTheme] = useState<"light" | "dark">(currentTheme);

  useEffect(() => {
    if (typeof MutationObserver === "undefined") return;
    const observer = new MutationObserver(() => setTheme(currentTheme()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    setTheme(currentTheme());
    return () => observer.disconnect();
  }, []);

  return theme;
}

function isModifiedKey(event: KeyboardEvent): boolean {
  return (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s";
}

export interface SkillCodeEditorProps {
  path: string;
  value: string;
  baseValue?: string;
  encoding?: string;
  onChange: (value: string) => void;
  onSaveShortcut?: () => void;
  height?: string;
  minHeight?: number;
  readOnly?: boolean;
  /** 受控模式：由外部 Tab 栏统一管理「源码 / 预览 / Diff」。 */
  mode?: EditorMode;
  onModeChange?: (mode: EditorMode) => void;
  /** `mode` 的语义化别名（受控 viewMode），两者等价。 */
  viewMode?: EditorMode;
  onViewModeChange?: (mode: EditorMode) => void;
  /** IDE 模式下 Tab 栏已承担文件名与模式切换，隐藏内置标题栏。 */
  hideToolbar?: boolean;
  /** `hideToolbar` 的语义化别名。 */
  hideHeader?: boolean;
  /** 填满父容器剩余高度（`height: 100%`），不再写死 420px。 */
  fillHeight?: boolean;
  /** `fillHeight` 的语义化别名。 */
  fillContainer?: boolean;
  fullHeight?: boolean;
  /** 上报光标位置给状态栏。 */
  onCursorChange?: (position: CursorPosition) => void;
  /** 全局搜索命中后定位到指定行。 */
  revealLine?: RevealTarget | null;
}

export default function SkillCodeEditor({
  path,
  value,
  baseValue = "",
  encoding,
  onChange,
  onSaveShortcut,
  height = "420px",
  minHeight = 320,
  readOnly = false,
  mode: modeProp,
  onModeChange,
  viewMode,
  onViewModeChange,
  hideToolbar: hideToolbarProp = false,
  hideHeader = false,
  fillHeight: fillHeightProp = false,
  fillContainer = false,
  fullHeight = false,
  onCursorChange,
  revealLine = null,
}: SkillCodeEditorProps) {
  const markdownFile = isMarkdownPath(path);
  const binary = encoding === "base64";
  // 同时兼容 mode / viewMode、hideToolbar / hideHeader、fillHeight / fillContainer。
  const controlledMode = viewMode ?? modeProp;
  const notifyModeChange =
    viewMode !== undefined ? onViewModeChange : onModeChange;
  const hideToolbar = hideToolbarProp || hideHeader;
  const fillHeight = fillHeightProp || fillContainer || fullHeight;
  const [innerMode, setInnerMode] = useState<EditorMode>(controlledMode ?? "edit");
  const mode = controlledMode ?? innerMode;
  const theme = useDocumentTheme();
  const [diffRows, setDiffRows] = useState(() => buildDualDiff(baseValue, value));
  const saveRef = useRef(onSaveShortcut);
  const cursorRef = useRef(onCursorChange);
  const viewRef = useRef<EditorView | null>(null);
  const [viewTick, setViewTick] = useState(0);

  useEffect(() => {
    saveRef.current = onSaveShortcut;
  }, [onSaveShortcut]);

  useEffect(() => {
    cursorRef.current = onCursorChange;
  }, [onCursorChange]);

  useEffect(() => {
    if (controlledMode === undefined) setInnerMode("edit");
  }, [path, controlledMode]);

  useEffect(() => {
    if (mode === "diff") setDiffRows(buildDualDiff(baseValue, value));
  }, [mode, baseValue, value]);

  // 全局搜索点击命中行 → 滚动定位并选中该行。
  useEffect(() => {
    const view = viewRef.current;
    if (!view || !revealLine || mode !== "edit") return;
    const lineNumber = Math.min(
      Math.max(1, revealLine.line),
      Math.max(1, view.state.doc.lines),
    );
    const line = view.state.doc.line(lineNumber);
    view.dispatch({
      selection: { anchor: line.from, head: line.to },
      scrollIntoView: true,
    });
    view.focus();
  }, [revealLine, mode, viewTick]);

  function changeMode(next: EditorMode) {
    if (next === "preview" && !markdownFile) return;
    notifyModeChange?.(next);
    if (controlledMode === undefined) setInnerMode(next);
  }

  function reportCursor(view: EditorView) {
    const head = view.state.selection.main.head;
    const line = view.state.doc.lineAt(head);
    const column = head - line.from + 1;
    cursorRef.current?.({
      line: line.number,
      column,
      col: column,
      lines: view.state.doc.lines,
    });
  }

  const extensions = useMemo<Extension[]>(() => {
    const list: Extension[] = [
      keymap.of([
        {
          key: "Tab",
          preventDefault: true,
          run: (view) => {
            view.dispatch(view.state.replaceSelection("  "));
            return true;
          },
        },
        {
          key: "Shift-Tab",
          preventDefault: true,
          run: (view) => {
            const selection = view.state.selection.main;
            const line = view.state.doc.lineAt(selection.from);
            const text = line.text;
            if (!text.startsWith("  ")) return true;
            view.dispatch({
              changes: { from: line.from, to: line.from + 2, insert: "" },
            });
            return true;
          },
        },
        {
          key: "Mod-s",
          preventDefault: true,
          run: () => {
            saveRef.current?.();
            return true;
          },
        },
      ]),
    ];
    const language = languageExtension(path);
    if (language) list.push(language);
    return list;
  }, [path]);

  const basicSetup = useMemo<ReactCodeMirrorProps["basicSetup"]>(
    () => ({
      lineNumbers: true,
      foldGutter: true,
      highlightActiveLine: true,
      highlightActiveLineGutter: true,
      searchKeymap: true,
      autocompletion: false,
    }),
    [],
  );

  if (binary) {
    return (
      <div className={`editor-shell${fillHeight ? " editor-shell-fill" : ""}`}>
        <div className="notice" data-testid="binary-notice">
          该文件是二进制内容（encoding=base64），只读不可在线编辑。请下载后使用本地工具修改。
        </div>
      </div>
    );
  }

  return (
    <div
      className={`editor-shell${fillHeight ? " editor-shell-fill" : ""}`}
      data-testid="skill-code-editor"
    >
      {hideToolbar ? null : (
        <div className="editor-toolbar">
          <div className="editor-modes" role="tablist" aria-label="编辑器模式">
            {(Object.keys(EDITOR_MODE_LABELS) as EditorMode[]).map((item) => {
              const disabled = item === "preview" && !markdownFile;
              return (
                <button
                  key={item}
                  type="button"
                  role="tab"
                  aria-selected={mode === item}
                  disabled={disabled}
                  className={`editor-mode${mode === item ? " editor-mode-active" : ""}`}
                  title={disabled ? "仅 Markdown 文件支持预览" : undefined}
                  onClick={() => changeMode(item)}
                >
                  {EDITOR_MODE_LABELS[item]}
                </button>
              );
            })}
          </div>
          <span className="editor-shortcut">
            {fillHeight ? "Cmd/Ctrl+S 保存" : "Cmd/Ctrl+S 保存 · Cmd/Ctrl+F 搜索替换"}
          </span>
        </div>
      )}

      {mode === "edit" ? (
        <div
          className={`editor-surface${fillHeight ? " editor-surface-fill" : ""}`}
          role="group"
          aria-label={`代码编辑器 ${path}`}
          onKeyDown={(event) => {
            if (isModifiedKey(event.nativeEvent)) {
              event.preventDefault();
              onSaveShortcut?.();
            }
          }}
        >
          <CodeMirror
            value={value}
            height={fillHeight ? "100%" : height}
            minHeight={fillHeight ? undefined : `${minHeight}px`}
            theme={theme === "dark" ? oneDark : "light"}
            extensions={extensions}
            basicSetup={basicSetup}
            editable={!readOnly}
            onChange={(next) => onChange(next)}
            onCreateEditor={(view) => {
              viewRef.current = view;
              setViewTick((tick) => tick + 1);
              reportCursor(view);
            }}
            onUpdate={(update) => {
              if (update.selectionSet || update.docChanged) {
                reportCursor(update.view);
              }
            }}
            className="skill-codemirror"
          />
        </div>
      ) : null}

      {mode === "preview" ? (
        markdownFile ? (
          <div
            className={`markdown-preview${fillHeight ? " markdown-preview-fill" : ""}`}
            data-testid="markdown-preview"
          >
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{value}</ReactMarkdown>
          </div>
        ) : (
          <div className="notice">当前文件不是 Markdown，无法预览；请切回「编辑源码」。</div>
        )
      ) : null}

      {mode === "diff" ? (
        <div
          className={`dual-diff${fillHeight ? " dual-diff-fill" : ""}`}
          data-testid="dual-diff"
        >
          <div className="dual-diff-head">
            <span>基准快照</span>
            <span>当前编辑内容</span>
          </div>
          {diffRows.length === 0 || diffRows.every((row) => row.kind === "same") ? (
            <div className="notice">与基准快照没有差异。</div>
          ) : (
            <div className="dual-diff-body">
              <div className="dual-diff-column">
                {diffRows.map((row, index) => (
                  <div
                    key={`left-${index}`}
                    className={`dual-diff-line${
                      row.kind === "removed" || row.kind === "changed" ? " dual-diff-del" : ""
                    }`}
                  >
                    {row.left === null ? "" : row.left || " "}
                  </div>
                ))}
              </div>
              <div className="dual-diff-column">
                {diffRows.map((row, index) => (
                  <div
                    key={`right-${index}`}
                    className={`dual-diff-line${
                      row.kind === "added" || row.kind === "changed" ? " dual-diff-add" : ""
                    }`}
                  >
                    {row.right === null ? "" : row.right || " "}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}