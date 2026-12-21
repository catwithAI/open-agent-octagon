# 内核接口与极简控制台

> 详细设计规格见 [`docs/specs/261218-kernel-api-and-console/design.md`](specs/261218-kernel-api-and-console/design.md)。

## 前端定位与结构（`kernel/web/`）

`kernel/web/` 是围绕执行内核三契约（`RunSpec` / `EvidenceBundle` / `Verdict`）重建的**极简中文控制台**，
技术栈为 React 18 + Vite + TypeScript + `react-router-dom`，不引入重型 UI 框架，支持**明暗主题切换**。

源码结构：

```text
kernel/web/src/
├── App.tsx                       # 4 个主路由
├── api/
│   ├── client.ts                 # 内核 REST / SSE API 封装
│   └── types.ts                  # RunSpec / EvidenceBundle / Verdict / Run 类型定义
├── components/
│   ├── Layout.tsx                # 顶栏导航（执行记录 / 评测场景 / + 发起执行）+ 健康状态 + 主题切换
│   ├── ModelCombobox.tsx         # 自定义可搜索模型下拉框
│   ├── Badges.tsx / CopyButton.tsx / JsonView.tsx / StateMessage.tsx
│   └── run/
│       ├── ScoreTab.tsx          # 评分与结果（四态 Verdict、硬门禁、软发现）
│       ├── TraceTab.tsx          # 可读执行过程时间线 + 运行中 SSE 实时流
│       ├── ArtifactsTab.tsx      # 产物文件树 + 文本/代码/Office 预览 + 下载
│       ├── ArtifactPreview.tsx / OfficePreview.tsx
│       ├── WireTab.tsx           # Wire 抓包摘要与请求时间线
│       └── DeveloperDrawer.tsx   # 原始 EvidenceBundle / Verdict JSON 与复现命令抽屉
├── lib/                          # artifacts / format / runSpec / theme
└── pages/
    ├── RunsPage.tsx              # /                 执行记录总览
    ├── NewRunPage.tsx            # /new              发起执行（RunSpec v1）
    ├── RunDetailPage.tsx         # /runs/:runId      执行详情与 Attempt 检视
    └── EnvsPage.tsx              # /envs             评测场景目录
```

### 四个核心视图

1. **`/` — 执行记录（`RunsPage`）**
   - 展示历史 Run 列表（Run ID、场景/任务、Agent × Model、状态、Attempt 摘要、耗时、创建时间）；
   - 支持按状态与关键字筛选，存在运行中任务时自动轮询刷新。

2. **`/new` — 发起执行（`NewRunPage`）**
   - 基于标准 `octagon-run-spec-v1` 构造执行请求，右侧提供实时 JSON 预览与一键复制；
   - 选择场景与任务、选择 Agent（含无凭据冒烟用的 `fake` 与各真实 Agent）及可搜索模型下拉框（`ModelCombobox`）；
   - `budget` 中的超时与成本上限为**可选**配置，高级资产挂载（`skill / solution / plugin / miniapp`）默认折叠；
   - 提交调用 `POST /api/v1/runs`，创建后直接跳转至 `/runs/:runId`。

3. **`/runs/:runId`（含 `/runs/:runId/attempts/:attemptId`）— 执行详情（`RunDetailPage`）**
   - 顶部摘要条展示 Run/Attempt 状态、停止按钮（运行中可用）、Attempt 切换、Provenance 四锚信息与开发者抽屉入口；
   - 当执行对象为 `blade-agent` 且后端配置了 Blade Web 地址时，支持**一键跳转至 BA 对应会话**（`打开 BA 会话 ↗`）；
   - 四个主检视 Tab：
     - **评分与结果（`ScoreTab`）**：四态裁决结果（`PASS` / `WARN` / `BLOCK` / `INFRA_ERROR`）、L1/L2 硬门禁（含 `probe_certified` 标记）、L3 软发现与 `requested_changes`；
     - **执行过程（`TraceTab`）**：运行中直连 `/api/runs/{run_id}/stream` SSE 实时流，完成后呈现可读的执行过程时间线；
     - **产物文件（`ArtifactsTab`）**：产物文件树、文本/代码/JSON 与 bounded Office（docx/pptx/xlsx）安全预览及下载；
     - **Wire 抓包（`WireTab`）**：`wire_summary` 覆盖率与 `/wire/trajectory` 请求明细；`blade-agent` 不经反代时按实际覆盖状态如实展示。

4. **`/envs` — 评测场景（`EnvsPage`）**
   - 只读展示已加载场景的描述、任务列表、评分维度权重、输入物料与前置依赖提示，支持一键携带 `env` 跳转到 `/new`。

---

## 内核 REST API（`/api`）

`kernel/backend/main.py` 默认仅挂载**执行与采集内核面**；非内核历史路由（`skill_eval`、`research_api`、`decision_fork`、`rubric_evolution`、`compare`、`attribute` 等）默认关闭，仅在设置环境变量 `OCTAGON_LEGACY_API=1`（或配置 `octagon.legacy_api: true`）时挂载。

### 1. v1 三契约主接口（跨服务与跨语言标准面）

`kernel/` 与 `octagon-go/` 共同遵守该契约，并由 [`kernel/tests/contract/test_v1_conformance.py`](../kernel/tests/contract/test_v1_conformance.py) 做语言无关一致性校验：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/v1/runs` | 接收严格 `octagon-run-spec-v1`（支持 `fake` 与真实 Agent 调度） |
| `GET` | `/api/v1/runs` | 列出最近 Runs（聚合状态、env、agent/model、attempts 摘要、耗时、成本） |
| `GET` | `/api/v1/runs/{run_id}` | 单个 Run 详情与旗下 Attempt 列表 |
| `POST` | `/api/v1/runs/{run_id}/stop` | 停止运行中的 Run |
| `GET` | `/api/v1/attempts/{attempt_id}/evidence` | 获取只读 `EvidenceBundle`（`octagon-evidence-bundle-v1`） |
| `GET` | `/api/v1/attempts/{attempt_id}/verdict` | 获取只读派生 `Verdict`（`octagon-verdict-v1`，支持 `?baseline_attempt_id=`） |

### 2. 基建与目录发现

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/healthz` | 健康检查、只读模式标识 |
| `GET` | `/api/platform/events` | 平台进程启停与运行事件 |
| `GET` | `/api/envs` | 已加载的场景列表 |
| `GET` | `/api/envs/{name}/{tasks,meta,inputs}` | 场景任务、元信息/评分维度、输入物料预览 |
| `GET` | `/api/agents` | 可用 Agent 列表与健康状态 |
| `GET` | `/api/blade/{config,models}` | Blade Agent 配置（含 `public_web_url`）与可用模型 |
| `GET` | `/api/models/providers` | 已配置的模型 Provider 目录 |
| `GET` | `/api/openrouter/models` | OpenRouter 模型列表 |
| `POST` | `/api/upload` | 输入物料上传 |
| `GET` | `/api/selfcheck` | 内核自检 |

### 3. 执行与证据采集（`/api/runs/*`）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/runs/preflight` | 发起前预检 |
| `POST` / `GET` | `/api/runs` | 兼容创建与历史列表查询 |
| `GET` | `/api/runs/{run_id}` | Run 详情（含所有 Attempt 概况） |
| `POST` | `/api/runs/{run_id}/stop` | 停止运行中的 Run |
| `GET` | `/api/runs/{run_id}/stream` | 实时 SSE 事件流 |
| `GET` | `/api/runs/{run_id}/cost` | 真实账单与成本结算 |
| `GET` | `/api/runs/{run_id}/attempts/{aid}` | 单个 Attempt 详情（含 `score_*`、`security_*`、`wire_*`、`execution_locus` 等） |
| `GET` | `/api/runs/{run_id}/attempts/{aid}/{atif,events,trace,observations,thinking,security_events}` | ATIF 轨迹、原始事件、env trace、思考过程与安全扫描事件 |
| `GET` | `/api/runs/{run_id}/attempts/{aid}/{artifacts,artifact-previews}` | 产物文件树、预览与下载 |
| `GET` / `POST` | `/api/runs/{run_id}/attempts/{aid}/{judge-runs,rejudge}` | Judge 记录与重评 |

> `security_*` 字段来自独立的安全维度离线扫描（`kernel/backend/security/`），与 `score_total` 并列展示、不参与总分计算。`wire_*` 字段是 Wire 子系统写入的摘要列，明细通过下方 Wire 只读路由获取。

### 4. Wire 观测只读路由

由 `kernel/backend/wire/api.py` 提供，仅四条只读路由：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/runs/{run_id}/attempts/{attempt_id}/wire` | canonical wire records 列表 |
| `GET` | `/api/runs/{run_id}/attempts/{attempt_id}/wire/manifest` | wire manifest（各 source 状态、record/call/error 计数） |
| `GET` | `/api/runs/{run_id}/attempts/{attempt_id}/wire/trajectory` | normalizer 产出的 trajectory.json |
| `GET` | `/api/runs/{run_id}/attempts/{attempt_id}/wire/blobs/{ref}` | 下载 content-addressed blob（受 `wire_blob_api_enabled` 门控，默认关闭） |

前端不理解任何厂商私有事件格式，只消费 canonical record。

### 5. Env Attempt Server（内部回调 API）

供 blade skill `tools.py` 和 `mcp_server.py` 调用，不直接暴露给前端，挂载在根路径（非 `/api`）：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/attempts/{attempt_id}/tools/{tool_name}` | 调用 env 工具（同时是 wire `env-inbound` source 的采集点） |
| `GET` | `/attempts/{attempt_id}/trace` | 读取 trace |
| `GET` | `/attempts/{attempt_id}/final_state` | 读取最终状态 |

请求必须校验 `env_token`（Bearer token，attempt 结束后失效）。

### 6. Agent 健康检查示例

`GET /api/agents` 返回各 agent 的可用状态：

```json
{
  "agents": [
    {"name": "blade-agent", "status": "available", "base_url": "http://127.0.0.1:8020"},
    {"name": "claude-code", "status": "available", "cli_path": "/usr/local/bin/claude"},
    {"name": "codex", "status": "not_found", "detail": "codex CLI not in PATH"}
  ]
}
```

`ssh-claude-code` adapter 保留代码但当前不由 dispatch 自动选用，不出现在默认 agent 列表中（详见 [agents.md](./agents.md)）。
