import type { DimensionScore, Finding, Grade, ReproStep, Severity } from "../api/types";

/** 根因代码 → 中文短标签（用于缺陷徽章 / 清单）。 */
export const ROOT_CAUSE_LABELS: Record<string, string> = {
  model_impl: "模型实现缺陷",
  blueprint_compiler: "蓝图编译器缺陷",
  scaffold_runtime: "脚手架/底座缺陷",
  self_test_gap: "自测门禁漏检",
  unknown: "待归因",
};

/** 根因代码 → 看板分布卡片里的完整中文标签。 */
export const ROOT_CAUSE_DISTRIBUTION_LABELS: Record<string, string> = {
  model_impl: "模型实现缺陷",
  blueprint_compiler: "蓝图编译器缺陷",
  scaffold_runtime: "脚手架 / 运行底座",
  self_test_gap: "自测门禁漏检",
  unknown: "待归因",
};

export const ROOT_CAUSE_COLORS: Record<string, string> = {
  model_impl: "var(--accent)",
  blueprint_compiler: "var(--red)",
  self_test_gap: "var(--purple)",
  scaffold_runtime: "var(--amber)",
  unknown: "var(--cyan)",
};

export const DIMENSION_LABELS: Record<string, string> = {
  core_flow: "主流程可用性",
  zero_basic_errors: "零低级错误",
  no_critical_bugs: "无恶性 Bug",
  zero_invented_friction: "零凭空卡点",
  no_overbuilding: "不额外建设",
};

export const SEVERITY_LABELS: Record<Severity, string> = {
  P0: "P0 恶性",
  P1: "P1 严重",
  P2: "P2 轻微",
};

/** 评级 → 直白中文结论（界面不出现内部协议术语）。 */
export const GRADE_CONCLUSION: Record<Grade, string> = {
  A: "通过 · 可直接上线",
  B: "准生产 · 建议小范围试用",
  C: "不通过 · 需返工",
  D: "不通过 · 建议拦截",
  ERR: "环境异常 · 体检未完成",
};

export function rootCauseLabel(key: string): string {
  return ROOT_CAUSE_LABELS[key] ?? (key || "待归因");
}

export function isKnownRootCause(key: string): boolean {
  return Object.prototype.hasOwnProperty.call(ROOT_CAUSE_LABELS, key);
}

export function dimensionLabel(key: string, dimensions: DimensionScore[] = []): string {
  return (
    dimensions.find((dim) => dim.key === key)?.label ||
    DIMENSION_LABELS[key] ||
    key ||
    "综合"
  );
}

export function severityText(severity: string): string {
  return SEVERITY_LABELS[severity as Severity] ?? severity;
}

/** 结论徽章色调（对应 .tag.{tone}）。 */
export function conclusionTone(grade: Grade): "green" | "purple" | "red" | "amber" {
  switch (grade) {
    case "A":
      return "green";
    case "B":
      return "purple";
    case "C":
      return "red";
    case "D":
      return "red";
    default:
      return "amber";
  }
}

export function probeStatusClass(status: string): string {
  switch (status) {
    case "ok":
      return "green";
    case "error":
      return "red";
    case "skipped":
      return "amber";
    default:
      return "";
  }
}

export function probeStatusSymbol(status: string): string {
  switch (status) {
    case "ok":
      return "✓";
    case "error":
      return "✗";
    case "skipped":
      return "–";
    default:
      return "•";
  }
}

/**
 * 统一缺陷的可复现步骤：
 * - 有 repro_steps 时按序返回（只有一步且缺截图时自动补上缺陷级截图）；
 * - 没有 repro_steps 时用 repro / evidence / screenshot 兜底成 1 步。
 */
export function effectiveReproSteps(finding: Finding): ReproStep[] {
  if (finding.repro_steps && finding.repro_steps.length > 0) {
    const single = finding.repro_steps.length === 1;
    return finding.repro_steps.map((step, index) => ({
      step: step.step || index + 1,
      action: step.action || "执行复现操作",
      expected: step.expected || "",
      actual: step.actual || "",
      screenshot:
        step.screenshot || (single && finding.screenshot ? finding.screenshot : null),
    }));
  }
  return [
    {
      step: 1,
      action: finding.repro || `复现「${finding.title}」`,
      expected: "无异常且符合业务预期",
      actual: finding.evidence || finding.detail || "出现异常",
      screenshot: finding.screenshot ?? null,
    },
  ];
}

/** 取截图路径的 basename（兼容绝对路径、screens/xx.png 与 data URI）。 */
export function screenshotName(path: string | null | undefined): string {
  if (!path) return "";
  const trimmed = path.trim();
  if (!trimmed) return "";
  if (/^data:image\//i.test(trimmed)) return "inline-screenshot.png";
  const clean = trimmed.split(/[?#]/)[0];
  const parts = clean.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] ?? trimmed;
}

/**
 * 把后端返回的截图路径转换为浏览器可访问的截图 URL：
 * `/api/audits/{auditId}/screens/{basename}`。
 */
export function screenshotUrl(auditId: string, shot: string | null | undefined): string | null {
  if (!shot) return null;
  const trimmed = shot.trim();
  if (!trimmed) return null;
  if (/^data:image\//i.test(trimmed) || /^blob:/i.test(trimmed)) return trimmed;
  const name = screenshotName(trimmed);
  if (!name) return null;
  return `/api/audits/${encodeURIComponent(auditId)}/screens/${encodeURIComponent(name)}`;
}

/** 生成可直接贴给研发 / Agent 的复现步骤纯文本。 */
export function reproStepsText(auditId: string, finding: Finding): string {
  const steps = effectiveReproSteps(finding);
  const lines: string[] = [
    `【${finding.id} · ${finding.severity} ${severityText(finding.severity)}】${finding.title}`,
    `维度：${DIMENSION_LABELS[finding.dimension] ?? finding.dimension} ｜ 根因：${rootCauseLabel(
      finding.root_cause,
    )} ｜ 扣分：-${finding.deduction}`,
  ];
  if (finding.detail) lines.push(`现象：${finding.detail}`);
  if (finding.evidence) lines.push(`原始证据：${finding.evidence}`);
  lines.push("", "复现步骤：");
  for (const step of steps) {
    lines.push(`${step.step}. ${step.action}`);
    if (step.expected) lines.push(`   预期：${step.expected}`);
    if (step.actual) lines.push(`   实际：${step.actual}`);
    const url = screenshotUrl(auditId, step.screenshot);
    if (url) lines.push(`   截图：${url}`);
  }
  return lines.join("\n");
}
