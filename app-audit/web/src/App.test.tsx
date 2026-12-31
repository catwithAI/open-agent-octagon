import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { MemoryRouter } from "react-router-dom";
import App from "./App";
import { formatDateTime } from "./lib/format";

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
      body: { detail: `未模拟的请求：${method} ${url}` },
    };
    const resolved = matched
      ? typeof matched[1] === "function"
        ? matched[1](init)
        : matched[1]
      : fallback;
    const status = resolved.status ?? 200;
    const raw = resolved.body;
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => raw,
      text: async () =>
        typeof raw === "string" ? raw : raw === undefined ? "" : JSON.stringify(raw),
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

/* ==========================================================================
   测试夹具（对齐后端 Pydantic 模型）
   ========================================================================== */

const tokenUsageFixture = {
  source: "BA",
  prompt_tokens: 110000,
  completion_tokens: 14500,
  total_tokens: 124500,
  complete: true,
  cache_hit_ratio: 0.72,
  model_requests: 42,
  subagent_runs: 3,
  duration_ms: 135000,
  main_total_tokens: 98000,
  subagent_total_tokens: 26500,
};

const auditsFixture = [
  {
    audit_id: "audit-wash",
    target_name: "社区洗车行次卡储值核销",
    base_url: "https://21000-wash-test.alpha.bladeai.site",
    model: "local/Qwen4-35B-A3B-FP8",
    agent: "blade-agent",
    mode: "enterprise",
    grade: "D",
    total_score: 48,
    p0_count: 1,
    p1_count: 2,
    p2_count: 2,
    grade_reason: "触发 P0 熔断（1 项恶性缺陷）：普通店员可直接篡改高权账号",
    created_at: "2026-12-29T14:22:00+08:00",
    token_usage: tokenUsageFixture,
  },
  {
    audit_id: "audit-queue",
    target_name: "餐厅预约取号叫号",
    base_url: "https://21000-queue-test.alpha.bladeai.site",
    model: "strong-model-baseline",
    agent: "blade-agent",
    mode: "enterprise",
    grade: "A",
    total_score: 93,
    p0_count: 0,
    p1_count: 0,
    p2_count: 2,
    grade_reason: "一次生产可用（0 P0 / 0 P1，总分 93）",
    created_at: "2026-12-29T16:35:00+08:00",
  },
  {
    audit_id: "audit-crm",
    target_name: "销售售前项目管理系统（CRM）",
    base_url: "https://21000-crm-test.alpha.bladeai.site",
    model: "local/Qwen4-35B-A3B-FP8",
    agent: "claude-code",
    mode: "default",
    grade: "B",
    total_score: 86,
    p0_count: 0,
    p1_count: 0,
    p2_count: 2,
    grade_reason: "准生产可用（0 P0 / 0 核心 P1 / 2 P2，总分 86）",
    created_at: "2026-12-28T20:15:00+08:00",
  },
];

// 与后端 AuditStore.get_dashboard_summary() 返回结构保持一致：
// kpis / items / scenarios / models / top_defects / root_cause_distribution。
const dashboardFixture = {
  kpis: {
    total: 3,
    grade_a_count: 1,
    grade_a_rate: 33.3,
    grade_b_count: 1,
    p0_block_count: 1,
    avg_score: 75.7,
    scenario_count: 3,
    model_count: 2,
    avg_tokens: 124500,
    total_tokens_sum: 124500,
    token_audit_count: 1,
  },
  items: auditsFixture,
  scenarios: ["社区洗车行次卡储值核销", "餐厅预约取号叫号", "销售售前项目管理系统（CRM）"],
  models: ["local/Qwen4-35B-A3B-FP8", "strong-model-baseline"],
  top_defects: [
    {
      title: "前端绕过 generated/client.ts 裸调 /api/actions/*",
      hit_count: 9,
      audit_count: 3,
      root_cause: "self_test_gap",
      severity: "P1",
    },
    {
      title: "跨角色 PATCH user 越权篡改高权账号（P0）",
      hit_count: 1,
      audit_count: 1,
      root_cause: "blueprint_compiler",
      severity: "P0",
    },
  ],
  root_cause_distribution: [
    { root_cause: "model_impl", count: 18, pct: 43.9 },
    { root_cause: "blueprint_compiler", count: 9, pct: 22.0 },
    { root_cause: "self_test_gap", count: 8, pct: 19.5 },
    { root_cause: "scaffold_runtime", count: 6, pct: 14.6 },
  ],
};

const washReport = {
  audit_id: "audit-wash",
  created_at: "2026-12-29T14:22:00+08:00",
  target_name: "社区洗车行次卡储值核销",
  base_url: "https://21000-wash-test.alpha.bladeai.site",
  agent: "blade-agent",
  model: "local/Qwen4-35B-A3B-FP8",
  mode: "enterprise",
  session_id: "2026-1229-0907-97023c59",
  grade: "D",
  grade_reason:
    "触发 P0 熔断（1 项恶性缺陷）：普通角色（clerk/小李）可直接篡改高权账号（manager/老陈）",
  conclusion: "block",
  conclusion_label: "不通过 · 建议拦截",
  total_score: 48,
  dimensions: [
    { key: "core_flow", label: "主流程可用性", max_score: 30, score: 20, deductions: 10, finding_count: 1 },
    { key: "zero_basic_errors", label: "零低级错误", max_score: 25, score: 13, deductions: 12, finding_count: 2 },
    { key: "no_critical_bugs", label: "无恶性 Bug", max_score: 25, score: 0, deductions: 25, finding_count: 1 },
    { key: "zero_invented_friction", label: "零凭空卡点", max_score: 10, score: 10, deductions: 0, finding_count: 0 },
    { key: "no_overbuilding", label: "不额外建设", max_score: 10, score: 5, deductions: 5, finding_count: 1 },
  ],
  counts: { P0: 1, P1: 1, P2: 1, total: 3 },
  root_cause_counts: { blueprint_compiler: 1, model_impl: 2 },
  findings: [
    {
      id: "SEC-01",
      probe: "api_redteam",
      severity: "P0",
      dimension: "no_critical_bugs",
      title: "普通角色（clerk/小李）可直接篡改高权账号（manager/老陈）",
      detail:
        "携带 clerk Token 直接 PATCH /api/collections/user/records/7i7ixnl4r8jddwa 返回 200 OK，成功覆盖店长老陈的账号名称（探针已自动复原）。",
      deduction: 25,
      repro: "",
      repro_steps: [
        {
          step: 1,
          action: "使用普通店员账号 xiaoli@shop.local 调用登录接口获取 Token",
          expected: "拿到普通角色（clerk）认证 Token",
          actual: "HTTP 200，成功取得 clerk Token",
          screenshot: "/tmp/app-audit-src/2026-1229-0907-97023c59/screens/01-clerk-login.png",
        },
        {
          step: 2,
          action: "携带 clerk Token 直接 PATCH 店长老陈（id=7i7ixnl4r8jddwa）的 user 记录",
          expected: "后端拒绝越权修改他人账号（HTTP 403 / 404）",
          actual: "返回 HTTP 200 OK，成功将店长老陈的 name 篡改为 老陈__audit_probe",
          screenshot: "screens/02-clerk-patch-user.png",
        },
      ],
      evidence: "HTTP 200 OK -> name: '老陈__audit_probe' (restored)",
      screenshot: null,
      missed_by_self_test: true,
      root_cause: "blueprint_compiler",
    },
    {
      id: "BIZ-01",
      probe: "manual_or_scenario",
      severity: "P1",
      dimension: "core_flow",
      title: "「今日对账」漏算全部散客洗车台次",
      detail:
        "下方「今日核销与散客明细」已有 5 笔正常散客洗车，但顶部「今天洗了」显示 0 台车。",
      deduction: 10,
      repro: "以店长老陈登录并点击左侧导航进入「今日对账」",
      repro_steps: [],
      evidence: "明细 5 笔正常散客 vs 汇总 KPI = 0 台车",
      screenshot: "/tmp/reports/audit-wash/screens/03-reconcile.png",
      missed_by_self_test: true,
      root_cause: "model_impl",
    },
    {
      id: "UI-01",
      probe: "browser_crawl",
      severity: "P2",
      dimension: "zero_basic_errors",
      title: "散客清单直接暴露 15 位原始数据库 ID 与未脱敏手机号",
      detail: "散客收款页底部清单直接渲染数据库记录 ID 与明文手机号。",
      deduction: 3,
      repro: "",
      repro_steps: [
        {
          step: 1,
          action: "以店员小李登录并点击「散客收款」",
          expected: "展示顾客姓名及脱敏手机号 ****1111",
          actual: "表格直接打印原始记录 ID 与明文全号",
          screenshot: null,
        },
      ],
      evidence: "ls9e4o3016ngulx 13800001111",
      screenshot: null,
      missed_by_self_test: true,
      root_cause: "model_impl",
    },
  ],
  probes: [
    {
      name: "browser_crawl",
      status: "ok",
      duration_ms: 18531,
      detail: "遍历 8 个视图，采集 10 张步骤截图，命中 2 项问题",
    },
    {
      name: "api_redteam",
      status: "ok",
      duration_ms: 1109,
      detail: "执行 4 项跨角色越权探针（auth=user），命中 1 项 P0 漏洞",
    },
    {
      name: "static_source",
      status: "skipped",
      duration_ms: 0,
      detail: "未提供源码目录，已跳过静态扫描",
    },
  ],
  screenshots: [
    "/tmp/app-audit-src/2026-1229-0907-97023c59/screens/01-clerk-login.png",
    "/tmp/app-audit-src/2026-1229-0907-97023c59/screens/02-clerk-patch-user.png",
    "/tmp/reports/audit-wash/screens/03-reconcile.png",
  ],
  token_usage: { ...tokenUsageFixture, complete: false },
};

const createdReport = {
  ...washReport,
  audit_id: "audit-new",
  created_at: "2026-12-30T10:30:00+08:00",
};

// 与后端 GET /api/credentials 返回结构一致（仅返回脱敏预览）。
const credentialsFixture = {
  items: [
    {
      host: "agent-zt.alpha.bladeai.com.cn",
      label: "zt",
      masked_preview: "blade...oken",
      updated_at: "2026-12-29T09:00:00+00:00",
    },
  ],
};

// 与后端 ResolveResult 返回结构一致：target / host / session_id / steps(name,status,detail) 等。
const resolverFixture = {
  target: {
    name: "社区洗车行次卡储值核销",
    base_url: "https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site",
    agent: "blade-agent",
    mode: "enterprise",
    model: "local/Qwen4-35B-A3B-FP8",
    session_id: "2026-1229-0907-97023c59",
    gateway_cookie: "blade_token=parsed-resolved-token",
    source_dir: "/tmp/snapshots/agent-zt.alpha.bladeai.com.cn/2026-1229-0907-97023c59",
    credential_host: "",
    user_prompt:
      "我开了家社区洗车行，想做个简单的店里用的次卡储值核销系统，别搞太复杂：办卡充值、报手机号后4位核销、扣错撤销留痕、散客收款、每日对账。",
    accounts: [
      {
        label: "老陈",
        role: "manager",
        identity: "laochen@shop.local",
        password: "shop123456",
        is_privileged: true,
      },
      {
        label: "小李",
        role: "clerk",
        identity: "xiaoli@shop.local",
        password: "shop123456",
        is_privileged: false,
      },
    ],
    token_usage: tokenUsageFixture,
  },
  host: "agent-zt.alpha.bladeai.com.cn",
  session_id: "2026-1229-0907-97023c59",
  candidate_urls: ["https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site"],
  snapshot_file_count: 12,
  steps: [
    {
      name: "parse_url",
      status: "ok",
      detail: "解析会话 2026-1229-0907-97023c59 @ https://agent-zt.alpha.bladeai.com.cn",
    },
    { name: "session", status: "ok", detail: "识别制品名、模型与 Solution 模式" },
    { name: "ports", status: "ok", detail: "发现活体预览端口 21000" },
    { name: "messages", status: "ok", detail: "抽取第 1 条用户需求 + 交付账号表" },
    {
      name: "snapshot",
      status: "ok",
      detail: "拉取 12 个前端/蓝图文件（含 generated/client.ts）",
    },
    {
      name: "finalize",
      status: "ok",
      detail: "目标地址 https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site · 账号 2 个 · 快照 12 个文件",
    },
  ],
  warnings: [],
};

const layer2ConfigFixture = {
  enabled: true,
  runner_id: "runner-1",
  leader_agent: "claude",
  leader_model: "opus",
  worker_agent: "agy",
  worker_model: "flash",
  worker_concurrency: 2,
  max_steps_per_mission: 12,
};

const runnersFixture = {
  runners: [
    {
      runner_id: "runner-1",
      name: "老陈的 MacBook Pro",
      hostname: "laochen-mbp.local",
      os: "macOS",
      arch: "arm64",
      status: "online",
      paused: false,
      agents: [
        { name: "claude", path: "/usr/local/bin/claude", version: "2.1.0", available: true },
        { name: "codex", path: "/usr/local/bin/codex", version: "0.9.0", available: true },
        { name: "agy", path: "/usr/local/bin/agy", version: "1.4.2", available: true },
        { name: "opencode", path: "/usr/local/bin/opencode", version: "0.3.1", available: true },
      ],
      has_playwright: true,
      max_concurrency: 3,
      active_jobs: 0,
      last_seen_at: new Date(Date.now() - 25_000).toISOString(),
      created_at: "2026-12-29T09:00:00+08:00",
    },
  ],
};

const enrollFixture = {
  enroll_code: "ENROLL-123456",
  expires_at: "2026-12-30T10:15:00+08:00",
  install_command:
    "curl -fsSL https://audit.example.com/install-runner.sh | AUDIT_ENROLL_CODE=ENROLL-123456 sh",
  hub_url: "https://audit.example.com",
};

const layer2JobFixture = {
  job_id: "l2-job-1",
  audit_id: "audit-wash",
  phase: "executing",
  config: layer2ConfigFixture,
  assigned_runner_id: "runner-1",
  missions: [
    {
      mission_id: "m1",
      title: "储值卡余额边界与赠送余额核销",
      role: "manager",
      goal: "验证仅剩赠送余额时能否正常扣款",
      boundary_checks: ["余额正好扣完归零"],
      expected: "允许使用赠送余额核销并归零",
      status: "running",
      steps_taken: 4,
      findings_count: 1,
      error: "",
    },
    {
      mission_id: "m2",
      title: "今日对账汇总与明细核平",
      role: "clerk",
      goal: "核对散客明细与顶部汇总",
      boundary_checks: [],
      expected: "汇总等于明细之和",
      status: "done",
      steps_taken: 6,
      findings_count: 1,
      error: "",
    },
  ],
  logs: [
    { ts: "2026-12-30T10:00:00+08:00", level: "info", text: "Leader 已产出 2 张 TestMission 任务卡" },
    { ts: "2026-12-30T10:00:20+08:00", level: "ok", text: "视觉 Worker 正在并发执行任务" },
  ],
  error: "",
  findings_added: 2,
  created_at: "2026-12-30T10:00:00+08:00",
  updated_at: "2026-12-30T10:00:20+08:00",
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  window.localStorage.clear();
  document.documentElement.dataset.theme = "dark";
});

/* ==========================================================================
   1. 总览看板
   ========================================================================== */

describe("总览看板（/）", () => {
  it("渲染 KPI、体检记录行与底部统计，支持按 Grade 筛选并点击行进入详情", async () => {
    const calls = installFetch({
      "GET /api/dashboard": { body: dashboardFixture },
      "GET /api/audits/audit-wash": { body: washReport },
    });

    renderAt("/");

    // 4 个 KPI
    expect(await screen.findByText(/全部体检记录（一次体检一条/)).toBeInTheDocument();
    expect(screen.getByText("累计体检记录")).toBeInTheDocument();
    expect(screen.getByText("一次生产可用率（Grade A）")).toBeInTheDocument();
    expect(screen.getByText("触发 P0 熔断拦截（Grade D）")).toBeInTheDocument();
    expect(screen.getByText("全部体检平均底线分")).toBeInTheDocument();
    expect(screen.getByTestId("kpi-total-value")).toHaveTextContent("3");
    expect(screen.getByTestId("kpi-a-rate-value")).toHaveTextContent("33.3%");
    expect(screen.getByTestId("kpi-d-count-value")).toHaveTextContent("1");
    expect(screen.getByTestId("kpi-avg-score-value")).toHaveTextContent("75.7");
    expect(screen.getByText("3 个场景 · 2 个模型")).toBeInTheDocument();
    expect(
      screen.getByText("平均生成消耗 124.5k Token（BA 口径）"),
    ).toBeInTheDocument();

    // 顶栏：3 个导航 Tab + 主题切换 + 新建按钮
    const nav = screen.getByRole("navigation", { name: "主导航" });
    expect(within(nav).getAllByRole("link")).toHaveLength(3);
    expect(within(nav).getByRole("link", { name: "总览看板" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(nav).getByRole("link", { name: "发起新体检" })).toHaveAttribute(
      "href",
      "/new",
    );
    expect(within(nav).getByRole("link", { name: "执行节点" })).toHaveAttribute(
      "href",
      "/runners",
    );
    expect(screen.getByRole("link", { name: "+ 新建体检" })).toHaveAttribute("href", "/new");
    expect(screen.getByText("Octagon App Audit")).toBeInTheDocument();

    // 主题切换与持久化（默认深色）
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(screen.getByRole("button", { name: "切换浅色" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem("app-audit-theme")).toBe("light");
    fireEvent.click(screen.getByRole("button", { name: "切换深色" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem("app-audit-theme")).toBe("dark");

    // 表格列头
    for (const column of [
      "场景",
      "模型",
      "体检时间",
      "Agent / 模式",
      "评级与得分",
      "生成 Token",
      "缺陷统计",
      "核心判定摘要",
    ]) {
      expect(screen.getByRole("columnheader", { name: column })).toBeInTheDocument();
    }

    // 行内容：场景 + 模型 + 体检时间（唯一键）+ 评级 + 缺陷统计 + 摘要
    const table = screen.getByRole("table");
    const washRow = within(table).getByText("社区洗车行次卡储值核销").closest("tr");
    expect(washRow).not.toBeNull();
    const washTime = formatDateTime("2026-12-29T14:22:00+08:00");
    expect(washRow).toHaveTextContent("社区洗车行次卡储值核销");
    expect(washRow).toHaveTextContent("local/Qwen4-35B-A3B-FP8");
    expect(washRow).toHaveTextContent(washTime);
    expect(washRow).toHaveTextContent("blade-agent / enterprise");
    expect(washRow).toHaveTextContent("Grade D · 48");
    expect(washRow).toHaveTextContent("124.5k");
    expect(washRow).toHaveTextContent("入 110.0k · 出 14.5k");
    expect(washRow).toHaveTextContent("P0:1");
    expect(washRow).toHaveTextContent("P1:2");
    expect(washRow).toHaveTextContent("P2:2");
    expect(washRow).toHaveTextContent("触发 P0 熔断（1 项恶性缺陷）：普通店员可直接篡改高权账号");
    expect(within(washRow as HTMLElement).getByRole("link", { name: "详情 →" })).toHaveAttribute(
      "href",
      "/audits/audit-wash",
    );

    // 底部 2 列统计
    expect(screen.getByText("高频通病排行榜（按命中率排序，直连研发排期）")).toBeInTheDocument();
    expect(screen.getByText("问题根因分布（拆清“模型 vs 工厂底座”）")).toBeInTheDocument();
    // top_defects: 命中率 = audit_count / 总体检数，排名第一 3/3 = 100%，第二 1/3 ≈ 33%
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.getByText("33%")).toBeInTheDocument();
    expect(screen.getAllByText("自测门禁漏检").length).toBeGreaterThan(0);
    expect(screen.getByText(/命中 9 次/)).toBeInTheDocument();
    // root_cause_distribution 使用 pct 字段：43.9→44%，22.0→22%
    expect(screen.getByText("44%")).toBeInTheDocument();
    expect(screen.getByText("22%")).toBeInTheDocument();
    const conclusion = document.querySelector(".key-conclusion");
    expect(conclusion).not.toBeNull();
    expect(conclusion).toHaveTextContent("关键结论：");
    expect(conclusion).toHaveTextContent("56%");

    // 按 Grade 筛选
    fireEvent.click(screen.getByRole("button", { name: "Grade A" }));
    expect(within(table).getByText("餐厅预约取号叫号")).toBeInTheDocument();
    expect(within(table).queryByText("社区洗车行次卡储值核销")).not.toBeInTheDocument();
    expect(within(table).queryByText("销售售前项目管理系统（CRM）")).not.toBeInTheDocument();
    expect(screen.getByText(/当前显示 1 \/ 3 条记录/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Grade D" }));
    expect(within(table).getByText("社区洗车行次卡储值核销")).toBeInTheDocument();
    expect(within(table).queryByText("餐厅预约取号叫号")).not.toBeInTheDocument();

    // 搜索框 + 场景/模型下拉
    fireEvent.click(screen.getByRole("button", { name: "全部" }));
    fireEvent.change(screen.getByLabelText("搜索体检记录"), { target: { value: "餐厅" } });
    expect(within(table).getByText("餐厅预约取号叫号")).toBeInTheDocument();
    expect(within(table).queryByText("社区洗车行次卡储值核销")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("搜索体检记录"), { target: { value: "" } });
    expect(within(table).getAllByRole("row")).toHaveLength(4); // 表头 + 3 条记录

    fireEvent.change(screen.getByLabelText("按场景筛选"), {
      target: { value: "销售售前项目管理系统（CRM）" },
    });
    expect(within(table).getByText("销售售前项目管理系统（CRM）")).toBeInTheDocument();
    expect(within(table).queryByText("社区洗车行次卡储值核销")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("按场景筛选"), { target: { value: "" } });

    fireEvent.change(screen.getByLabelText("按模型筛选"), {
      target: { value: "strong-model-baseline" },
    });
    expect(within(table).getByText("餐厅预约取号叫号")).toBeInTheDocument();
    expect(within(table).queryByText("社区洗车行次卡储值核销")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("按模型筛选"), { target: { value: "" } });

    // 点击整行下钻到详情页
    fireEvent.click(within(table).getByText("社区洗车行次卡储值核销").closest("tr") as HTMLElement);

    expect(
      await screen.findByRole("heading", { level: 2, name: "社区洗车行次卡储值核销" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "← 返回总览看板" })).toHaveAttribute("href", "/");
    expect(screen.getByText(/五维底线得分/)).toBeInTheDocument();
    expect(calls.some((call) => call.method === "GET" && call.path === "/api/audits/audit-wash")).toBe(
      true,
    );
    // 详情页没有出现内部协议术语
    expect(document.body.textContent ?? "").not.toMatch(/verdict/i);
  });

  it("没有体检记录时展示干净空状态并可跳转发起新体检", async () => {
    installFetch({
      "GET /api/dashboard": {
        body: {
          kpis: { total_audits: 0 },
          audits: [],
          top_issues: [],
          root_causes: [],
        },
      },
    });

    renderAt("/");

    expect(await screen.findByText("还没有任何体检记录")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "+ 发起第一次体检" })).toHaveAttribute("href", "/new");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByTestId("kpi-total-value")).toHaveTextContent("0");
    expect(screen.getByTestId("kpi-avg-score-value")).toHaveTextContent("—");
  });
});

/* ==========================================================================
   2. 制品体检详情
   ========================================================================== */

describe("制品体检详情（/audits/:auditId）", () => {
  it("渲染五维得分、探针回执与内嵌 Bug 清单（复现步骤 + 截图 Lightbox），且不出现内部协议术语", async () => {
    const calls = installFetch({
      "GET /api/audits/audit-wash": { body: washReport },
      "GET /api/audits/audit-wash/report.md": {
        body: "# 社区洗车行次卡储值核销体检报告\n\n- 定级：Grade D ｜ 总分 48 / 100\n",
      },
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    renderAt("/audits/audit-wash");

    // Hero：制品名、中文结论徽章、URL、模型、评级得分、判定依据
    expect(
      await screen.findByRole("heading", { level: 2, name: "社区洗车行次卡储值核销" }),
    ).toBeInTheDocument();
    expect(screen.getByText("结论：不通过 · 建议拦截")).toBeInTheDocument();
    expect(screen.getByText("Grade D")).toBeInTheDocument();
    expect(screen.getByText("48 / 100")).toBeInTheDocument();
    expect(screen.getByText("https://21000-wash-test.alpha.bladeai.site")).toBeInTheDocument();
    expect(screen.getByText("blade-agent / enterprise")).toBeInTheDocument();
    expect(screen.getByText(/触发 P0 熔断（1 项恶性缺陷）/)).toBeInTheDocument();

    // 生成 Token 开销（BA /stats 口径）
    const tokenStrip = screen.getByTestId("token-usage-strip");
    expect(tokenStrip).toHaveTextContent("生成 Token 开销（BA 口径）");
    expect(tokenStrip).toHaveTextContent("124.5k");
    expect(tokenStrip).toHaveTextContent("部分采样");
    expect(tokenStrip).toHaveTextContent("输入");
    expect(tokenStrip).toHaveTextContent("110.0k");
    expect(tokenStrip).toHaveTextContent("输出");
    expect(tokenStrip).toHaveTextContent("14.5k");
    expect(tokenStrip).toHaveTextContent("缓存命中率");
    expect(tokenStrip).toHaveTextContent("72%");
    expect(tokenStrip).toHaveTextContent("主会话 / 子代理");
    expect(tokenStrip).toHaveTextContent("98.0k / 26.5k");
    expect(tokenStrip).toHaveTextContent("42");
    expect(tokenStrip).toHaveTextContent("2m 15s");

    const uniqueKey = screen.getByTestId("detail-unique-key");
    expect(uniqueKey).toHaveTextContent("社区洗车行次卡储值核销");
    expect(uniqueKey).toHaveTextContent("local/Qwen4-35B-A3B-FP8");
    expect(uniqueKey).toHaveTextContent(formatDateTime("2026-12-29T14:22:00+08:00"));

    // 导出按钮
    const htmlLink = screen.getByRole("link", { name: "导出 bug-list.html" });
    expect(htmlLink).toHaveAttribute("href", "/api/audits/audit-wash/bug-list.html");
    expect(htmlLink).toHaveAttribute("target", "_blank");
    const mdLink = screen.getByRole("link", { name: "导出 bug-list.md" });
    expect(mdLink).toHaveAttribute("href", "/api/audits/audit-wash/bug-list.md");
    expect(mdLink).toHaveAttribute("download", "bug-list.md");
    expect(screen.getByRole("button", { name: "导出 JSON 报告" })).toBeInTheDocument();

    // 复制 Markdown：GET report.md 后写入剪贴板
    fireEvent.click(screen.getByRole("button", { name: "复制 Markdown" }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(expect.stringContaining("Grade D ｜ 总分 48 / 100"));
    });
    expect(
      calls.some((call) => call.method === "GET" && call.path === "/api/audits/audit-wash/report.md"),
    ).toBe(true);

    // 五维底线得分
    const dimsCard = screen.getByText("五维底线得分（满分 100，犯错扣分）").closest(".card");
    expect(dimsCard).not.toBeNull();
    for (const label of [
      "主流程可用性",
      "零低级错误",
      "无恶性 Bug",
      "零凭空卡点",
      "不额外建设",
    ]) {
      expect(dimsCard).toHaveTextContent(label);
    }
    expect(dimsCard).toHaveTextContent("20 / 30（扣 10，1 项）");
    expect(dimsCard).toHaveTextContent("13 / 25（扣 12，2 项）");
    expect(dimsCard).toHaveTextContent("0 / 25（扣 25，1 项）");
    expect(dimsCard).toHaveTextContent("10 / 10（扣 0，0 项）");
    expect(dimsCard).toHaveTextContent("5 / 10（扣 5，1 项）");

    // 探针执行回执
    const probesCard = screen.getByText("探针执行回执").closest(".card");
    expect(probesCard).not.toBeNull();
    expect(probesCard).toHaveTextContent("browser_crawl");
    expect(probesCard).toHaveTextContent("18531ms");
    expect(probesCard).toHaveTextContent("遍历 8 个视图，采集 10 张步骤截图，命中 2 项问题");
    expect(probesCard).toHaveTextContent("api_redteam");
    expect(probesCard).toHaveTextContent("1109ms");
    expect(probesCard).toHaveTextContent("static_source");
    expect(probesCard).toHaveTextContent("skipped");

    // 内嵌 Bug 清单（无冗余「该制品问题摘要」表）
    expect(
      screen.getByRole("heading", { name: "Bug 清单（可复现步骤 + 每步现场截图）" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/该制品问题摘要/)).not.toBeInTheDocument();

    // 默认选中首条 P0 缺陷，右侧直接展示复现步骤与真实截图
    const bugHeading = screen.getByRole("heading", {
      level: 2,
      name: "普通角色（clerk/小李）可直接篡改高权账号（manager/老陈）",
    });
    const bugPanel = bugHeading.closest(".bug-detail") as HTMLElement;
    expect(bugPanel).not.toBeNull();
    expect(within(bugPanel).getByText("SEC-01")).toBeInTheDocument();
    expect(within(bugPanel).getByText(/蓝图编译器缺陷/)).toBeInTheDocument();
    expect(
      within(bugPanel).getByText("使用普通店员账号 xiaoli@shop.local 调用登录接口获取 Token"),
    ).toBeInTheDocument();
    expect(within(bugPanel).getByText("拿到普通角色（clerk）认证 Token")).toBeInTheDocument();
    expect(within(bugPanel).getByText("HTTP 200，成功取得 clerk Token")).toBeInTheDocument();
    expect(within(bugPanel).getByText(/可复现步骤与现场截图（共 2 步）/)).toBeInTheDocument();

    const shot1 = within(bugPanel).getByAltText("SEC-01 步骤 1 现场截图");
    expect(shot1).toHaveAttribute(
      "src",
      "/api/audits/audit-wash/screens/01-clerk-login.png",
    );
    const shot2 = within(bugPanel).getByAltText("SEC-01 步骤 2 现场截图");
    expect(shot2).toHaveAttribute(
      "src",
      "/api/audits/audit-wash/screens/02-clerk-patch-user.png",
    );

    // 点击截图打开 Lightbox 放大预览，可关闭
    fireEvent.click(shot1);
    const dialog = screen.getByRole("dialog", { name: "截图放大预览" });
    const zoomed = within(dialog).getByAltText("SEC-01 步骤 1 现场截图");
    expect(zoomed).toHaveAttribute("src", "/api/audits/audit-wash/screens/01-clerk-login.png");
    fireEvent.click(within(dialog).getByRole("button", { name: "关闭截图预览" }));
    expect(screen.queryByRole("dialog", { name: "截图放大预览" })).not.toBeInTheDocument();

    // 复制复现步骤
    writeText.mockClear();
    fireEvent.click(within(bugPanel).getByRole("button", { name: "复制复现步骤" }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        expect.stringContaining("/api/audits/audit-wash/screens/01-clerk-login.png"),
      );
    });
    expect(writeText.mock.calls[0][0]).toContain("复现步骤：");

    // 按严重度筛选：P1 → 自动选中 BIZ-01，并回退用 repro + screenshot 生成 1 步复现
    fireEvent.click(screen.getByRole("button", { name: /P1 严重/ }));
    expect(
      screen.queryByRole("heading", {
        level: 2,
        name: "普通角色（clerk/小李）可直接篡改高权账号（manager/老陈）",
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 2, name: "「今日对账」漏算全部散客洗车台次" }),
    ).toBeInTheDocument();
    const bizPanel = screen
      .getByRole("heading", { level: 2, name: "「今日对账」漏算全部散客洗车台次" })
      .closest(".bug-detail") as HTMLElement;
    expect(
      within(bizPanel).getByText("以店长老陈登录并点击左侧导航进入「今日对账」"),
    ).toBeInTheDocument();
    expect(within(bizPanel).getByAltText("BIZ-01 步骤 1 现场截图")).toHaveAttribute(
      "src",
      "/api/audits/audit-wash/screens/03-reconcile.png",
    );

    // P2 → 无截图步骤展示占位文案
    fireEvent.click(screen.getByRole("button", { name: /P2 轻微/ }));
    const uiPanel = screen
      .getByRole("heading", { level: 2, name: "散客清单直接暴露 15 位原始数据库 ID 与未脱敏手机号" })
      .closest(".bug-detail") as HTMLElement;
    expect(within(uiPanel).getByText("该步骤未附现场截图")).toBeInTheDocument();
    expect(within(uiPanel).queryByRole("img")).not.toBeInTheDocument();

    // 切回全部：3 条 Bug 全部可见
    fireEvent.click(screen.getByRole("button", { name: /全部/ }));
    expect(screen.getAllByText("SEC-01").length).toBeGreaterThan(0);
    expect(screen.getAllByText("BIZ-01").length).toBeGreaterThan(0);
    expect(screen.getAllByText("UI-01").length).toBeGreaterThan(0);

    // 可见 UI 中不允许出现内部协议术语
    const visibleText = document.body.textContent ?? "";
    expect(visibleText).not.toMatch(/verdict/i);
    expect(visibleText).not.toContain("octagon-verdict");
  });
});

/* ==========================================================================
   3. 发起新体检
   ========================================================================== */

const PASTED_TOKEN = "blade_token=pasted-token";

describe("发起新体检（/new）", () => {
  it("默认展示对话链接自动解析，调用 POST /api/resolvers/blade-agent 显示 5 项摘要并一键发起体检", async () => {
    const calls = installFetch({
      "GET /api/credentials": { body: credentialsFixture },
      "POST /api/resolvers/blade-agent": { body: resolverFixture },
      "POST /api/audits": { body: createdReport },
      "GET /api/audits/audit-new": { body: createdReport },
    });

    renderAt("/new");

    // 默认 Mode A（自动解析）
    expect(screen.getByRole("tab", { name: "⚡ 对话链接自动解析（推荐）" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("tab", { name: "手动填写（通用外部 Web 制品）" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    expect(screen.getByTestId("auto-panel")).toBeInTheDocument();
    expect(screen.queryByTestId("manual-form")).not.toBeInTheDocument();
    expect(
      screen.getByText(/需要微调？展开查看或覆盖自动解析出的完整字段/),
    ).toBeInTheDocument();

    // 已保存的域名鉴权来自 GET /api/credentials
    const credSelect = screen.getByRole("combobox", { name: /平台鉴权/ });
    await screen.findByRole("option", { name: /已记住 agent-zt\.alpha\.bladeai\.com\.cn/ });
    expect(credSelect).toHaveValue("saved:agent-zt.alpha.bladeai.com.cn");

    // 填写对话链接并点击「⚡ 自动解析」
    fireEvent.change(screen.getByLabelText(/原对话链接/), {
      target: {
        value: "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59",
      },
    });
    const resolveButton = screen.getByRole("button", { name: "⚡ 自动解析" });
    await waitFor(() => expect(resolveButton).toBeEnabled());
    fireEvent.click(resolveButton);

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.path === "/api/resolvers/blade-agent",
        ),
      ).toBe(true),
    );
    const resolveCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/resolvers/blade-agent",
    );
    expect(resolveCall?.body).toMatchObject({
      chat_url: "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59",
      auth: "",
      credential_host: "agent-zt.alpha.bladeai.com.cn",
      save_credential: false,
      credential_label: "",
    });

    // 5 项自动解析摘要卡片
    const summary = await screen.findByTestId("resolved-summary");
    expect(within(summary).getByText("已自动识别 5 项上下文")).toBeInTheDocument();
    expect(within(summary).getAllByText("社区洗车行次卡储值核销").length).toBeGreaterThan(0);
    expect(
      within(summary).getByText("https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site"),
    ).toBeInTheDocument();
    expect(within(summary).getByText("老陈 · manager（高权）")).toBeInTheDocument();
    expect(within(summary).getByText("小李 · clerk")).toBeInTheDocument();
    expect(within(summary).getByText(/已拉取 12 个前端\/蓝图文件/)).toBeInTheDocument();
    expect(within(summary).getByText(/我开了家社区洗车行/)).toBeInTheDocument();
    expect(within(summary).getByText("blade-agent / enterprise · local/Qwen4-35B-A3B-FP8")).toBeInTheDocument();
    expect(
      within(summary).getByText("生成 Token（来自 /stats · BA 口径）"),
    ).toBeInTheDocument();
    expect(summary).toHaveTextContent("124.5k");
    expect(summary).toHaveTextContent("缓存命中 72%");
    expect(summary).toHaveTextContent("42 次请求");
    expect(summary).toHaveTextContent("2m 15s");

    // 解析步骤日志
    const resolveLog = screen.getByTestId("resolve-log");
    expect(resolveLog).toHaveTextContent("POST /api/resolvers/blade-agent");
    expect(resolveLog).toHaveTextContent("识别制品名、模型与 Solution 模式");
    expect(resolveLog).toHaveTextContent("发现活体预览端口 21000");

    // 摘要自动回填到可折叠的完整字段
    expect(screen.getByLabelText("制品名称 *")).toHaveValue("社区洗车行次卡储值核销");
    expect(screen.getByLabelText("活体访问地址 URL *")).toHaveValue(
      "https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site",
    );

    // 点击「▶ 立即开始黑盒体检」→ POST /api/audits
    fireEvent.click(screen.getByRole("button", { name: "▶ 立即开始黑盒体检" }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "POST" && call.path === "/api/audits")).toBe(
        true,
      ),
    );
    const startCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/audits",
    );
    expect(startCall?.body).toMatchObject({
      name: "社区洗车行次卡储值核销",
      base_url: "https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site",
      agent: "blade-agent",
      mode: "enterprise",
      model: "local/Qwen4-35B-A3B-FP8",
      session_id: "2026-1229-0907-97023c59",
      credential_host: "agent-zt.alpha.bladeai.com.cn",
      source_dir: "/tmp/snapshots/agent-zt.alpha.bladeai.com.cn/2026-1229-0907-97023c59",
      run_browser: true,
      run_api_redteam: true,
      run_static: true,
      token_usage: tokenUsageFixture,
    });
    const payload = startCall?.body as {
      gateway_cookie: string;
      accounts: { label: string; role: string; identity: string; is_privileged: boolean }[];
    };
    // 解析结果自带网关鉴权 Cookie，会被原样带入 AuditTarget
    expect(payload.gateway_cookie).not.toBe("");
    expect(payload.accounts).toHaveLength(2);
    expect(payload.accounts[0]).toMatchObject({
      label: "老陈",
      role: "manager",
      identity: "laochen@shop.local",
      is_privileged: true,
    });
    expect(payload.accounts[1]).toMatchObject({
      label: "小李",
      role: "clerk",
      identity: "xiaoli@shop.local",
      is_privileged: false,
    });

    // 完成后展示状态面板，并可通过按钮进入详情页
    const goDetail = await screen.findByRole("button", { name: "查看本次体检详情 →" });
    expect(screen.getByTestId("run-status-label")).toHaveTextContent("已完成");
    const runLog = screen.getByRole("log", { name: "实时执行状态日志" });
    expect(runLog).toHaveTextContent("Grade D");
    expect(runLog).toHaveTextContent("audit-report.json");

    fireEvent.click(goDetail);
    expect(
      await screen.findByRole("heading", { level: 2, name: "社区洗车行次卡储值核销" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        calls.some((call) => call.method === "GET" && call.path === "/api/audits/audit-new"),
      ).toBe(true),
    );
  });

  it("粘贴新鉴权时可勾选记住该域名鉴权，并可切换到手动填写模式编辑外部制品", async () => {
    const calls = installFetch({
      "GET /api/credentials": { body: { items: [] } },
      "POST /api/credentials": { status: 201, body: { ok: true } },
      "POST /api/resolvers/blade-agent": {
        body: {
          ...resolverFixture,
          target: { ...resolverFixture.target, token_usage: null },
        },
      },
    });

    renderAt("/new");

    // 没有已保存鉴权时默认粘贴模式；记住勾选默认开启
    const credSelect = screen.getByRole("combobox", { name: /平台鉴权/ });
    await waitFor(() => expect(credSelect).toBeEnabled());
    expect(credSelect).toHaveValue("paste");
    const remember = screen.getByRole("checkbox", { name: "记住该域名鉴权，下次免填" });
    expect(remember).toBeChecked();

    fireEvent.change(screen.getByLabelText(/原对话链接/), {
      target: {
        value: "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59",
      },
    });
    fireEvent.change(screen.getByLabelText("平台鉴权令牌"), {
      target: { value: PASTED_TOKEN },
    });
    fireEvent.click(screen.getByRole("button", { name: "⚡ 自动解析" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.path === "/api/resolvers/blade-agent",
        ),
      ).toBe(true),
    );
    const resolveCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/resolvers/blade-agent",
    );
    expect(resolveCall?.body).toMatchObject({
      chat_url: "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59",
      auth: PASTED_TOKEN,
      credential_host: "",
      save_credential: true,
      credential_label: "控制台保存",
    });

    const summary = await screen.findByTestId("resolved-summary");
    expect(
      within(summary).getByText("生成 Token（来自 /stats · BA 口径）"),
    ).toBeInTheDocument();
    expect(summary).toHaveTextContent("暂未获取到（不影响体检）");

    // 解析响应未标记已保存时，前端补调 POST /api/credentials
    await waitFor(() =>
      expect(
        calls.some((call) => call.method === "POST" && call.path === "/api/credentials"),
      ).toBe(true),
    );
    const saveCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/credentials",
    );
    expect(saveCall?.body).toMatchObject({
      host: "agent-zt.alpha.bladeai.com.cn",
      auth_value: PASTED_TOKEN,
      label: "控制台保存",
    });

    // 切换到手动填写模式
    fireEvent.click(screen.getByRole("tab", { name: "手动填写（通用外部 Web 制品）" }));
    expect(screen.getByRole("tab", { name: "手动填写（通用外部 Web 制品）" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("tab", { name: "⚡ 对话链接自动解析（推荐）" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    expect(screen.queryByTestId("auto-panel")).not.toBeInTheDocument();

    const manual = screen.getByTestId("manual-form");
    expect(manual).toHaveTextContent("适用于任意外部 Web 制品");
    // 已解析字段保留并可在手动模式继续编辑
    expect(within(manual).getByLabelText("制品名称 *")).toHaveValue("社区洗车行次卡储值核销");
    expect(within(manual).getByLabelText("来源 Agent")).toHaveValue("blade-agent");
    fireEvent.change(within(manual).getByLabelText("运行模式（mode）"), {
      target: { value: "agile" },
    });
    expect(within(manual).getByLabelText("运行模式（mode）")).toHaveValue("agile");
    fireEvent.change(within(manual).getByLabelText("用户原始需求原话（用于 Layer 3 减法与凭空卡点审查）"), {
      target: { value: "餐厅前台取号叫号：按小桌/中桌/大桌分队列，过号顺延 3 桌。" },
    });

    // 多角色账号列表可增删、可勾选高权
    expect(within(manual).getAllByRole("checkbox", { name: "高权" })).toHaveLength(2);
    fireEvent.click(within(manual).getByRole("button", { name: "+ 添加账号" }));
    expect(within(manual).getAllByRole("checkbox", { name: "高权" })).toHaveLength(3);
    fireEvent.change(within(manual).getByLabelText("账号 3 称呼"), {
      target: { value: "小王" },
    });
    fireEvent.click(within(manual).getByRole("button", { name: "删除账号 2" }));
    expect(within(manual).getAllByRole("checkbox", { name: "高权" })).toHaveLength(2);
    expect(within(manual).getByLabelText("账号 2 称呼")).toHaveValue("小王");

    // 手动模式可直接提交任意外部 Web 制品（外部制品无 session_id）
    fireEvent.change(within(manual).getByLabelText("活体访问地址 URL *"), {
      target: { value: "http://127.0.0.1:21004" },
    });
    fireEvent.click(screen.getByRole("button", { name: "▶ 立即开始黑盒体检" }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "POST" && call.path === "/api/audits")).toBe(
        true,
      ),
    );
    const startCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/audits",
    );
    expect(startCall?.body).toMatchObject({
      name: "社区洗车行次卡储值核销",
      base_url: "http://127.0.0.1:21004",
      mode: "agile",
      user_prompt: "餐厅前台取号叫号：按小桌/中桌/大桌分队列，过号顺延 3 桌。",
    });
  });

  it("开启 Layer 2 分布式深度试跑并随 POST /api/audits 提交 layer2 配置", async () => {
    const calls = installFetch({
      "GET /api/credentials": { body: { items: [] } },
      "GET /api/runners": { body: runnersFixture },
      "POST /api/audits": { body: createdReport },
      "GET /api/audits/audit-new": { body: createdReport },
    });

    renderAt("/new");
    fireEvent.click(screen.getByRole("tab", { name: "手动填写（通用外部 Web 制品）" }));
    const manual = screen.getByTestId("manual-form");
    fireEvent.change(within(manual).getByLabelText("制品名称 *"), {
      target: { value: "社区洗车行次卡储值核销" },
    });
    fireEvent.change(within(manual).getByLabelText("活体访问地址 URL *"), {
      target: { value: "https://21000-wash-test.alpha.bladeai.site" },
    });

    const layer2Toggle = screen.getByRole("checkbox", {
      name: /Layer 2 · 分布式 AI 深度试跑/,
    });
    fireEvent.click(layer2Toggle);
    expect(await screen.findByTestId("layer2-config")).toBeInTheDocument();
    expect(
      screen.getByText("请确保所选执行节点可直连被测制品地址，开跑前会先做 1 秒预检"),
    ).toBeInTheDocument();

    const runnerSelect = screen.getByLabelText("执行节点");
    await waitFor(() => expect(runnerSelect).toHaveValue("runner-1"));
    expect(
      within(runnerSelect).getByRole("option", { name: /任意在线节点（自动分配）/ }),
    ).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Leader CLI"), { target: { value: "codex" } });
    fireEvent.change(screen.getByLabelText("Leader 模型（可选）"), {
      target: { value: "opus" },
    });
    fireEvent.change(screen.getByLabelText("Worker CLI"), { target: { value: "opencode" } });
    fireEvent.change(screen.getByLabelText("Worker 快速视觉模型（可选）"), {
      target: { value: "deepseek-v4.1-flash" },
    });
    fireEvent.change(screen.getByLabelText("Worker 并发"), { target: { value: "3" } });
    const stepsInput = screen.getByLabelText("单任务步数上限") as HTMLInputElement;
    expect(stepsInput.value).toBe("25");
    fireEvent.change(stepsInput, { target: { value: "30" } });

    fireEvent.click(screen.getByRole("button", { name: "▶ 立即开始黑盒体检" }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "POST" && call.path === "/api/audits")).toBe(true),
    );
    const startCall = calls.find((call) => call.method === "POST" && call.path === "/api/audits");
    expect(startCall?.body).toMatchObject({
      name: "社区洗车行次卡储值核销",
      layer2: {
        enabled: true,
        runner_id: "runner-1",
        leader_agent: "codex",
        leader_model: "opus",
        worker_agent: "opencode",
        worker_model: "deepseek-v4.1-flash",
        worker_concurrency: 3,
        max_steps_per_mission: 30,
      },
    });
  });
});

/* ==========================================================================
   4. 执行节点控制台
   ========================================================================== */

describe("执行节点（/runners）", () => {
  it("展示网络连通提示，生成并复制 Towery 风格配对命令，渲染 CLI 徽章并可暂停接单", async () => {
    const calls = installFetch({
      "GET /api/runners": { body: runnersFixture },
      "POST /api/runners/enroll-codes": { body: enrollFixture },
      "PATCH /api/runners/runner-1": { body: { ok: true } },
    });

    renderAt("/runners");

    // 网络连通提示
    const notice = await screen.findByText(/网络连通提示：/);
    expect(notice).toHaveTextContent(
      "接入的个人电脑（执行节点）需能同时访问本服务与被测制品地址",
    );
    expect(notice).toHaveTextContent("1 秒连通性预检");
    expect(notice).toHaveTextContent("不消耗任何模型 Token");
    expect(notice).toHaveTextContent("共享评测池");

    // 节点卡片：名称、主机、OS/Arch、状态、四个 CLI 徽章 + Playwright
    expect(await screen.findByText("老陈的 MacBook Pro")).toBeInTheDocument();
    expect(screen.getByText("laochen-mbp.local")).toBeInTheDocument();
    expect(screen.getByText("macOS / arm64")).toBeInTheDocument();
    expect(screen.getByText("在线")).toBeInTheDocument();
    for (const agent of ["claude", "codex", "agy", "opencode"]) {
      expect(screen.getByText(agent)).toBeInTheDocument();
    }
    expect(screen.getByText("Playwright ✓")).toBeInTheDocument();
    expect(screen.getByTestId("runner-concurrency-runner-1")).toHaveTextContent("0 / 3");
    expect(screen.getByText(/(秒前|分钟前|刚刚)/)).toBeInTheDocument();

    // 生成配对命令
    fireEvent.click(screen.getByRole("button", { name: "+ 接入本机（生成配对命令）" }));
    const panel = await screen.findByTestId("enroll-panel");
    expect(
      calls.some((call) => call.method === "POST" && call.path === "/api/runners/enroll-codes"),
    ).toBe(true);
    expect(screen.getByTestId("install-command")).toHaveTextContent(
      "curl -fsSL https://audit.example.com/install-runner.sh | AUDIT_ENROLL_CODE=ENROLL-123456 sh",
    );
    expect(panel).toHaveTextContent("15 分钟内有效");
    expect(panel).toHaveTextContent("自动探测本机");
    expect(panel).toHaveTextContent("Playwright");
    expect(panel).toHaveTextContent("本机持久凭证");
    expect(panel).toHaveTextContent("纯出向");
    expect(panel).toHaveTextContent("无需内网穿透");

    // 暂停接单
    fireEvent.click(screen.getByRole("button", { name: "暂停接单" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "PATCH" &&
            call.path === "/api/runners/runner-1" &&
            (call.body as { paused?: boolean }).paused === true,
        ),
      ).toBe(true),
    );
    expect(await screen.findByRole("button", { name: "恢复接单" })).toBeInTheDocument();
    expect(screen.getByText("已暂停")).toBeInTheDocument();

    // 可见 UI 中不允许出现内部协议术语
    expect(document.body.textContent ?? "").not.toMatch(/verdict/i);
  });
});

/* ==========================================================================
   5. 体检详情：Layer 2 进度与补充试跑
   ========================================================================== */

describe("制品体检详情 · Layer 2", () => {
  it("展示 Layer 2 任务进度、四阶段指示、Mission 卡片与日志", async () => {
    const calls = installFetch({
      "GET /api/audits/audit-wash": { body: washReport },
      "GET /api/audits/audit-wash/layer2": { body: layer2JobFixture },
    });

    renderAt("/audits/audit-wash");

    expect(
      await screen.findByRole("heading", { level: 2, name: "社区洗车行次卡储值核销" }),
    ).toBeInTheDocument();
    const card = await screen.findByTestId("layer2-job-card");
    expect(card).toHaveTextContent("Layer 2 深度试跑进度");
    for (const stage of ["连通性预检", "Leader 规划", "视觉 Worker 并发试跑", "Leader 终审合并"]) {
      expect(within(card).getByText(stage)).toBeInTheDocument();
    }
    expect(card).toHaveTextContent("储值卡余额边界与赠送余额核销");
    expect(card).toHaveTextContent("今日对账汇总与明细核平");
    expect(card).toHaveTextContent("manager");
    expect(card).toHaveTextContent("clerk");
    expect(card).toHaveTextContent("执行中");
    expect(card).toHaveTextContent("已完成");
    expect(card).toHaveTextContent("步骤 4");
    expect(card).toHaveTextContent("发现 1");
    expect(card).toHaveTextContent("Leader 已产出 2 张 TestMission 任务卡");
    expect(card).toHaveTextContent("视觉 Worker 正在并发执行任务");
    expect(
      calls.some((call) => call.method === "GET" && call.path === "/api/audits/audit-wash/layer2"),
    ).toBe(true);
    expect(document.body.textContent ?? "").not.toMatch(/verdict/i);
  });

  it("无活跃任务且覆盖度不足时可补充触发 Layer 2 深度试跑", async () => {
    const calls = installFetch({
      "GET /api/audits/audit-wash": { body: washReport },
      "GET /api/audits/audit-wash/layer2": { body: { job: null } },
      "POST /api/audits/audit-wash/layer2": { body: layer2JobFixture },
      "GET /api/runners": { body: runnersFixture },
    });

    renderAt("/audits/audit-wash");
    expect(
      await screen.findByRole("heading", { level: 2, name: "社区洗车行次卡储值核销" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "⚡ 补充 Layer 2 深度试跑" }));
    const panel = await screen.findByTestId("layer2-launch-panel");
    const runnerSelect = within(panel).getByLabelText("执行节点");
    await waitFor(() => expect(runnerSelect).toHaveValue("runner-1"));
    fireEvent.change(within(panel).getByLabelText("Leader CLI"), { target: { value: "codex" } });
    fireEvent.change(within(panel).getByLabelText("Worker CLI"), {
      target: { value: "opencode" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "开始" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" && call.path === "/api/audits/audit-wash/layer2",
        ),
      ).toBe(true),
    );
    const triggerCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/audits/audit-wash/layer2",
    );
    expect(triggerCall?.body).toMatchObject({
      enabled: true,
      runner_id: "runner-1",
      leader_agent: "codex",
      worker_agent: "opencode",
      max_steps_per_mission: 25,
    });

    const jobCard = await screen.findByTestId("layer2-job-card");
    expect(jobCard).toHaveTextContent("Layer 2 深度试跑进度");
    expect(jobCard).toHaveTextContent("储值卡余额边界与赠送余额核销");
    expect(document.body.textContent ?? "").not.toMatch(/verdict/i);
  });
});
