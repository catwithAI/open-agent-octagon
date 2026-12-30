import type {
  AuditReport,
  AuditTargetPayload,
  CredentialSaveRequest,
  DashboardData,
  ResolveRequest,
  ResolveResult,
  SavedCredential,
} from "./types";
import {
  extractAuditList,
  normalizeAuditReport,
  normalizeCredentials,
  normalizeDashboard,
  normalizeResolveResponse,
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
};

export function readableError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) {
    return error.message || "发生未知错误，请稍后重试";
  }
  return "发生未知错误，请稍后重试";
}
