import { useMemo, useState, type ReactNode } from "react";
import { useCopy } from "./common";

export interface SideBySideDiffProps {
  unifiedDiff?: string | null;
  leftText?: string;
  rightText?: string;
  leftTitle?: string;
  rightTitle?: string;
  filename?: string;
  defaultMode?: "split" | "unified";
  emptyMessage?: string;
}

type LineKind = "context" | "added" | "removed" | "hunk" | "plain";

interface UnifiedRow {
  kind: LineKind;
  leftNum: number | null;
  rightNum: number | null;
  text: string;
}

interface SplitRow {
  kind: "pair" | "hunk" | "plain";
  hunkText?: string;
  left?: { num: number | null; text: string; kind: "context" | "removed" | "empty" };
  right?: { num: number | null; text: string; kind: "context" | "added" | "empty" };
}

interface ParsedDiff {
  splitRows: SplitRow[];
  unifiedRows: UnifiedRow[];
  added: number;
  removed: number;
  isStructured: boolean;
}

function highlightInline(text: string): ReactNode {
  if (!text) return "";
  const tokenRegex = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:true|false|null|None|True|False)\b)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  const parts: ReactNode[] = [];
  let key = 0;

  while ((match = tokenRegex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    const cls =
      token.startsWith('"') || token.startsWith("'") ? "se-tok-string" : "se-tok-keyword";
    parts.push(
      <span key={key++} className={cls}>
        {token}
      </span>
    );
    lastIndex = match.index + token.length;
  }

  if (parts.length === 0) return text;
  if (lastIndex < text.length) parts.push(text.slice(lastIndex));
  return parts;
}

function highlightCodeLine(line: string): ReactNode {
  if (!line) return "";
  if (/^\s*---\s*$/.test(line)) {
    return <span className="se-tok-meta">{line}</span>;
  }
  if (/^\s*#{1,6}\s+/.test(line)) {
    return <span className="se-tok-heading">{line}</span>;
  }
  if (/^\s*(?:\/\/|#)\s*/.test(line)) {
    return <span className="se-tok-comment">{line}</span>;
  }
  const kvMatch = /^(\s*)("(?:[^"\\]|\\.)+"|[A-Za-z0-9_.-]+)(\s*:\s*)(.*)$/.exec(line);
  if (kvMatch) {
    return (
      <>
        {kvMatch[1]}
        <span className="se-tok-key">{kvMatch[2]}</span>
        {kvMatch[3]}
        {highlightInline(kvMatch[4])}
      </>
    );
  }
  return highlightInline(line);
}

function buildSplitRows(unifiedRows: UnifiedRow[], isStructured: boolean): SplitRow[] {
  const splitRows: SplitRow[] = [];
  let i = 0;

  while (i < unifiedRows.length) {
    const row = unifiedRows[i];
    if (row.kind === "hunk") {
      splitRows.push({ kind: "hunk", hunkText: row.text });
      i++;
      continue;
    }
    if (row.kind === "plain") {
      splitRows.push({ kind: "plain", hunkText: row.text });
      i++;
      continue;
    }
    if (row.kind === "context") {
      splitRows.push({
        kind: "pair",
        left: { num: row.leftNum, text: row.text, kind: "context" },
        right: { num: row.rightNum, text: row.text, kind: "context" },
      });
      i++;
      continue;
    }

    const removedBatch: UnifiedRow[] = [];
    const addedBatch: UnifiedRow[] = [];
    while (i < unifiedRows.length && unifiedRows[i].kind === "removed") {
      removedBatch.push(unifiedRows[i++]);
    }
    while (i < unifiedRows.length && unifiedRows[i].kind === "added") {
      addedBatch.push(unifiedRows[i++]);
    }

    const count = Math.max(removedBatch.length, addedBatch.length);
    for (let j = 0; j < count; j++) {
      const leftItem = removedBatch[j];
      const rightItem = addedBatch[j];
      splitRows.push({
        kind: "pair",
        left: leftItem
          ? { num: leftItem.leftNum, text: leftItem.text, kind: "removed" }
          : { num: null, text: "", kind: "empty" },
        right: rightItem
          ? { num: rightItem.rightNum, text: rightItem.text, kind: "added" }
          : { num: null, text: "", kind: "empty" },
      });
    }
  }

  return isStructured ? splitRows : splitRows;
}

function parseUnifiedDiffString(diff: string): ParsedDiff {
  const lines = diff.replace(/\r\n?/g, "\n").split("\n");
  const hasHunkOrHeaders = lines.some(
    (line) =>
      line.startsWith("@@ ") ||
      line.startsWith("--- ") ||
      line.startsWith("+++ ") ||
      /^[+-]/.test(line)
  );

  if (!hasHunkOrHeaders) {
    const unifiedRows: UnifiedRow[] = lines.map((text) => ({
      kind: "plain",
      leftNum: null,
      rightNum: null,
      text,
    }));
    return {
      splitRows: buildSplitRows(unifiedRows, false),
      unifiedRows,
      added: 0,
      removed: 0,
      isStructured: false,
    };
  }

  const unifiedRows: UnifiedRow[] = [];
  let leftNum = 1;
  let rightNum = 1;
  let added = 0;
  let removed = 0;

  for (const line of lines) {
    if (line.startsWith("--- ") || line.startsWith("+++ ")) {
      continue;
    }
    if (line.startsWith("@@ ")) {
      const match = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
      if (match) {
        leftNum = Number(match[1]);
        rightNum = Number(match[2]);
      }
      unifiedRows.push({ kind: "hunk", leftNum: null, rightNum: null, text: line });
      continue;
    }
    if (line.startsWith("+")) {
      added++;
      unifiedRows.push({ kind: "added", leftNum: null, rightNum: rightNum++, text: line.slice(1) });
      continue;
    }
    if (line.startsWith("-")) {
      removed++;
      unifiedRows.push({ kind: "removed", leftNum: leftNum++, rightNum: null, text: line.slice(1) });
      continue;
    }
    if (line.startsWith(" ")) {
      unifiedRows.push({
        kind: "context",
        leftNum: leftNum++,
        rightNum: rightNum++,
        text: line.slice(1),
      });
      continue;
    }
    if (line === "\\ No newline at end of file") {
      unifiedRows.push({ kind: "hunk", leftNum: null, rightNum: null, text: line });
      continue;
    }
    unifiedRows.push({
      kind: "context",
      leftNum: leftNum++,
      rightNum: rightNum++,
      text: line,
    });
  }

  return {
    splitRows: buildSplitRows(unifiedRows, true),
    unifiedRows,
    added,
    removed,
    isStructured: true,
  };
}

function diffTwoTexts(leftText: string, rightText: string): ParsedDiff {
  const leftLines = leftText.length === 0 ? [] : leftText.replace(/\r\n?/g, "\n").split("\n");
  const rightLines = rightText.length === 0 ? [] : rightText.replace(/\r\n?/g, "\n").split("\n");

  const unifiedRows: UnifiedRow[] = [];
  let added = 0;
  let removed = 0;

  // Use LCS for reasonable file sizes; fall back to linear alignment for very large files.
  if (leftLines.length * rightLines.length <= 250000) {
    const m = leftLines.length;
    const n = rightLines.length;
    const dp: Int32Array[] = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));

    for (let i = m - 1; i >= 0; i--) {
      for (let j = n - 1; j >= 0; j--) {
        if (leftLines[i] === rightLines[j]) {
          dp[i][j] = dp[i + 1][j + 1] + 1;
        } else {
          dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
        }
      }
    }

    let i = 0;
    let j = 0;
    while (i < m && j < n) {
      if (leftLines[i] === rightLines[j]) {
        unifiedRows.push({
          kind: "context",
          leftNum: i + 1,
          rightNum: j + 1,
          text: leftLines[i],
        });
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        removed++;
        unifiedRows.push({
          kind: "removed",
          leftNum: i + 1,
          rightNum: null,
          text: leftLines[i],
        });
        i++;
      } else {
        added++;
        unifiedRows.push({
          kind: "added",
          leftNum: null,
          rightNum: j + 1,
          text: rightLines[j],
        });
        j++;
      }
    }
    while (i < m) {
      removed++;
      unifiedRows.push({ kind: "removed", leftNum: i + 1, rightNum: null, text: leftLines[i] });
      i++;
    }
    while (j < n) {
      added++;
      unifiedRows.push({ kind: "added", leftNum: null, rightNum: j + 1, text: rightLines[j] });
      j++;
    }
  } else {
    const maxLen = Math.max(leftLines.length, rightLines.length);
    for (let i = 0; i < maxLen; i++) {
      const a = leftLines[i];
      const b = rightLines[i];
      if (a === b && a !== undefined) {
        unifiedRows.push({ kind: "context", leftNum: i + 1, rightNum: i + 1, text: a });
      } else {
        if (a !== undefined) {
          removed++;
          unifiedRows.push({ kind: "removed", leftNum: i + 1, rightNum: null, text: a });
        }
        if (b !== undefined) {
          added++;
          unifiedRows.push({ kind: "added", leftNum: null, rightNum: i + 1, text: b });
        }
      }
    }
  }

  return {
    splitRows: buildSplitRows(unifiedRows, true),
    unifiedRows,
    added,
    removed,
    isStructured: true,
  };
}

export function SideBySideDiff({
  unifiedDiff,
  leftText,
  rightText,
  leftTitle,
  rightTitle,
  filename,
  defaultMode = "split",
  emptyMessage,
}: SideBySideDiffProps) {
  const c = useCopy();
  const [mode, setMode] = useState<"split" | "unified">(defaultMode);

  const parsed = useMemo<ParsedDiff | null>(() => {
    if (unifiedDiff !== undefined) {
      if (!unifiedDiff) return null;
      return parseUnifiedDiffString(unifiedDiff);
    }
    if (leftText !== undefined || rightText !== undefined) {
      return diffTwoTexts(leftText ?? "", rightText ?? "");
    }
    return null;
  }, [unifiedDiff, leftText, rightText]);

  if (!parsed || parsed.unifiedRows.length === 0) {
    return (
      <p className="se-diff-empty">
        {emptyMessage ?? c("没有文本差异", "No text difference")}
      </p>
    );
  }

  return (
    <div className="se-diff" data-diff-mode={mode}>
      <div className="se-diff-header">
        <div className="se-diff-meta">
          {filename && <strong className="se-diff-filename">{filename}</strong>}
          {parsed.isStructured && (
            <span className="se-diff-stats">
              <span className="se-diff-stat-add">+{parsed.added}</span>{" "}
              <span className="se-diff-stat-del">-{parsed.removed}</span>
            </span>
          )}
        </div>
        <div className="se-diff-mode-toggle" role="group" aria-label={c("差异视图模式", "Diff view mode")}>
          <button
            type="button"
            aria-pressed={mode === "split"}
            onClick={() => setMode("split")}
          >
            {c("并排视图", "Split")}
          </button>
          <button
            type="button"
            aria-pressed={mode === "unified"}
            onClick={() => setMode("unified")}
          >
            {c("统一视图", "Unified")}
          </button>
        </div>
      </div>

      {!parsed.isStructured ? (
        <pre className="se-diff-plain">
          {parsed.unifiedRows.map((row) => row.text).join("\n")}
        </pre>
      ) : mode === "split" ? (
        <div className="se-diff-scroll">
          <table className="se-diff-table se-diff-split">
            {(leftTitle || rightTitle) && (
              <thead>
                <tr>
                  <th colSpan={2}>{leftTitle ?? c("基准", "Before")}</th>
                  <th colSpan={2}>{rightTitle ?? c("对照", "After")}</th>
                </tr>
              </thead>
            )}
            <tbody>
              {parsed.splitRows.map((row, index) => {
                if (row.kind === "hunk" || row.kind === "plain") {
                  return (
                    <tr key={index} className="se-diff-row-hunk">
                      <td colSpan={4} className="se-diff-hunk">
                        {row.hunkText}
                      </td>
                    </tr>
                  );
                }
                const left = row.left!;
                const right = row.right!;
                return (
                  <tr key={index}>
                    <td className={`se-diff-num se-diff-cell-${left.kind}`}>
                      {left.num ?? ""}
                    </td>
                    <td className={`se-diff-code se-diff-cell-${left.kind}`}>
                      {left.kind === "removed" && (
                        <span className="se-diff-marker" aria-hidden="true">
                          -
                        </span>
                      )}
                      <span>{highlightCodeLine(left.text)}</span>
                    </td>
                    <td className={`se-diff-num se-diff-cell-${right.kind}`}>
                      {right.num ?? ""}
                    </td>
                    <td className={`se-diff-code se-diff-cell-${right.kind}`}>
                      {right.kind === "added" && (
                        <span className="se-diff-marker" aria-hidden="true">
                          +
                        </span>
                      )}
                      <span>{highlightCodeLine(right.text)}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="se-diff-scroll">
          <table className="se-diff-table se-diff-unified">
            <tbody>
              {parsed.unifiedRows.map((row, index) => {
                if (row.kind === "hunk") {
                  return (
                    <tr key={index} className="se-diff-row-hunk">
                      <td colSpan={3} className="se-diff-hunk">
                        {row.text}
                      </td>
                    </tr>
                  );
                }
                const marker = row.kind === "added" ? "+" : row.kind === "removed" ? "-" : " ";
                return (
                  <tr key={index} className={`se-diff-row-${row.kind}`}>
                    <td className="se-diff-num">{row.leftNum ?? ""}</td>
                    <td className="se-diff-num">{row.rightNum ?? ""}</td>
                    <td className={`se-diff-code se-diff-cell-${row.kind}`}>
                      <span className="se-diff-marker" aria-hidden="true">
                        {marker}
                      </span>
                      <span>{highlightCodeLine(row.text)}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
