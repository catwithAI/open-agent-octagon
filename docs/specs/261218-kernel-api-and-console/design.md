# OpenAgentOctagon 执行内核接口规范与极简控制台设计

> **日期**：2026-12-18  
> **状态**：Active（执行内核主线设计）  
> **前置契约**：[`docs/specs/261218-platform-split-and-contracts/design.md`](../261218-platform-split-and-contracts/design.md)

---

## 1. 设计目标与原则

随着 `open-agent-octagon` 完成 Monorepo 整合（`packages/release-gate`、`packages/skill-studio`、`packages/evals`、`packages/octagon-go`）与三契约落地（`RunSpec` / `EvidenceBundle` / `Verdict`），主仓回归单一核心定位：**中立、轻量、可审计的执行与采集内核（Execution & Collection Kernel）**。

本次改造遵循三条硬原则：
1. **接口只留执行与采集内核面**：保留 `/api/v1/*` 三契约、`/api/runs/*` 执行采集、`/api/envs*`、`/api/healthz`、`/api/agents`、Wire 抓包反代与 Env Attempt Server；将非内核历史业务（`skill_eval`、`research_api`、`decision_fork`、`rubric-evolution`、`evolution`、`compare`、`attribute`）隔离到 `OCTAGON_LEGACY_API=1` 开关后，默认关闭。
2. **`POST /api/v1/runs` 打通真实 Agent 调度**：不再仅限于 `fake`，支持通过标准 `RunSpec v1` 直接调度 `blade-agent` / `claude-code` / `codex` 等真实 Agent，并补齐 `GET /api/v1/runs`、`GET /api/v1/runs/{run_id}`、`POST /api/v1/runs/{run_id}/stop`。
3. **彻底抛弃旧前端，重建极简内核控制台**：移除原有 35 个页面、46 个 `skillEval` 模块和 148KB 样式表；重建仅包含 **Runs / New Run / Attempt Inspector / Envs** 四个视图的简洁控制台，原生围绕 `RunSpec`、`EvidenceBundle`、`Verdict` 与 `Wire` 展示。

---

## 2. 内核接口清单与边界划分

### 2.1 保留的内核接口（默认开启）

| 分组 | 路径 | 职责 |
|---|---|---|
| **三契约主接口 (`/api/v1/*`)** | `POST /api/v1/runs` | 接收严格 `octagon-run-spec-v1`，支持 `fake`（同步确定性）与真实 Agent（异步 `run_service` 调度） |
| | `GET /api/v1/runs` | 列出最近 Runs（聚合状态、env、agent/model、attempts 摘要、成本、耗时） |
| | `GET /api/v1/runs/{run_id}` | 单个 Run 详情与旗下 Attempt 列表 |
| | `POST /api/v1/runs/{run_id}/stop` | 停止运行中的 Run |
| | `GET /api/v1/attempts/{attempt_id}/evidence` | 获取只读 `EvidenceBundle`（`octagon-evidence-bundle-v1`） |
| | `GET /api/v1/attempts/{attempt_id}/verdict` | 获取只读派生 `Verdict`（`octagon-verdict-v1`，支持 `?baseline_attempt_id=`） |
| **基建与目录发现** | `GET /api/healthz`, `GET /api/platform/events` | 健康检查、只读模式标识、进程启停归因 |
| | `GET /api/envs`, `GET /api/envs/{name}/{tasks,meta,inputs}` | 场景目录、任务定义、评分维度、输入物料预览 |
| | `GET /api/agents`, `GET /api/blade/{config,models}`, `GET /api/models/providers`, `GET /api/openrouter/models` | 可用 Agent 与模型目录 |
| | `POST /api/upload`, `/api/selfcheck*` | 输入上传与内核自检 |
| **执行与证据采集 (`/api/runs/*`)** | `POST /api/runs/preflight`, `POST /api/runs`, `GET /api/runs`, `GET /api/runs/{run_id}`, `POST /api/runs/{run_id}/stop` | 兼容现有 Run 执行控制面 |
| | `GET /api/runs/{run_id}/cost`, `GET /api/runs/{run_id}/stream` | 实时 SSE 事件流与真实账单结算 |
| | `GET /api/runs/{run_id}/attempts/{attempt_id}` 及 `atif` / `events` / `trace` / `observations` / `thinking` / `security_events` / `artifacts` / `artifact-previews` / `judge-runs` / `rejudge` | 完整执行证据、轨迹与产物检视 |
| **Wire 抓包与反代** | `GET /api/runs/{run_id}/attempts/{attempt_id}/wire`, `/manifest`, `/trajectory`, `/blobs/{ref}` | Wire 抓包审计与声明核验 |
| | `backend/wire/proxy_api.py` 反向代理通道 | LLM 请求流量采集 |
| **运行时回调** | `/{attempt_id}/tools/{tool_name}`, `/{attempt_id}/trace`, `/{attempt_id}/final_state` | Env Attempt Server（供 Agent 沙盒回调） |

### 2.2 隔离的非内核历史接口（默认关闭，`OCTAGON_LEGACY_API=1` 开启）

以下接口属于上层业务产品或历史演进实验，不属于执行内核职责，默认不再挂载到 FastAPI 应用：
- `backend/skill_eval/*`（已演进至 `packages/skill-studio`）
- `backend/research_api.py`（profiles / recommendations / experiments / attack-coverage）
- `backend/decision_fork.py`（`/api/runs/{run_id}/decision-forks`）
- `backend/api.py` 中的历史杂项：`/api/rubrics`、`/api/evolution/*`、`/api/rubric-evolution/*`、`/api/runs/{run_id}/compare`、`/api/runs/{run_id}/comparisons`、`/api/runs/{run_id}/attempts/{attempt_id}/attribute`

---

## 3. 极简内核控制台前端设计（`web/`）

### 3.1 技术栈与原则
- 沿用现有 `React 18 + TypeScript + Vite + react-router-dom`，**零新增重型 UI 框架**。
- 单一精简样式系统（`src/styles.css` < 12KB），采用清晰的控制台信息层级（等宽字体展示 ID / Hash / JSON / Cost，语义色标区分 Verdict 四态）。
- 顶栏仅 3 个导航项：**Runs**、**Envs**、以及右侧主按钮 **`+ New Run`**，右上角展示内核健康状态点（`healthz` + `display_only` 标识）。

### 3.2 四个核心视图

1. **`/` — Runs（执行总览）**
   - 紧凑统计条：Total Runs、Running、Agents Ready、Envs Loaded。
   - 筛选条：按状态（All / Running / Completed / Failed）与关键字（Run ID / Env / Agent / Model）过滤。
   - 主表格：Run ID、Env / Task、Agent × Model、状态、Attempts 数、总耗时、创建时间，点击进入 Run 详情；存在运行中任务时自动每 3 秒静默刷新。

2. **`/new` — New Run（基于 `RunSpec v1` 发起执行）**
   - 左栏结构化表单：
     - **Scenario**：选择 Env → 勾选 Task（单选或多选）。
     - **Target**：选择 Agent（含 `fake` 冒烟测试选项及所有已配置真实 Agent）→ 选择或输入 Model → 选择 `policy_mode`（`eval_unrestricted` / `prod_sandbox`）。
     - **Budget**：Timeout（秒）、Repeats、Max Cost USD（可选）。
     - **Assets（可选）**：按 `RunSpec.assets[]` 格式附加 `skill / solution / plugin / miniapp` 引用。
   - 右栏实时预览标准 `octagon-run-spec-v1` JSON（支持复制），提交调用 `POST /api/v1/runs` 后直接跳转至 `/runs/{run_id}`。

3. **`/runs/:runId`（含 `/runs/:runId/attempts/:attemptId`）— Run & Attempt Inspector**
   - 顶部 Run 摘要条：Run ID、Env、状态、Stop 按钮（运行中可用）、Attempt 切换条（支持多 Attempt 切换）。
   - Provenance 四锚信息条：Agent & CLI 版本、Declared vs Verified Model（`model_integrity` 徽章）、`env_dir_hash` / `task_hash`、Wire Coverage、真实 Cost 与 Duration、一键复制 `replay_cmd`。
   - 5 个正交检视 Tab：
     - **Verdict**：四态判决横幅（`PASS` / `WARN` / `BLOCK` / `INFRA_ERROR`）+ L1/L2 硬门禁表（带 `probe_certified` 标记）+ L3 软发现 + `requested_changes` 卡片。
     - **Trace & Live**：运行中实时接入 `/api/runs/{run_id}/stream` SSE 日志；完成后展示 ATIF 步骤时间线（支持折叠查看 tool calls 与输出）。
     - **Wire**：展示 `wire_summary`（coverage / claims_checked / unverified_claims / security_events）并按需加载 `/wire/trajectory` 抓包请求明细。
     - **Artifacts**：左侧产物文件列表，右侧文本/代码/JSON 预览与原文件下载。
     - **Contracts**：原始 `EvidenceBundle`（`octagon-evidence-bundle-v1`）与 `Verdict`（`octagon-verdict-v1`）JSON 检视与复制。

4. **`/envs` — Envs（场景目录）**
   - 只读卡片/列表展示已加载场景：名称、分类、描述、Task 数量、评分维度（含权重）、前置依赖警告。
   - 展开/抽屉可查看 Tasks 列表、输入物料列表及 `meta.yaml` 原文，点击 **Run** 直接携带 `env` 参数进入 `/new`。
