import type {
  BenchmarkIssue,
  IssueCounts,
  IssueSeverity,
} from "../api/types";

/** 展示与排序统一使用 P0 → P1 → P2。 */
export const ISSUE_SEVERITIES: IssueSeverity[] = ["P0", "P1", "P2"];

export const ISSUE_SEVERITY_LABELS: Record<IssueSeverity, string> = {
  P0: "P0 阻断",
  P1: "P1 主要",
  P2: "P2 轻微",
};

export const EMPTY_ISSUE_COUNTS: IssueCounts = {
  P0: 0,
  P1: 0,
  P2: 0,
  total: 0,
  open: 0,
  resolved: 0,
};

const SEVERITY_RANK: Record<IssueSeverity, number> = {
  P0: 0,
  P1: 1,
  P2: 2,
};

/** 行内点击优先级胶囊时按 P0 → P1 → P2 → P0 循环（Linear 式快捷操作）。 */
export function nextIssueSeverity(severity: IssueSeverity): IssueSeverity {
  return ISSUE_SEVERITIES[(SEVERITY_RANK[severity] + 1) % ISSUE_SEVERITIES.length];
}

export function countIssues(items: BenchmarkIssue[]): IssueCounts {
  const counts: IssueCounts = { ...EMPTY_ISSUE_COUNTS };
  for (const issue of items) {
    counts[issue.severity] += 1;
    counts.total += 1;
    if (issue.status === "resolved") counts.resolved += 1;
    else counts.open += 1;
  }
  return counts;
}

export function sortIssues(items: BenchmarkIssue[]): BenchmarkIssue[] {
  return [...items].sort((left, right) => {
    const bySeverity = SEVERITY_RANK[left.severity] - SEVERITY_RANK[right.severity];
    if (bySeverity !== 0) return bySeverity;
    return left.created_at.localeCompare(right.created_at);
  });
}

/** 某个模型（可限定某次 attempt）已登记的问题，按 P0 → P1 → P2 排序。 */
export function issuesOfModel(
  items: BenchmarkIssue[],
  model: string,
  attemptId?: string | null,
): BenchmarkIssue[] {
  return sortIssues(
    items.filter(
      (issue) =>
        issue.model === model &&
        (!attemptId || !issue.attempt_id || issue.attempt_id === attemptId),
    ),
  );
}

/** 未解决问题分级汇总，用作 IDE 状态栏：`P0:1 P1:2` / `0 问题`。 */
export function openIssueSummary(items: BenchmarkIssue[]): string {
  const open = items.filter((issue) => issue.status === "open");
  if (open.length === 0) return "0 问题";
  const counts = countIssues(open);
  return ISSUE_SEVERITIES.filter((severity) => counts[severity] > 0)
    .map((severity) => `${severity}:${counts[severity]}`)
    .join(" ");
}

/**
 * 把一条已登记问题转成当前文件的待办注释：
 * `<!-- TODO [P0][model]: 问题描述 -->` / `# TODO [P0][model]: ...`
 */
export function issueTodoSnippet(
  path: string,
  issue: Pick<BenchmarkIssue, "severity" | "model" | "title" | "detail">,
): string {
  const summary = issue.detail.trim()
    ? `${issue.title}：${issue.detail}`
    : issue.title;
  const clean = summary
    .replace(/--+/g, "—")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 180);
  const tag = issue.model ? `[${issue.severity}][${issue.model}]` : `[${issue.severity}]`;
  const text = `${tag}: ${clean}`;
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  if (["md", "markdown", "mdx", "html", "htm", "xml"].includes(ext)) {
    return `\n\n<!-- TODO ${text} -->\n`;
  }
  if (["py", "sh", "bash", "yaml", "yml", "toml", "rb"].includes(ext)) {
    return `\n# TODO ${text}\n`;
  }
  if (
    ["js", "jsx", "ts", "tsx", "css", "scss", "json", "java", "go"].includes(ext)
  ) {
    return `\n// TODO ${text}\n`;
  }
  return `\nTODO ${text}\n`;
}