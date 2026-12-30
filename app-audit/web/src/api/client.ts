import type {
  AuditReport,
  AuditTargetPayload,
  CredentialSaveRequest,
  DashboardData,
  EnrollCodeResponse,
  Layer2Config,
  Layer2Job,
  ResolveRequest,
  ResolveResult,
  RunnerNode,
  RunnerPatch,
  SavedCredential,
} from "./types";
import {
  extractAuditList,
  normalizeAuditReport,
  normalizeCredentials,
  normalizeDashboard,
  normalizeEnrollCode,
  normalizeLayer2Job,
  normalizeResolveResponse,
  normalizeRunnerNode,
  normalizeRunners,
} from "./normalize";

export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(message: string, options: { status: number; body?: unknown }) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.body = options.body;
  }
}

/** 从 FastAPI / 自定义错误体中提取可读中文提示。 */
function describeError(body: unknown): string | null {
  if (typeof body === "string" && body.trim()) return body.trim().slice(0, 300);
  if (!body || typeof body !== "object") return null;
  const dict = body as Record<string, unknown>;
  const detail = dict.detail ?? dict.error ?? dict.message;
  if (typeof detail === "string" && detail.trim()) return detail.trim();
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item) {
          const msg = (item as { msg?: unknown }).msg;
          return typeof msg === "string" ? msg : "";
        }
        return "";
      })
      .filter(Boolean);
    if (parts.length > 0) return parts.join("；");
  }
  if (detail && typeof detail === "object") {
    const nested =
      (detail as Record<string, unknown>).message ?? (detail as Record<string, unknown>).detail;
    if (typeof nested === "string" && nested.trim()) return nested.trim();
  }
  return null;
}

async function readBody(response: Response): Promise<unknown> {
  const raw = await response.text();
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return raw;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const body = await readBody(response);
  if (!response.ok) {
    const message = describeError(body) ?? `请求失败（HTTP ${response.status}）：${path}`;
    throw new ApiError(message, { status: response.status, body });
  }
  return body as T;
}

async function requestText(path: string, init?: RequestInit): Promise<string> {
  const response = await fetch(path, init);
  const raw = await response.text();
  if (!response.ok) {
    let body: unknown = raw;
    try {
      body = raw ? JSON.parse(raw) : null;
    } catch {
      body = raw;
    }
    const message = describeError(body) ?? `请求失败（HTTP ${response.status}）：${path}`;
    throw new ApiError(message, { status: response.status, body });
  }
  return raw;
}

function jsonInit(method: "POST" | "PUT" | "PATCH", body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export const api = {
  /**
   * 读取总览看板。若后端看板未携带记录列表，自动补拉 /api/audits；
   * 若后端尚未实现 /api/dashboard，则降级为用 /api/audits 在本地聚合。
   */
  async getDashboard(): Promise<DashboardData> {
    try {
      const raw = await request<unknown>("/api/dashboard");
      let data = normalizeDashboard(raw);
      if (!data.hasAuditList) {
        try {
          const list = await request<unknown>("/api/audits?limit=200");
          data = normalizeDashboard(raw, extractAuditList(list) ?? []);
        } catch {
          // 聚合部分仍可展示，忽略列表补拉失败
        }
      }
      return data;
    } catch (error) {
      try {
        const list = await request<unknown>("/api/audits?limit=200");
        return normalizeDashboard({}, extractAuditList(list) ?? []);
      } catch {
        throw error;
      }
    }
  },

  async getAudit(auditId: string): Promise<AuditReport> {
    const raw = await request<unknown>(`/api/audits/${encodeURIComponent(auditId)}`);
    return normalizeAuditReport(raw);
  },

  async createAudit(target: AuditTargetPayload): Promise<AuditReport> {
    const raw = await request<unknown>("/api/audits", jsonInit("POST", target));
    return normalizeAuditReport(raw);
  },

  async resolveBladeAgent(
    payload: ResolveRequest,
    ctx: { token: string },
  ): Promise<ResolveResult> {
    const raw = await request<unknown>("/api/resolvers/blade-agent", jsonInit("POST", payload));
    return normalizeResolveResponse(raw, { chatUrl: payload.chat_url, token: ctx.token });
  },

  async listCredentials(): Promise<SavedCredential[]> {
    const raw = await request<unknown>("/api/credentials");
    return normalizeCredentials(raw);
  },

  async saveCredential(payload: CredentialSaveRequest): Promise<void> {
    await request<unknown>("/api/credentials", jsonInit("POST", payload));
  },

  getReportMarkdown(auditId: string): Promise<string> {
    return requestText(`/api/audits/${encodeURIComponent(auditId)}/report.md`);
  },

  /* ---------- Layer 2 分布式执行节点 ---------- */

  async listRunners(): Promise<RunnerNode[]> {
    const raw = await request<unknown>("/api/runners");
    return normalizeRunners(raw);
  },

  async createEnrollCode(note?: string): Promise<EnrollCodeResponse> {
    const body = note ? { note } : {};
    const raw = await request<unknown>("/api/runners/enroll-codes", jsonInit("POST", body));
    return normalizeEnrollCode(raw);
  },

  async updateRunner(runnerId: string, patch: RunnerPatch): Promise<RunnerNode> {
    const raw = await request<unknown>(
      `/api/runners/${encodeURIComponent(runnerId)}`,
      jsonInit("PATCH", patch),
    );
    const normalized = normalizeRunnerNode(raw);
    if (normalized.runner_id) return normalized;
    // 有些后端 PATCH 只返回 { ok: true }：按补丁构造最小回执，由页面随后刷新列表。
    const paused = typeof patch.paused === "boolean" ? patch.paused : normalized.paused;
    return {
      ...normalized,
      runner_id: runnerId,
      paused,
      status: paused ? "paused" : normalized.status === "paused" ? "online" : normalized.status,
      max_concurrency: patch.max_concurrency ?? normalized.max_concurrency,
      name: patch.name ?? normalized.name,
    };
  },

  async deleteRunner(runnerId: string): Promise<void> {
    await request<unknown>(`/api/runners/${encodeURIComponent(runnerId)}`, {
      method: "DELETE",
    });
  },

  async triggerAuditLayer2(auditId: string, config: Layer2Config): Promise<Layer2Job> {
    const raw = await request<unknown>(
      `/api/audits/${encodeURIComponent(auditId)}/layer2`,
      jsonInit("POST", config),
    );
    const job = normalizeLayer2Job(raw);
    if (!job) {
      throw new ApiError("Layer 2 任务响应为空，请稍后重试", { status: 502, body: raw });
    }
    return job;
  },

  async getAuditLayer2(auditId: string): Promise<Layer2Job | null> {
    try {
      const raw = await request<unknown>(`/api/audits/${encodeURIComponent(auditId)}/layer2`);
      return normalizeLayer2Job(raw);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },
};

export function readableError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) {
    return error.message || "发生未知错误，请稍后重试";
  }
  return "发生未知错误，请稍后重试";
}
