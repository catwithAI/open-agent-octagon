import type { ArtifactFile, AtifStep } from '../api/types';

const RUNNING_STATUSES = new Set([
  'running',
  'waiting_for_input',
  'pending',
  'queued',
  'starting',
  'dispatched',
  'in_progress',
  'scoring',
]);

const SUCCESS_STATUSES = new Set([
  'completed',
  'pass',
  'passed',
  'success',
  'succeeded',
  'done',
  'verified',
  'ok',
]);

const WARN_STATUSES = new Set(['warn', 'warning', 'degraded', 'partial']);

const FAILURE_STATUSES = new Set([
  'failed',
  'failure',
  'fail',
  'error',
  'timeout',
  'timed_out',
  'block',
  'blocked',
  'infra_error',
]);

export type Tone = 'running' | 'ok' | 'warn' | 'block' | 'neutral';

export function normalizeStatus(status: string): string {
  return status.trim().toLowerCase().replace(/\s+/g, '_');
}

export function isRunningStatus(status: string): boolean {
  return RUNNING_STATUSES.has(normalizeStatus(status));
}

export function statusTone(status: string): Tone {
  const normalized = normalizeStatus(status);
  if (normalized === 'waiting_for_input') return 'warn';
  if (RUNNING_STATUSES.has(normalized)) return 'running';
  if (SUCCESS_STATUSES.has(normalized)) return 'ok';
  if (WARN_STATUSES.has(normalized)) return 'warn';
  if (FAILURE_STATUSES.has(normalized)) return 'block';
  return 'neutral';
}

const STATUS_LABELS: Record<string, string> = {
  running: '运行中',
  in_progress: '运行中',
  waiting_for_input: '等待用户输入',
  pending: '排队中',
  queued: '排队中',
  dispatched: '排队中',
  starting: '排队中',
  scoring: '评分中',
  completed: '已完成',
  done: '已完成',
  success: '已完成',
  succeeded: '已完成',
  verified: '已完成',
  ok: '已完成',
  pass: '已完成',
  passed: '已完成',
  warn: '警告',
  warning: '警告',
  degraded: '降级',
  partial: '部分完成',
  failed: '失败',
  failure: '失败',
  fail: '失败',
  error: '失败',
  timeout: '超时',
  timed_out: '超时',
  cancelled: '已取消',
  canceled: '已取消',
  block: '已阻断',
  blocked: '已阻断',
  infra_error: '基础设施错误',
  unknown: '未知',
};

export function statusLabel(status: string): string {
  const normalized = normalizeStatus(status);
  if (!normalized) return '未知';
  return STATUS_LABELS[normalized] ?? normalized;
}

/** Hard-gate / probe status wording, distinct from run status wording. */
export function checkStatusLabel(status: string): string {
  const normalized = normalizeStatus(status);
  if (normalized === 'pass' || normalized === 'passed' || normalized === 'ok') {
    return '通过';
  }
  if (normalized === 'fail' || normalized === 'failed' || normalized === 'error') {
    return '失败';
  }
  if (normalized === 'warn' || normalized === 'warning') return '警告';
  if (normalized === 'skip' || normalized === 'skipped') return '跳过';
  return statusLabel(status);
}

export function verdictLabel(decision: string | undefined | null): string {
  const normalized = normalizeStatus(decision ?? '');
  if (normalized === 'infra_error') return 'INFRA_ERROR';
  if (normalized === 'pass' || normalized === 'warn' || normalized === 'block') {
    return normalized.toUpperCase();
  }
  return normalized ? normalized.toUpperCase() : 'UNKNOWN';
}

export function verdictTone(decision: string | undefined | null): Tone {
  const normalized = normalizeStatus(decision ?? '');
  if (normalized === 'pass') return 'ok';
  if (normalized === 'warn') return 'warn';
  if (normalized === 'block') return 'block';
  if (normalized === 'infra_error') return 'neutral';
  return 'neutral';
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return '—';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

export function formatTokenCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return String(Math.round(value));
}

export function formatClock(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString(undefined, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

export function formatCost(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  if (value === 0) return '$0.00';
  return `$${value.toFixed(value < 0.1 ? 4 : 2)}`;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, {
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function shortHash(value: string | null | undefined, length = 12): string {
  if (!value) return '—';
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function shortId(value: string | null | undefined, length = 16): string {
  if (!value) return '—';
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function truncate(value: string, max = 4000): string {
  if (value.length <= max) return value;
  return `${value.slice(0, max)}\n… truncated (${value.length} chars)`;
}

export function messageText(message: AtifStep['message']): string {
  if (typeof message === 'string') return message;
  if (Array.isArray(message)) {
    return message
      .map((part) => (typeof part?.text === 'string' ? part.text : ''))
      .filter(Boolean)
      .join('\n');
  }
  return '';
}

export function extractSteps(payload: unknown): AtifStep[] {
  if (!payload || typeof payload !== 'object') return [];
  const record = payload as Record<string, unknown>;
  const trajectory =
    record.trajectory && typeof record.trajectory === 'object'
      ? (record.trajectory as Record<string, unknown>)
      : record;
  const steps = trajectory.steps;
  return Array.isArray(steps) ? (steps as AtifStep[]) : [];
}

const TEXT_EXTENSIONS = new Set([
  'txt',
  'md',
  'markdown',
  'json',
  'jsonl',
  'yaml',
  'yml',
  'toml',
  'csv',
  'tsv',
  'xml',
  'html',
  'htm',
  'css',
  'scss',
  'less',
  'js',
  'mjs',
  'cjs',
  'jsx',
  'ts',
  'tsx',
  'py',
  'rb',
  'go',
  'rs',
  'java',
  'kt',
  'c',
  'h',
  'cpp',
  'hpp',
  'cs',
  'php',
  'sh',
  'bash',
  'zsh',
  'sql',
  'log',
  'env',
  'ini',
  'cfg',
  'conf',
  'diff',
  'patch',
]);

export function isPreviewableArtifact(file: ArtifactFile | null): boolean {
  if (!file) return false;
  if (file.type === 'text' || file.type === 'html') return true;
  const name = file.path.split('/').pop() ?? '';
  if (!name.includes('.')) return ['Dockerfile', 'Makefile', 'README', 'LICENSE'].includes(name);
  const extension = name.split('.').pop()?.toLowerCase() ?? '';
  return TEXT_EXTENSIONS.has(extension);
}