/** 通用格式化、剪贴板与文件下载工具（无任何外部依赖）。 */

const pad2 = (value: number): string => String(value).padStart(2, "0");

/**
 * 把 ISO 时间或时间字符串格式化为 `YYYY-MM-DD HH:mm`。
 * - 带时区（Z / +08:00）的字符串转换为本地时间展示；
 * - 无时区的纯日期时间保留原值，避免受运行环境时区影响。
 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const normalized = value.trim();
  if (!normalized) return "—";
  const plain = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})/.exec(normalized);
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized);
  if (plain && !hasZone) return `${plain[1]} ${plain[2]}`;

  // 部分浏览器的 Date 解析器不接受 6 位微秒，截断到毫秒。
  const safe = normalized.replace(/(\.\d{3})\d+/, "$1");
  const date = new Date(safe);
  if (Number.isNaN(date.getTime())) return normalized;
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(
    date.getHours(),
  )}:${pad2(date.getMinutes())}`;
}

/** 百分比数值展示：整数不带小数位，其余保留 1 位小数。 */
export function formatRate(value: number): string {
  if (!Number.isFinite(value)) return "0";
  const rounded = Math.round(value * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

/** 分数展示：整数不带小数位，其余保留 1 位小数。 */
export function formatScore(value: number): string {
  if (!Number.isFinite(value)) return "0";
  const rounded = Math.round(value * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

/** 条形图百分比标签。 */
export function formatPercent(value: number): string {
  if (!Number.isFinite(value)) return "0%";
  return `${Math.round(value)}%`;
}

/** Token 数展示：≥ 1M 保留 2 位小数，≥ 1k 保留 1 位小数，其余取整。 */
export function formatTokens(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  if (abs >= 1_000_000) return `${sign}${(abs / 1_000_000).toFixed(2)}M`;
  if (abs >= 1_000) return `${sign}${(abs / 1_000).toFixed(1)}k`;
  return `${sign}${Math.round(abs)}`;
}

/** 耗时展示：≥ 60s 为 `Xm Ys`，否则为 `X.Ys`。 */
export function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "0s";
  if (ms >= 60_000) {
    const totalSeconds = Math.round(ms / 1000);
    const minutes = Math.floor(totalSeconds / 60);
    const seconds = totalSeconds % 60;
    return `${minutes}m ${seconds}s`;
  }
  return `${(ms / 1000).toFixed(1)}s`;
}

/** 相对时间展示：刚刚 / N 秒前 / N 分钟前 / N 小时前 / N 天前；缺失或非法时返回占位符。 */
export function formatRelativeTime(value: string | null | undefined): string {
  if (!value) return "—";
  const normalized = value.trim();
  if (!normalized) return "—";
  const safe = normalized.replace(/(\.\d{3})\d+/, "$1");
  const date = new Date(safe);
  if (Number.isNaN(date.getTime())) return normalized;
  const diffMs = Date.now() - date.getTime();
  if (diffMs < 0) return "刚刚";
  const seconds = Math.floor(diffMs / 1000);
  if (seconds < 10) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  return `${days} 天前`;
}

export function hostOf(value: string): string {
  const raw = value.trim();
  if (!raw) return "";
  try {
    return new URL(raw).host;
  } catch {
    // 继续尝试按裸域名解析
  }
  try {
    return new URL(`https://${raw}`).host;
  } catch {
    return raw;
  }
}

export function shorten(value: string, max = 62): string {
  if (value.length <= max) return value;
  return `${value.slice(0, max)}...`;
}

/** 复制文本到剪贴板；优先 Clipboard API，失败时回退到 execCommand。 */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 权限不足或被沙箱 iframe 禁止时回退
  }
  try {
    if (typeof document === "undefined" || typeof document.execCommand !== "function") {
      return false;
    }
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "0";
    textarea.style.left = "-9999px";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

/** 以指定文件名下载 JSON 文件。 */
export function downloadJson(filename: string, data: unknown): boolean {
  try {
    if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
      return false;
    }
    const blob = new Blob([JSON.stringify(data, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    return true;
  } catch {
    return false;
  }
}
