import type {
  AssetKind,
  AssetSnapshotSummary,
  Benchmark,
  BenchmarkArtifacts,
  BenchmarkCreateBody,
  BenchmarkIssue,
  BenchmarkSummary,
  Capabilities,
  IssueCreateBody,
  IssueList,
  IssuePatchBody,
  KernelCatalog,
  KernelEnv,
  KernelModel,
  PassportList,
  RetestBody,
  RetestResponse,
  ReviewItem,
  ReviewList,
  ReviewWriteBody,
  ServerDiagnosisPayload,
  SkillPassport,
  Snapshot,
  SnapshotCreateBody,
  SnapshotDiff,
  StudioAsset,
  TestCase,
  TestCaseCreateBody,
  TestCaseList,
  ZipImportBody,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly body: unknown;

  constructor(message: string, options: { status: number; code?: string | null; body?: unknown }) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.code = options.code ?? null;
    this.body = options.body;
  }
}

function errorMessage(body: unknown): { message: string | null; code: string | null } {
  if (body && typeof body === "object" && "error" in body) {
    const detail = (body as { error?: unknown }).error;
    if (detail && typeof detail === "object") {
      const message = (detail as { message?: unknown }).message;
      const code = (detail as { code?: unknown }).code;
      return {
        message: typeof message === "string" && message ? message : null,
        code: typeof code === "string" && code ? code : null,
      };
    }
    if (typeof detail === "string") {
      return { message: detail, code: null };
    }
  }
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return { message: detail, code: null };
  }
  return { message: null, code: null };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const raw = await response.text();
  let body: unknown = null;
  if (raw) {
    try {
      body = JSON.parse(raw);
    } catch {
      body = raw;
    }
  }
  if (!response.ok) {
    const parsed = errorMessage(body);
    throw new ApiError(
      parsed.message ?? `请求失败（HTTP ${response.status}）：${path}`,
      { status: response.status, code: parsed.code, body },
    );
  }
  return body as T;
}

function jsonInit(method: "POST" | "PUT" | "PATCH", body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export interface AssetCreateBody {
  kind: AssetKind;
  asset_id: string;
  name?: string;
  source?: string;
  source_revision?: string;
  metadata?: Record<string, unknown>;
}

export interface AssetList {
  items: StudioAsset[];
  count: number;
}

export interface VersionList {
  items: AssetSnapshotSummary[];
  count: number;
}

export interface BenchmarkList {
  items: BenchmarkSummary[];
  count: number;
}

export const api = {
  /* ---------- 资产与快照 ---------- */

  listAssets(limit = 200): Promise<AssetList> {
    return request<AssetList>(`/v1/assets?limit=${limit}`);
  },

  createAsset(body: AssetCreateBody): Promise<StudioAsset> {
    return request<StudioAsset>("/v1/assets", jsonInit("POST", body));
  },

  getAsset(assetId: string): Promise<StudioAsset> {
    return request<StudioAsset>(`/v1/assets/${encodeURIComponent(assetId)}`);
  },

  listAssetVersions(assetId: string): Promise<VersionList> {
    return request<VersionList>(
      `/v1/assets/${encodeURIComponent(assetId)}/versions`,
    );
  },

  createSnapshot(assetId: string, body: SnapshotCreateBody): Promise<Snapshot> {
    return request<Snapshot>(
      `/v1/assets/${encodeURIComponent(assetId)}/snapshots`,
      jsonInit("POST", body),
    );
  },

  importZip(assetId: string, body: ZipImportBody): Promise<Snapshot> {
    return request<Snapshot>(
      `/v1/assets/${encodeURIComponent(assetId)}/import-zip`,
      jsonInit("POST", body),
    );
  },

  getSnapshot(snapshotHash: string): Promise<Snapshot> {
    return request<Snapshot>(
      `/v1/snapshots/${encodeURIComponent(snapshotHash)}`,
    );
  },

  getSnapshotDiff(left: string, right: string): Promise<SnapshotDiff> {
    const params = new URLSearchParams({ left, right });
    return request<SnapshotDiff>(`/v1/snapshots/diff?${params.toString()}`);
  },

  /* ---------- Prompt-First 常用测试用例 ---------- */

  listTestCases(assetId: string): Promise<TestCaseList> {
    return request<TestCaseList>(
      `/v1/assets/${encodeURIComponent(assetId)}/test-cases`,
    );
  },

  createTestCase(assetId: string, body: TestCaseCreateBody): Promise<TestCase> {
    return request<TestCase>(
      `/v1/assets/${encodeURIComponent(assetId)}/test-cases`,
      jsonInit("POST", body),
    );
  },

  deleteTestCase(
    assetId: string,
    caseId: string,
  ): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(
      `/v1/assets/${encodeURIComponent(assetId)}/test-cases/${encodeURIComponent(caseId)}`,
      { method: "DELETE" },
    );
  },

  /* ---------- Kernel 目录代理 ---------- */

  listKernelEnvs(): Promise<KernelCatalog<KernelEnv>> {
    return request<KernelCatalog<KernelEnv>>("/v1/kernel/envs");
  },

  listKernelModels(): Promise<KernelCatalog<KernelModel>> {
    return request<KernelCatalog<KernelModel>>("/v1/kernel/models");
  },

  getCapabilities(): Promise<Capabilities> {
    return request<Capabilities>("/v1/capabilities");
  },

  /* ---------- 评测 ---------- */

  createBenchmark(body: BenchmarkCreateBody): Promise<Benchmark> {
    return request<Benchmark>("/v1/benchmarks", jsonInit("POST", body));
  },

  listBenchmarks(params: { asset_id?: string; limit?: number } = {}): Promise<BenchmarkList> {
    const query = new URLSearchParams();
    if (params.asset_id) query.set("asset_id", params.asset_id);
    query.set("limit", String(params.limit ?? 50));
    return request<BenchmarkList>(`/v1/benchmarks?${query.toString()}`);
  },

  getBenchmark(benchmarkId: string): Promise<Benchmark> {
    return request<Benchmark>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}`,
    );
  },

  getBenchmarkDiagnosis(benchmarkId: string): Promise<ServerDiagnosisPayload> {
    return request<ServerDiagnosisPayload>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/diagnosis`,
    );
  },

  /* ---------- 产物与人工评定 ---------- */

  getBenchmarkArtifacts(benchmarkId: string): Promise<BenchmarkArtifacts> {
    return request<BenchmarkArtifacts>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/artifacts`,
    );
  },

  listReviews(benchmarkId: string): Promise<ReviewList> {
    return request<ReviewList>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/reviews`,
    );
  },

  putReview(
    benchmarkId: string,
    attemptId: string,
    body: ReviewWriteBody,
  ): Promise<ReviewItem> {
    return request<ReviewItem>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/reviews/${encodeURIComponent(attemptId)}`,
      jsonInit("PUT", body),
    );
  },

  deleteReview(
    benchmarkId: string,
    attemptId: string,
  ): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/reviews/${encodeURIComponent(attemptId)}`,
      { method: "DELETE" },
    );
  },

  /* ---------- 运行问题登记（Bug 清单） ---------- */

  listIssues(benchmarkId: string): Promise<IssueList> {
    return request<IssueList>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/issues`,
    );
  },

  createIssue(
    benchmarkId: string,
    body: IssueCreateBody,
  ): Promise<BenchmarkIssue> {
    return request<BenchmarkIssue>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/issues`,
      jsonInit("POST", body),
    );
  },

  updateIssue(
    benchmarkId: string,
    issueId: string,
    body: IssuePatchBody,
  ): Promise<BenchmarkIssue> {
    return request<BenchmarkIssue>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/issues/${encodeURIComponent(issueId)}`,
      jsonInit("PATCH", body),
    );
  },

  deleteIssue(
    benchmarkId: string,
    issueId: string,
  ): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/issues/${encodeURIComponent(issueId)}`,
      { method: "DELETE" },
    );
  },

  retestBenchmark(benchmarkId: string, body: RetestBody): Promise<RetestResponse> {
    return request<RetestResponse>(
      `/v1/benchmarks/${encodeURIComponent(benchmarkId)}/retest`,
      jsonInit("POST", body),
    );
  },

  /* ---------- SkillPassport ---------- */

  createPassport(benchmarkId: string, ttlDays?: number): Promise<SkillPassport> {
    return request<SkillPassport>(
      "/v1/passports",
      jsonInit("POST", { benchmark_id: benchmarkId, ttl_days: ttlDays ?? null }),
    );
  },

  listPassports(studioAssetId: string): Promise<PassportList> {
    const query = new URLSearchParams({ studio_asset_id: studioAssetId });
    return request<PassportList>(`/v1/passports?${query.toString()}`);
  },
};

export function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.code ? `${error.message}（${error.code}）` : error.message;
  }
  if (error instanceof Error) return error.message;
  return "发生未知错误，请稍后重试";
}