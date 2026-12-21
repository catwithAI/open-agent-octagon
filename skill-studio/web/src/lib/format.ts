import type { AssetSnapshotSummary, BenchmarkEnvRef } from "../api/types";

/** `sha256:9f3a...` → `9f3a…c4`，用于紧凑展示。 */
export function shortHash(hash: string | null | undefined, edge = 4): string {
  if (!hash) return "—";
  const bare = hash.includes(":") ? hash.slice(hash.indexOf(":") + 1) : hash;
  if (bare.length <= edge * 2 + 1) return bare;
  return `${bare.slice(0, edge)}…${bare.slice(-2)}`;
}

export function percent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function score100(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return (value * 100).toFixed(1);
}

export function formatSeconds(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (value >= 60) {
    const minutes = Math.floor(value / 60);
    const seconds = Math.round(value % 60);
    return `${minutes}m${seconds.toString().padStart(2, "0")}s`;
  }
  return `${Math.round(value)}s`;
}

export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (value === 0) return "$0";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(3)}`;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

/** 快照按 registered_at 升序排成 v1 → vN。 */
export function chronologicalVersions(
  snapshots: AssetSnapshotSummary[] | undefined,
): AssetSnapshotSummary[] {
  return [...(snapshots ?? [])].sort((left, right) =>
    left.created_at.localeCompare(right.created_at),
  );
}

export function versionLabel(index: number): string {
  return `v${index + 1}`;
}

/** 由 Skill 名称派生稳定的资产 ID（仅保留 ASCII 字母数字与短横线）。 */
export function makeAssetId(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
  const suffix = Date.now().toString(36);
  return `studio-${slug || "skill"}-${suffix}`;
}

export function slugFromFilename(filename: string): string {
  return filename.replace(/\.zip$/i, "").replace(/[._]+/g, "-");
}

/** 把 File 读成不带 data URL 前缀的 base64。 */
export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error(`读取文件失败：${file.name}`));
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.readAsDataURL(file);
  });
}

export function normalizeTaskIds(raw: string): string[] {
  return raw
    .split(/[\s,，]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/* ---------- Prompt-First 场景展示 ---------- */

/** 后端 Prompt-First 合成的虚拟场景名（无需 Kernel env）。 */
export const ADHOC_ENV_NAME = "__adhoc__";

/** 从 benchmark metadata 中取出 Prompt-First 任务描述。 */
export function adhocPrompt(
  metadata: Record<string, unknown> | null | undefined,
): string | null {
  const value = metadata?.adhoc_prompt;
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

/** 单行截断，用于版本表 / 矩阵页的 Prompt 摘要。 */
export function promptSnippet(
  prompt: string | null | undefined,
  max = 42,
): string {
  const text = (prompt ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

export interface ScenarioDisplay {
  /** 是否为 Prompt-First 的 ``__adhoc__`` 虚拟场景。 */
  adhoc: boolean;
  /** 原始 Prompt（可能为 null）。 */
  prompt: string | null;
  /** 可直接渲染的展示文案：Prompt 摘要或真实场景名。 */
  label: string;
}

/** 统一场景展示：``__adhoc__`` 不再裸露，改为展示 Prompt 摘要。 */
export function scenarioDisplay(
  envRef: BenchmarkEnvRef | null | undefined,
  metadata?: Record<string, unknown> | null,
  maxPrompt = 42,
): ScenarioDisplay {
  const prompt = adhocPrompt(metadata);
  if (envRef?.name === ADHOC_ENV_NAME) {
    return {
      adhoc: true,
      prompt,
      label: prompt ? promptSnippet(prompt, maxPrompt) : "自定义 Prompt",
    };
  }
  return { adhoc: false, prompt, label: envRef?.name ?? "—" };
}