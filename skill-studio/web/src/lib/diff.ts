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