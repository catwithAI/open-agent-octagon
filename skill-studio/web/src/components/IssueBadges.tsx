import type { IssueCounts, IssueSeverity } from "../api/types";
import {
  EMPTY_ISSUE_COUNTS,
  ISSUE_SEVERITIES,
  ISSUE_SEVERITY_LABELS,
} from "../lib/issues";

const SEVERITY_CLASS: Record<IssueSeverity, string> = {
  P0: "issue-sev issue-sev-p0",
  P1: "issue-sev issue-sev-p1",
  P2: "issue-sev issue-sev-p2",
};

/** 单条问题的 `[P0]` / `[P1]` / `[P2]` 彩色分级徽章。 */
export function IssueSeverityBadge({
  severity,
  withLabel = false,
}: {
  severity: IssueSeverity;
  withLabel?: boolean;
}) {
  return (
    <span className={SEVERITY_CLASS[severity]}>
      {withLabel ? ISSUE_SEVERITY_LABELS[severity] : severity}
    </span>
  );
}

/**
 * 分级计数徽章组：
 * - 无问题时默认显示绿色 `0 问题`；
 * - `always` 为 true 时始终并排展示 P0 / P1 / P2（KPI 用）。
 */
export function IssueCountBadges({
  counts = EMPTY_ISSUE_COUNTS,
  always = false,
}: {
  counts?: IssueCounts;
  always?: boolean;
}) {
  if (!always && counts.total === 0) {
    return <span className="issue-zero">0 问题</span>;
  }
  return (
    <span className="issue-count-list">
      {ISSUE_SEVERITIES.map((severity) => (
        <span
          key={severity}
          className={`issue-count issue-count-${severity.toLowerCase()}`}
          data-testid={`issue-count-${severity}`}
        >
          {severity}×{counts[severity]}
        </span>
      ))}
    </span>
  );
}