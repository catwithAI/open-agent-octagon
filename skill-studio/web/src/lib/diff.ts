import type { SnapshotFile } from "../api/types";

export type DiffLineKind = "add" | "del" | "ctx" | "file";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

export function filesToMap(files: SnapshotFile[] | undefined): Map<string, SnapshotFile> {
  const map = new Map<string, SnapshotFile>();
  for (const file of files ?? []) {
    if (file && typeof file.path === "string") map.set(file.path, file);
  }
  return map;
}

function splitLines(content: string): string[] {
  return content.replace(/\r\n/g, "\n").split("\n");
}

/** 经典 LCS 行级 diff，足以支撑 SKILL.md / 脚本的本地实时对比。 */
function diffLines(left: string[], right: string[]): DiffLine[] {
  const rows = left.length;
  const cols = right.length;
  const table: number[][] = Array.from({ length: rows + 1 }, () =>
    new Array<number>(cols + 1).fill(0),
  );
  for (let i = rows - 1; i >= 0; i -= 1) {
    for (let j = cols - 1; j >= 0; j -= 1) {
      table[i][j] =
        left[i] === right[j]
          ? table[i + 1][j + 1] + 1
          : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }

  const lines: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < rows && j < cols) {
    if (left[i] === right[j]) {
      lines.push({ kind: "ctx", text: ` ${left[i]}` });
      i += 1;
      j += 1;
    } else if (table[i + 1][j] >= table[i][j + 1]) {
      lines.push({ kind: "del", text: `-${left[i]}` });
      i += 1;
    } else {
      lines.push({ kind: "add", text: `+${right[j]}` });
      j += 1;
    }
  }
  while (i < rows) {
    lines.push({ kind: "del", text: `-${left[i]}` });
    i += 1;
  }
  while (j < cols) {
    lines.push({ kind: "add", text: `+${right[j]}` });
    j += 1;
  }
  return lines;
}

export function changedPaths(
  baseFiles: SnapshotFile[],
  files: SnapshotFile[],
): string[] {
  const base = filesToMap(baseFiles);
  const current = filesToMap(files);
  const paths = new Set<string>();
  for (const path of base.keys()) {
    const left = base.get(path);
    const right = current.get(path);
    if (!right || right.content !== left?.content) paths.add(path);
  }
  for (const path of current.keys()) {
    if (!base.has(path)) paths.add(path);
  }
  return [...paths].sort();
}

export function hasLocalChanges(
  baseFiles: SnapshotFile[],
  files: SnapshotFile[],
): boolean {
  return changedPaths(baseFiles, files).length > 0;
}

export type FileChangeStatus = "M" | "A" | "D";

/**
 * 逐文件变更状态：M=修改、A=新增、D=删除，供 IDE 文件树 / 变更面板 / Tab 使用。
 */
export function changeStatusMap(
  baseFiles: SnapshotFile[],
  files: SnapshotFile[],
): Record<string, FileChangeStatus> {
  const base = filesToMap(baseFiles);
  const current = filesToMap(files);
  const status: Record<string, FileChangeStatus> = {};
  for (const [path, file] of current) {
    const previous = base.get(path);
    if (!previous) status[path] = "A";
    else if (previous.content !== file.content) status[path] = "M";
  }
  for (const path of base.keys()) {
    if (!current.has(path)) status[path] = "D";
  }
  return status;
}

export function buildLocalDiff(
  baseFiles: SnapshotFile[],
  files: SnapshotFile[],
): DiffLine[] {
  const base = filesToMap(baseFiles);
  const current = filesToMap(files);
  const paths = [...new Set([...base.keys(), ...current.keys()])].sort((a, b) => {
    if (a === "SKILL.md") return -1;
    if (b === "SKILL.md") return 1;
    return a.localeCompare(b);
  });

  const output: DiffLine[] = [];
  for (const path of paths) {
    const left = base.get(path);
    const right = current.get(path);
    if (left && right && left.content === right.content) continue;

    let status = "修改";
    if (!left) status = "新增";
    else if (!right) status = "删除";
    output.push({ kind: "file", text: `${status} · ${path}` });

    const leftLines = splitLines(left?.content ?? "");
    const rightLines = splitLines(right?.content ?? "");
    if (left?.encoding === "base64" || right?.encoding === "base64") {
      output.push({ kind: "ctx", text: "（二进制文件，不做行级展示）" });
      continue;
    }
    for (const line of diffLines(leftLines, rightLines)) {
      output.push(line);
      if (output.length >= 600) {
        output.push({ kind: "ctx", text: "… Diff 已截断，请保存后在 Kernel 查看完整内容" });
        return output;
      }
    }
  }
  return output;
}

export type DualDiffKind = "same" | "changed" | "added" | "removed";

export interface DualDiffRow {
  kind: DualDiffKind;
  left: string | null;
  right: string | null;
}

/**
 * 双栏 Diff：把 LCS 行差异配对成「左基准 / 右当前」两列，
 * 用于编辑器内「并排 Diff」模式（不依赖浏览器的布局测量，jsdom 下也安全）。
 */
export function buildDualDiff(
  leftText: string,
  rightText: string,
  limit = 1200,
): DualDiffRow[] {
  const ops = diffLines(splitLines(leftText), splitLines(rightText));
  const rows: DualDiffRow[] = [];
  let index = 0;

  while (index < ops.length) {
    if (ops[index].kind === "ctx") {
      const text = ops[index].text.slice(1);
      rows.push({ kind: "same", left: text, right: text });
      index += 1;
      continue;
    }
    const removals: string[] = [];
    const additions: string[] = [];
    while (index < ops.length && ops[index].kind !== "ctx") {
      if (ops[index].kind === "del") removals.push(ops[index].text.slice(1));
      else if (ops[index].kind === "add") additions.push(ops[index].text.slice(1));
      index += 1;
    }
    const size = Math.max(removals.length, additions.length);
    for (let cursor = 0; cursor < size; cursor += 1) {
      const left = removals[cursor] ?? null;
      const right = additions[cursor] ?? null;
      rows.push({
        kind: left === null ? "added" : right === null ? "removed" : "changed",
        left,
        right,
      });
    }
    if (rows.length >= limit) break;
  }

  return rows.slice(0, limit);
}