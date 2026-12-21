import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { MemoryRouter } from "react-router-dom";
import App from "../App";
import type {
  Benchmark,
  BenchmarkObservation,
  BenchmarkSummary,
  SkillPassport,
} from "../api/types";

const HASH1 = `sha256:${"1".repeat(64)}`;
const HASH2 = `sha256:${"2".repeat(64)}`;
const HASH3 = `sha256:${"3".repeat(64)}`;

const PROMPT_FIRST_TEXT =
  "帮我根据 Q3 销售数据生成 10 页商业汇报 PPT";
const PROMPT_FIRST_CHECKS = ["输出 10 页 slide", "包含至少 2 张图表"];

interface MockResponse {
  status?: number;
  body?: unknown;
}

type MockRoute = MockResponse | ((init?: RequestInit) => MockResponse);

interface FetchCall {
  url: string;
  path: string;
  method: string;
  body: unknown;
}

function installFetch(routes: Record<string, MockRoute>): FetchCall[] {
  const entries = Object.entries(routes).sort(
    ([left], [right]) => right.length - left.length,
  );
  const calls: FetchCall[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    const path = decodeURIComponent(url.split("?")[0]);
    const method = (init?.method ?? "GET").toUpperCase();
    let body: unknown = null;
    if (typeof init?.body === "string") {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    calls.push({ url, path, method, body });

    const matched = entries.find(([key]) => {
      const [keyMethod, keyPath] = key.split(" ");
      if (keyMethod !== method || !keyPath) return false;
      return (
        path === keyPath ||
        path.startsWith(keyPath.endsWith("/") ? keyPath : `${keyPath}/`)
      );
    });
    const fallback: MockResponse = {
      status: 404,
      body: { error: { code: "not_found", message: `未模拟的请求：${method} ${url}` } },
    };
    const resolved = matched
      ? typeof matched[1] === "function"
        ? matched[1](init)
        : matched[1]
      : fallback;
    const status = resolved.status ?? 200;
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => resolved.body,
      text: async () =>
        typeof resolved.body === "string"
          ? resolved.body
          : resolved.body === undefined
            ? ""
            : JSON.stringify(resolved.body),
    } as Response;
  });

  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

const capabilities = {
  service: "octagon-skill-studio",
  supported_agents: ["blade-agent", "claude-code", "codex"],
  kernel_web_base_url: "http://kernel.test",
};

const v1Summary: BenchmarkSummary = {
  benchmark_id: "bch_v1",
  status: "completed",
  mode: "stability",
  parent_benchmark_id: null,
  created_at: "2026-12-20T09:10:00+00:00",
  completed_at: "2026-12-20T09:20:00+00:00",
  total_runs: 9,
  passed_runs: 6,
  infra_runs: 0,
  capability_runs: 9,
  pass_rate: 0.666667,
  avg_decision_score: 0.666667,
  per_model: [
    {
      agent: "blade-agent",
      model: "claude-opus-4.6",
      policy_mode: "eval_unrestricted",
      runs: 3,
      passed_runs: 3,
      infra_runs: 0,
      capability_runs: 3,
      pass_rate: 1,
      avg_decision_score: 1,
    },
    {
      agent: "blade-agent",
      model: "qianwen/qwen3.8-max",
      policy_mode: "eval_unrestricted",
      runs: 3,
      passed_runs: 2,
      infra_runs: 0,
      capability_runs: 3,
      pass_rate: 0.666667,
      avg_decision_score: 0.833333,
    },
    {
      agent: "blade-agent",
      model: "qwen/deepseek-v4.1-flash",
      policy_mode: "eval_unrestricted",
      runs: 3,
      passed_runs: 1,
      infra_runs: 0,
      capability_runs: 3,
      pass_rate: 0.333333,
      avg_decision_score: 0.333333,
    },
  ],
};

const v2Summary: BenchmarkSummary = {
  ...v1Summary,
  benchmark_id: "bch_done",
  parent_benchmark_id: "bch_v1",
  created_at: "2026-12-21T09:10:00+00:00",
  completed_at: "2026-12-21T09:20:00+00:00",
  passed_runs: 8,
  pass_rate: 0.888889,
  avg_decision_score: 0.888889,
  per_model: v1Summary.per_model.map((entry) =>
    entry.model === "qwen/deepseek-v4.1-flash"
      ? {
          ...entry,
          passed_runs: 2,
          pass_rate: 0.666667,
          avg_decision_score: 0.666667,
        }
      : { ...entry },
  ),
};

const assetSnapshots = [
  {
    snapshot_hash: HASH1,
    source_revision: null,
    size_bytes: 1200,
    created_at: "2026-12-20T09:00:00+00:00",
    parent_snapshot_hash: null,
    note: "初版 SKILL.md",
    latest_benchmark: v1Summary,
    latest_benchmark_id: "bch_v1",
  },
  {
    snapshot_hash: HASH2,
    source_revision: null,
    size_bytes: 1400,
    created_at: "2026-12-21T09:00:00+00:00",
    parent_snapshot_hash: HASH1,
    note: "补充 check_layout 校验脚本",
    latest_benchmark: v2Summary,
    latest_benchmark_id: "bch_done",
  },
];

const assetDetail = {
  id: "ast_ppt",
  kind: "skill",
  asset_id: "ppt-from-zero-master",
  name: "ppt-from-zero-master",
  source: "studio",
  source_revision: null,
  metadata: { description: "10 页商业汇报 PPTX 生成技能，含自动版式防重叠脚本。" },
  created_at: "2026-12-20T09:00:00+00:00",
  updated_at: "2026-12-21T09:00:00+00:00",
  snapshots: assetSnapshots,
};

const envCatalog = {
  items: [
    {
      name: "ppt-from-zero-10-slide",
      version: "v1",
      task_count: 1,
      tasks: [{ id: "ppt_from_zero_10_slide_001" }],
    },
  ],
  count: 1,
  kernel_web_base_url: "http://kernel.test",
};

const modelCatalog = {
  items: [
    { id: "claude-opus-4.6", tier: "强模型基线 · 验证能力上限" },
    { id: "qianwen/qwen3.8-max", tier: "主力模型 · 验证日常表现" },
    { id: "qwen/deepseek-v4.1-flash", tier: "弱 / 快模型 · 验证下限与鲁棒性" },
  ],
  count: 3,
  kernel_web_base_url: "http://kernel.test",
};

function observation(
  model: string,
  repeat: number,
  decision: "pass" | "block",
): BenchmarkObservation {
  const tag = model.includes("opus") ? "op" : model.includes("max") ? "mx" : "fl";
  const runId = `run_${tag}_${repeat + 1}`;
  return {
    index: repeat,
    repeat,
    agent: "blade-agent",
    model,
    policy_mode: "eval_unrestricted",
    mode: "stability",
    control: null,
    treatment: {
      run_id: runId,
      attempt_id: `att_${tag}_${repeat + 1}`,
      evidence: {
        run_id: runId,
        attempt_id: `att_${tag}_${repeat + 1}`,
        execution_status: "completed",
        failure_kind: decision === "block" ? "capability" : null,
        cost: {
          source: "agent",
          status: "settled",
          total_usd: tag === "op" ? 0.11 : tag === "mx" ? 0.032 : 0.008,
          duration_seconds: tag === "op" ? 104 : tag === "mx" ? 118 : 86,
        },
      },
      verdict: {
        verdict_id: `vd_${tag}_${repeat + 1}`,
        attempt_id: `att_${tag}_${repeat + 1}`,
        decision,
        decision_reason:
          decision === "block"
            ? "跳过 check_layout.py 导致第 6 页文本重叠"
            : "硬门禁全部通过",
        hard_gates: [
          {
            id: "no_text_overflow_overlap",
            layer: "L1",
            status: decision === "block" ? "failed" : "passed",
            probe_certified: true,
            detail: decision === "block" ? "第 6 页文本框重叠" : null,
          },
        ],
        soft_findings: [],
        requested_changes: [],
      },
    },
  };
}

const observations: BenchmarkObservation[] = [
  observation("claude-opus-4.6", 0, "pass"),
  observation("claude-opus-4.6", 1, "pass"),
  observation("claude-opus-4.6", 2, "pass"),
  observation("qianwen/qwen3.8-max", 0, "pass"),
  observation("qianwen/qwen3.8-max", 1, "pass"),
  observation("qianwen/qwen3.8-max", 2, "pass"),
  observation("qwen/deepseek-v4.1-flash", 0, "pass"),
  observation("qwen/deepseek-v4.1-flash", 1, "pass"),
  observation("qwen/deepseek-v4.1-flash", 2, "block"),
];

const completedBenchmark: Benchmark = {
  benchmark_id: "bch_done",
  status: "completed",
  mode: "stability",
  async_mode: true,
  parent_benchmark_id: "bch_v1",
  asset: {
    studio_asset_id: "ast_ppt",
    kind: "skill",
    asset_id: "ppt-from-zero-master",
    name: "ppt-from-zero-master",
  },
  studio_asset_id: "ast_ppt",
  snapshot_hash: HASH2,
  env_ref: {
    name: "ppt-from-zero-10-slide",
    version: "v1",
    task_ids: ["ppt_from_zero_10_slide_001"],
  },
  budget: { timeout_seconds: 900, max_cost_usd: 2, repeats: 3 },
  targets: [
    {
      agent: "blade-agent",
      model: "claude-opus-4.6",
      policy_mode: "eval_unrestricted",
    },
    {
      agent: "blade-agent",
      model: "qianwen/qwen3.8-max",
      policy_mode: "eval_unrestricted",
    },
    {
      agent: "blade-agent",
      model: "qwen/deepseek-v4.1-flash",
      policy_mode: "eval_unrestricted",
    },
  ],
  observations,
  created_at: "2026-12-21T09:10:00+00:00",
  completed_at: "2026-12-21T09:20:00+00:00",
};

const serverDiagnosis = {
  benchmark_id: "bch_done",
  status: "completed",
  mode: "stability",
  summary: {
    total_runs: 9,
    capability_runs: 9,
    passed_runs: 8,
    failed_runs: 1,
    infra_error_runs: 0,
    pass_rate: 0.888889,
    avg_decision_score: 0.888889,
    failure_tier: "weak_model_only",
  },
  models: [
    {
      agent: "blade-agent",
      model: "claude-opus-4.6",
      compatibility: "full",
      total_runs: 3,
      capability_runs: 3,
      passed_runs: 3,
      failed_runs: 0,
      infra_error_runs: 0,
      pass_rate: 1,
      avg_decision_score: 1,
      failed_gates: [],
    },
    {
      agent: "blade-agent",
      model: "qianwen/qwen3.8-max",
      compatibility: "full",
      total_runs: 3,
      capability_runs: 3,
      passed_runs: 3,
      failed_runs: 0,
      infra_error_runs: 0,
      pass_rate: 1,
      avg_decision_score: 1,
      failed_gates: [],
    },
    {
      agent: "blade-agent",
      model: "qwen/deepseek-v4.1-flash",
      compatibility: "partial",
      total_runs: 3,
      capability_runs: 3,
      passed_runs: 2,
      failed_runs: 1,
      infra_error_runs: 0,
      pass_rate: 0.666667,
      avg_decision_score: 0.666667,
      failed_gates: [{ id: "no_text_overflow_overlap", count: 1, layer: "L1" }],
    },
  ],
  attributions: [
    {
      category: "instruction_drift",
      severity: "medium",
      title: "弱模型在硬门禁 no_text_overflow_overlap 上偶发失败",
      detail:
        "弱模型 3 次执行中第 3 次跳过 check_layout.py，导致第 6 页文本重叠。",
      affected_models: ["qwen/deepseek-v4.1-flash"],
      gate_ids: ["no_text_overflow_overlap"],
      evidence_anchors: [
        {
          agent: "blade-agent",
          model: "qwen/deepseek-v4.1-flash",
          run_id: "run_fl_3",
          attempt_id: "att_fl_3",
          kernel_run_url: "http://kernel.test/runs/run_fl_3",
        },
      ],
      suggestion: "把校验步骤改为显式 Checklist，并要求贴出脚本 exit code 0 输出。",
      acceptance_signal:
        "复测中 Flash 连续 3 次均通过 no_text_overflow_overlap，且强模型零回归。",
    },
  ],
};

const passport: SkillPassport = {
  passport_id: "ppt_test_passport",
  generated_at: "2026-12-21T10:00:00+00:00",
  expires_at: "2027-01-20T10:00:00+00:00",
  passport_hash: "p".repeat(64),
  asset: {
    kind: "skill",
    asset_id: "ppt-from-zero-master",
    name: "ppt-from-zero-master",
    snapshot_hash: HASH2,
    studio_asset_id: "ast_ppt",
  },
  evaluation: {
    benchmark_id: "bch_done",
    mode: "stability",
  },
  summary: {
    overall_decision: "warn",
    decision_reason: "弱模型存在偶发失败",
    minimum_stable_model: "qianwen/qwen3.8-max",
    compatibility: { full: 2, partial: 1, none: 0, unknown: 0 },
  },
  compatibility_matrix: [],
  known_failure_boundaries: [],
};

const baseSkillMd = `---
name: ppt-from-zero-master
description: 生成 10 页商业汇报 PPTX
---

# 核心约束
生成 deck.pptx 后请尽量运行 scripts/check_layout.py 检查版式。
`;

const baseSnapshot = {
  snapshot_hash: HASH2,
  studio_asset_id: "ast_ppt",
  kind: "skill",
  asset_id: "ppt-from-zero-master",
  source: "studio",
  source_revision: null,
  content: {
    files: [
      { path: "SKILL.md", content: baseSkillMd },
      { path: "scripts/check_layout.py", content: "print('ok')\n" },
    ],
    entrypoint: "scripts/check_layout.py",
  },
  size_bytes: 1400,
  created_at: "2026-12-21T09:00:00+00:00",
  parent_snapshot_hash: HASH1,
  note: "补充 check_layout 校验脚本",
};

const runningBenchmark: Benchmark = {
  benchmark_id: "bch_run",
  status: "running",
  mode: "stability",
  snapshot_hash: HASH2,
  studio_asset_id: "ast_ppt",
  targets: [
    {
      agent: "blade-agent",
      model: "claude-opus-4.6",
      policy_mode: "eval_unrestricted",
    },
    {
      agent: "blade-agent",
      model: "qwen/deepseek-v4.1-flash",
      policy_mode: "eval_unrestricted",
    },
  ],
  progress: {
    mode: "stability",
    repeats: 3,
    total_targets: 2,
    completed_targets: 1,
    failed_targets: 0,
    running_targets: 1,
    pending_targets: 0,
    targets: [
      {
        index: 0,
        agent: "blade-agent",
        model: "claude-opus-4.6",
        policy_mode: "eval_unrestricted",
        status: "completed",
        run_id: "run_op_1",
        attempt_ids: ["att_op_1", "att_op_2", "att_op_3"],
        runs: [
          {
            repeat: 0,
            role: "treatment",
            run_id: "run_op_1",
            attempt_id: "att_op_1",
            status: "completed",
            decision: "pass",
          },
          {
            repeat: 1,
            role: "treatment",
            run_id: "run_op_1",
            attempt_id: "att_op_2",
            status: "running",
            decision: null,
          },
        ],
      },
      {
        index: 1,
        agent: "blade-agent",
        model: "qwen/deepseek-v4.1-flash",
        policy_mode: "eval_unrestricted",
        status: "running",
        run_id: "run_fl_1",
        attempt_ids: ["att_fl_1"],
        runs: [],
      },
    ],
  },
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("工作台", () => {
  it("渲染 Skill 列表、版本演进表，并能发起多模型稳定性评测", async () => {
    const calls = installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/assets/ast_ppt/versions": {
        body: { items: assetSnapshots, count: 2 },
      },
      "GET /v1/assets/ast_ppt": { body: assetDetail },
      "GET /v1/assets": {
        body: {
          items: [{ ...assetDetail, snapshots: undefined }],
          count: 1,
        },
      },
      "GET /v1/kernel/envs": { body: envCatalog },
      "GET /v1/kernel/models": { body: modelCatalog },
      "GET /v1/assets/ast_ppt/test-cases": {
        body: { items: [], count: 0 },
      },
      "POST /v1/assets/ast_ppt/test-cases": (init?: RequestInit) => {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          name?: string;
          prompt: string;
          expected_checks?: string[];
        };
        return {
          status: 201,
          body: {
            id: "tcs_saved",
            asset_pk: "ast_ppt",
            name: body.name ?? "未命名用例",
            prompt: body.prompt,
            expected_checks: body.expected_checks ?? [],
            created_at: "2026-12-21T11:00:00+00:00",
            updated_at: "2026-12-21T11:00:00+00:00",
          },
        };
      },
      "POST /v1/benchmarks": {
        status: 201,
        body: {
          benchmark_id: "bch_new",
          status: "running",
          mode: "stability",
          snapshot_hash: HASH2,
          studio_asset_id: "ast_ppt",
        },
      },
      "GET /v1/benchmarks/bch_new": {
        body: {
          ...runningBenchmark,
          benchmark_id: "bch_new",
        },
      },
    });

    renderAt("/");

    // 深浅色主题切换持久化到 localStorage
    fireEvent.click(screen.getByRole("button", { name: "切换浅色" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem("skill-studio-theme")).toBe("light");
    fireEvent.click(screen.getByRole("button", { name: "切换深色" }));
    expect(window.localStorage.getItem("skill-studio-theme")).toBe("dark");

    expect(
      (await screen.findAllByText("ppt-from-zero-master")).length,
    ).toBeGreaterThan(0);
    expect(await screen.findByText("8/9 稳定")).toBeInTheDocument();
    expect(await screen.findByText("补充 check_layout 校验脚本")).toBeInTheDocument();
    expect(screen.getAllByText(/初版 SKILL\.md/).length).toBeGreaterThan(0);
    expect(screen.getByText("快照版本")).toBeInTheDocument();
    expect(screen.getByText("8/9（88.9%）")).toBeInTheDocument();
    expect(screen.getByText("6/9（66.7%）")).toBeInTheDocument();

    // 默认就是 Prompt-First tab：不需要任何 Kernel 场景下拉
    expect(
      screen.getByRole("tab", { name: "自定义测试 Prompt（推荐）" }),
    ).toHaveAttribute("aria-selected", "true");
    expect(
      screen.getByRole("tab", { name: "复用 Kernel 基准场景（高级）" }),
    ).toHaveAttribute("aria-selected", "false");
    expect(
      screen.queryByLabelText(/测试场景 \/ 任务/),
    ).not.toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByText(/已选 3 个模型/)).toBeInTheDocument(),
    );
    expect(screen.getByText(/3 模型 × 3 次 = 9 次异步执行/)).toBeInTheDocument();

    // 填写 Prompt + 预期检查点，并先存为常用用例
    fireEvent.change(screen.getByLabelText("测试 Prompt"), {
      target: { value: PROMPT_FIRST_TEXT },
    });
    fireEvent.change(
      screen.getByLabelText("预期检查点（可选，每行一条）"),
      { target: { value: PROMPT_FIRST_CHECKS.join("\n") } },
    );
    fireEvent.click(screen.getByRole("button", { name: "+ 存为常用用例" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.path === "/v1/assets/ast_ppt/test-cases",
        ),
      ).toBe(true),
    );
    const testCaseCall = calls.find(
      (call) =>
        call.method === "POST" &&
        call.path === "/v1/assets/ast_ppt/test-cases",
    );
    expect(testCaseCall?.body).toMatchObject({
      prompt: PROMPT_FIRST_TEXT,
      expected_checks: PROMPT_FIRST_CHECKS,
    });
    expect(
      await screen.findByRole("button", {
        name: /帮我根据 Q3 销售数据/,
        pressed: true,
      }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "开始稳定性评测 →" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.path === "/v1/benchmarks",
        ),
      ).toBe(true),
    );
    const launch = calls.find(
      (call) => call.method === "POST" && call.path === "/v1/benchmarks",
    );
    const payload = launch?.body as {
      mode: string;
      async_mode: boolean;
      snapshot_hash: string;
      targets: { model: string; agent: string }[];
      env_ref?: { name: string; version: string };
      prompt?: string;
      test_case_id?: string;
      expected_checks?: string[];
      budget: { repeats: number };
    };
    expect(payload.mode).toBe("stability");
    expect(payload.async_mode).toBe(true);
    expect(payload.snapshot_hash).toBe(HASH2);
    expect(payload.targets).toHaveLength(3);
    expect(payload.targets[0].agent).toBe("blade-agent");
    // Prompt-First：没有挑选任何 Kernel env，payload 里也完全没有 env_ref
    expect(payload.env_ref).toBeUndefined();
    expect(payload.prompt).toBe(PROMPT_FIRST_TEXT);
    expect(payload.expected_checks).toEqual(PROMPT_FIRST_CHECKS);
    expect(payload.test_case_id).toBe("tcs_saved");
    expect(payload.budget.repeats).toBe(3);

    // 提交后跳转到稳定性矩阵页
    expect(
      await screen.findByText("bch_new · 多模型稳定性矩阵与诊断"),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("评测进行中 · 逐目标实时进度"),
    ).toBeInTheDocument();
  });
});

// 让上面的测试能读到 installFetch 记录下来的调用。
void 0;

describe("Prompt-First 与 Kernel 高级模式", () => {
  it("高级模式下仍可复用 Kernel 基准场景（保留 env_ref）", async () => {
    const calls = installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/assets/ast_ppt/versions": {
        body: { items: assetSnapshots, count: 2 },
      },
      "GET /v1/assets/ast_ppt": { body: assetDetail },
      "GET /v1/assets": {
        body: {
          items: [{ ...assetDetail, snapshots: undefined }],
          count: 1,
        },
      },
      "GET /v1/kernel/envs": { body: envCatalog },
      "GET /v1/kernel/models": { body: modelCatalog },
      "GET /v1/assets/ast_ppt/test-cases": {
        body: { items: [], count: 0 },
      },
      "POST /v1/benchmarks": {
        status: 201,
        body: {
          benchmark_id: "bch_env",
          status: "running",
          mode: "stability",
          snapshot_hash: HASH2,
          studio_asset_id: "ast_ppt",
        },
      },
      "GET /v1/benchmarks/bch_env": {
        body: { ...runningBenchmark, benchmark_id: "bch_env" },
      },
    });

    renderAt("/");

    await screen.findAllByText("ppt-from-zero-master");
    fireEvent.click(
      screen.getByRole("tab", { name: "复用 Kernel 基准场景（高级）" }),
    );

    const envSelect = await screen.findByLabelText(/测试场景 \/ 任务/);
    expect(envSelect).toBeInTheDocument();
    fireEvent.change(envSelect, {
      target: { value: "ppt-from-zero-10-slide" },
    });

    await waitFor(() =>
      expect(screen.getByText(/已选 3 个模型/)).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole("button", { name: "开始稳定性评测 →" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.path === "/v1/benchmarks",
        ),
      ).toBe(true),
    );
    const launch = calls.find(
      (call) => call.method === "POST" && call.path === "/v1/benchmarks",
    );
    const payload = launch?.body as {
      env_ref?: { name: string; version: string; task_ids: string[] };
      prompt?: string;
    };
    expect(payload.env_ref).toEqual({
      name: "ppt-from-zero-10-slide",
      version: "v1",
      task_ids: [],
    });
    expect(payload.prompt).toBeUndefined();
  });

  it("矩阵页把 __adhoc__ 渲染为 metadata 里的 Prompt 摘要", async () => {
    const adhocBenchmark: Benchmark = {
      ...completedBenchmark,
      benchmark_id: "bch_adhoc",
      env_ref: { name: "__adhoc__", version: "v1", task_ids: [] },
      metadata: { adhoc_prompt: PROMPT_FIRST_TEXT },
    };
    installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/benchmarks/bch_adhoc": { body: adhocBenchmark },
    });

    renderAt("/benchmarks/bch_adhoc");

    const promptNode = await screen.findByTestId("adhoc-prompt");
    expect(promptNode).toHaveTextContent(PROMPT_FIRST_TEXT);
    expect(screen.queryByText("__adhoc__")).not.toBeInTheDocument();
  });
});

describe("稳定性矩阵与诊断", () => {
  it("运行中展示逐目标进度与 Kernel 轨迹外链", async () => {
    installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/benchmarks/bch_run": { body: runningBenchmark },
    });

    renderAt("/benchmarks/bch_run");

    expect(
      await screen.findByText("评测进行中 · 逐目标实时进度"),
    ).toBeInTheDocument();
    expect(screen.getByText("1/2 目标完成")).toBeInTheDocument();
    expect(screen.getAllByText("claude-opus-4.6").length).toBeGreaterThan(0);

    const passDot = screen.getByLabelText("第 1 次：通过 · 打开 Kernel 轨迹");
    expect(passDot).toHaveAttribute("href", "http://kernel.test/runs/run_op_1");

    const runLink = screen.getAllByRole("link", { name: "Kernel 轨迹 ↗" })[0];
    expect(runLink).toHaveAttribute("href", "http://kernel.test/runs/run_op_1");
  });

  it("完成后渲染 KPI、稳定性矩阵、L1 归因并签发 Passport", async () => {
    const calls = installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/benchmarks/bch_done/diagnosis": { body: serverDiagnosis },
      "GET /v1/benchmarks/bch_done": { body: completedBenchmark },
      "GET /v1/assets/ast_ppt": { body: assetDetail },
      "GET /v1/passports": { body: { items: [], count: 0 } },
      "POST /v1/passports": { status: 201, body: passport },
    });

    renderAt("/benchmarks/bch_done");

    expect(
      await screen.findByText("bch_done · 多模型稳定性矩阵与诊断"),
    ).toBeInTheDocument();
    expect(await screen.findByText(/8 \/ 9/)).toBeInTheDocument();
    expect(screen.getByText("2 稳 · 1 偶发")).toBeInTheDocument();
    expect(screen.getAllByText("稳定通过 (3/3)")).toHaveLength(2);
    expect(screen.getAllByText("偶发不稳定 (2/3)").length).toBeGreaterThan(0);

    const dots = screen.getAllByLabelText(/第 1 次：通过 · 打开 Kernel 轨迹/);
    expect(dots.length).toBeGreaterThan(0);
    expect(dots[0]).toHaveAttribute("href", "http://kernel.test/runs/run_op_1");

    expect(
      await screen.findByText(/弱模型在硬门禁 no_text_overflow_overlap 上偶发失败/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/跳过 check_layout\.py，导致第 6 页文本重叠/),
    ).toBeInTheDocument();
    expect(screen.getAllByText("指令遵循漂移").length).toBeGreaterThan(0);

    const evidenceLink = screen.getByRole("link", {
      name: /qwen\/deepseek-v4\.1-flash · Kernel ↗/,
    });
    expect(evidenceLink).toHaveAttribute(
      "href",
      "http://kernel.test/runs/run_fl_3",
    );

    const editLink = screen.getAllByRole("link", { name: "去改写 SKILL.md" })[0];
    expect(editLink).toHaveAttribute(
      "href",
      "/assets/ast_ppt/edit?fromBenchmark=bch_done",
    );

    fireEvent.click(screen.getByRole("button", { name: "生成 SkillPassport" }));

    expect(await screen.findByText("qianwen/qwen3.8-max")).toBeInTheDocument();
    expect(screen.getAllByText("WARN · 告警").length).toBeGreaterThan(0);
    expect(screen.getByText(/2027/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "展开原始 JSON" }));
    expect(screen.getByTestId("passport-json")).toHaveTextContent(
      "ppt_test_passport",
    );

    const passportCall = calls.find(
      (call) => call.method === "POST" && call.path === "/v1/passports",
    );
    expect(passportCall?.body).toMatchObject({ benchmark_id: "bch_done" });
  });
});

describe("改写与复测", () => {
  it("编辑 SKILL.md、切换本地 Diff，保存快照并仅复测失败模型", async () => {
    const calls = installFetch({
      "GET /v1/capabilities": { body: capabilities },
      "GET /v1/benchmarks/bch_done/diagnosis": {
        status: 404,
        body: { error: { code: "not_found", message: "诊断接口尚未实现" } },
      },
      "GET /v1/benchmarks/bch_done": { body: completedBenchmark },
      "GET /v1/benchmarks/bch_retest": {
        body: { ...runningBenchmark, benchmark_id: "bch_retest" },
      },
      "POST /v1/benchmarks/bch_done/retest": {
        status: 201,
        body: {
          benchmark_id: "bch_retest",
          status: "running",
          parent_benchmark_id: "bch_done",
        },
      },
      "POST /v1/assets/ast_ppt/snapshots": {
        status: 201,
        body: { ...baseSnapshot, snapshot_hash: HASH3, parent_snapshot_hash: HASH2 },
      },
      "GET /v1/snapshots/sha256:2222222222222222222222222222222222222222222222222222222222222222":
        { body: baseSnapshot },
      "GET /v1/assets/ast_ppt": { body: assetDetail },
    });

    renderAt("/assets/ast_ppt/edit?fromBenchmark=bch_done");

    const editor = await screen.findByLabelText("编辑 SKILL.md");
    expect(editor).toHaveValue(baseSkillMd);
    expect(screen.getAllByText("scripts/check_layout.py").length).toBeGreaterThan(0);
    expect(
      (await screen.findAllByText("qwen/deepseek-v4.1-flash")).length,
    ).toBeGreaterThan(0);

    const edited = `${baseSkillMd}\nStep 3. 【强制验收】必须运行 python scripts/check_layout.py 并贴出 exit code 0 输出。\n`;
    fireEvent.change(editor, { target: { value: edited } });
    expect(screen.getByText(/1 个文件已修改/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "查看相对上一版的 Diff" }));
    const diffView = await screen.findByTestId("diff-view");
    expect(within(diffView).getByText(/【强制验收】/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "保存并仅复测失败模型" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.path === "/v1/assets/ast_ppt/snapshots",
        ),
      ).toBe(true),
    );

    const snapshotCall = calls.find(
      (call) =>
        call.method === "POST" && call.path === "/v1/assets/ast_ppt/snapshots",
    );
    const snapshotBody = snapshotCall?.body as {
      parent_snapshot_hash: string;
      content: { files: { path: string; content: string }[] };
      note: string;
    };
    expect(snapshotBody.parent_snapshot_hash).toBe(HASH2);
    expect(snapshotBody.content.files[0].content).toContain("【强制验收】");
    expect(snapshotBody.note).toContain("仅复测失败模型");

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.path === "/v1/benchmarks/bch_done/retest",
        ),
      ).toBe(true),
    );
    const retestCall = calls.find(
      (call) =>
        call.method === "POST" && call.path === "/v1/benchmarks/bch_done/retest",
    );
    expect(retestCall?.body).toMatchObject({
      snapshot_hash: HASH3,
      scope: "failed_only",
      async_mode: true,
    });

    expect(
      await screen.findByText("bch_retest · 多模型稳定性矩阵与诊断"),
    ).toBeInTheDocument();
  });
});