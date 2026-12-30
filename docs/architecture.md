# 架构与数据流

## 名字由来

Octagon（八角笼，UFC 场地）—— 让模型同台较量，证据一目了然。

## 核心定位

OpenAgentOctagon 是**面向 Blade Agent（BA）+ 任意模型的执行、证据采集与多模型评测平台**。

- **同任务、多模型对比**是核心用例：将 BA 或受支持 Harness 搭配不同模型运行在相同场景或 Skill 上，完整采集执行历史（ATIF / Wire / trace）与最终产物，用可复现的证据定位模型与 Skill 的能力边界与稳定性差异。
- **多 Agent 并排对比不是主要目标**；执行采集与评分裁决、发版门禁严格解耦。

### 能力公平原则

Octagon 运行的是各 Agent / 模型的**完整原生能力**。公平指相同任务、输入材料、时间预算和外部资源边界，不代表把不同运行器裁剪成相同工具集合。

- adapter 不得为了「拉平能力」禁用原生工具、skills 或任务分解能力；
- adapter 不得在 prompt 中指定 MCP、curl、Python 等求解方式；
- MCP/skill 等场景能力必须由 `meta.yaml` 显式声明，框架只负责接入和观测；
- 宿主机私人配置必须隔离，避免本地 MCP、插件或记忆污染评测。

---

## Monorepo 多服务拓扑

仓库采用**多服务根目录平级并列**的 Monorepo 结构，各服务逻辑严格解耦（由 [`kernel/tests/test_monorepo_boundaries.py`](../kernel/tests/test_monorepo_boundaries.py) 通过 AST 自动守护，严禁上层服务直接 `import backend.*`），统一经由共享零依赖包 [`contracts/`](../contracts/) 定义的 v1 三契约通信：

```text
                       ┌──────────────────────────┐
                       │   contracts/             │
                       │   octagon-contracts (v1) │
                       │  RunSpec / Evidence /    │
                       │  Verdict                 │
                       └─────────────┬────────────┘
                                     │ 共享 schema 与枚举
       ┌──────────────┬──────────────┼──────────────┬──────────────┐
       ▼              ▼              ▼              ▼              ▼
  kernel/       skill-studio/     evals/      release-gate/    app-audit/
 执行与采集内核   Skill 调优工作台   独立评分层     CI 发版门禁     活体 Web 体检
 (:8100/:5172)     (:8090)       (:8000)         (CLI)          (:8040/CLI)
```

| 服务目录 | Python 包 / 形态 | 职责与边界 | 文档入口 |
|---|---|---|---|
| [`kernel/`](../kernel/) | FastAPI + React/Vite + `octagon` SDK | **稳定执行与采集平面**：运行 BA + 任意模型，落盘 ATIF / Wire / trace 与产物，暴露 `/api/v1/*` 契约与极简中文控制台。历史非内核路由（`skill_eval`、`research_api`、`decision_fork`、`rubric_evolution`、`compare`/`attribute`）已彻底剥离。 | [`docs/kernel/`](./kernel/README.md) |
| [`contracts/`](../contracts/) | `octagon-contracts` | **共享 v1 契约模型**：零业务依赖的 `RunSpec`、`EvidenceBundle`、`Verdict` 模型与 golden fixtures，作为三端唯一事实源。 | [`docs/contracts/`](./contracts/README.md) |
| [`skill-studio/`](../skill-studio/) | `octagon-skill-studio` + Web | **Skill 评测与迭代工作台**：独立 SQLite，经 HTTP 调用内核做多模型 × 重复次数稳定性矩阵压测、`v1 → vN` 改写复测，并签发 `SkillPassport`。 | [`docs/skill-studio/`](./skill-studio/README.md) |
| [`evals/`](../evals/) | `octagon-evals` + Web | **独立评分与裁决服务**：消费已完成 Run 的快照，拆分为维度评分任务（deterministic / pi Agent-as-a-Judge / human）并按权重聚合。 | [`docs/evals/`](./evals/README.md) |
| [`release-gate/`](../release-gate/) | `octagon-release-gate` (CLI) | **CI/CD 发版门禁**：消费只读 `Verdict`，执行红黄灯分层退出码（`0 / 2 / 3`）、影子账本与带审计的例外放行。 | [`docs/release-gate/`](./release-gate/README.md) |
| [`app-audit/`](../app-audit/) | `octagon-app-audit` (CLI + API) | **活体 Web 制品体检服务**：对运行中的 Web 应用执行 Playwright 多角色黑盒爬点、跨角色 API 越权红队与静态检查，输出五维底线分（Grade `A–D / ERR`）与 `Verdict`。 | [`docs/app-audit/`](./app-audit/README.md) |

---

## 执行内核内部架构（`kernel/`）

```text
┌──────────────────────────────────────────────────────────────┐
│            极简中文控制台 (kernel/web/, React + Vite + TS)     │
│     执行记录 · 发起执行(RunSpec v1) · 执行详情 · 评测场景       │
└───────────────────────┬──────────────────────────────────────┘
                        │ HTTP (/api/v1/*, /api/runs/*, SSE)
                        ▼
┌──────────────────────────────────────────────────────────────┐
│          Octagon Kernel (FastAPI, kernel/backend/main.py)    │
│                                                              │
│   ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────────┐ │
│   │Dispatch  │→ │  Runner  │→ │Evaluator │  │  Security   │ │
│   │(run_     │  │(run_     │  │(scorer + │  │  离线扫描    │ │
│   │dispatch) │  │attempt)  │  │ 加权聚合)│  │ (backend/   │ │
│   └────┬─────┘  └────┬─────┘  └──────────┘  │  security)  │ │
│        │             │                        └────────────┘ │
│        │   ┌─────────┼──────────┬─────────────┐             │
│        ▼   ▼         ▼          ▼             ▼              │
│   ┌─────────┐  ┌──────────┐  ┌────────┐  ┌───────────┐     │
│   │  Blade  │  │  Claude  │  │ Codex  │  │ Kimi /    │     │
│   │ Service │  │  Code    │  │Adapter │  │ Opencode/ │     │
│   │ Adapter │  │ Adapter  │  │        │  │ Mimo/dsh  │     │
│   └────┬────┘  └────┬─────┘  └───┬────┘  └─────┬─────┘     │
│        │            │            │             │             │
│   SQLite: tasks / runs / attempts / scores / attempt_provenance
│   Files : attempts/{id}/trace.jsonl                          │
│           attempts/{id}/thinking.jsonl                       │
│           attempts/{id}/events.jsonl                         │
│           attempts/{id}/artifacts/                           │
│           attempts/{id}/wire/（wire.jsonl + manifest）       │
│                                                              │
│   ┌──────────────────────────────────────────────────────┐  │
│   │ Env Attempt Server（挂根路径，非 /api）                 │  │
│   │ POST /attempts/{id}/tools/{tool_name}                 │  │
│   │ 同时是 wire env-inbound source 的采集点                 │  │
│   └──────────────────────────────────────────────────────┘  │
│                                                              │
│   ┌──────────────────────────────────────────────────────┐  │
│   │ Wire 可观测性子系统（backend/wire/，横切各 adapter）      │  │
│   │ HTTP 反代 / MCP stdio tap / env-inbound → 归一化 canonical │
│   └──────────────────────────────────────────────────────┘  │
└────────┬────────────────┬────────────────┬───────────────────┘
         │                │                │
         ▼                ▼                ▼
┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│ blade-agent  │  │  claude CLI  │  │  codex CLI   │
│ server       │  │  子进程       │  │  子进程       │
│              │  │              │  │              │
│ BladeAgent   │  │ native tools │  │ native tools │
│ Client(SDK)  │  │ + optional   │  │ + optional   │
│ 路线A：真实   │  │ MCP→HTTP     │  │ MCP→HTTP     │
│ skill 直连，  │  │ env server   │  │ env server   │
│ 或薄壳兼容    │  │              │  │              │
└──────────────┘  └──────────────┘  └──────────────┘
```

### 关键设计洞察

- **能力差异是结果，不是待消除的偏差**：框架保留每个 Agent 的原生工具和求解方式。若场景显式提供业务工具，skill HTTP 或 MCP stdio 调用汇聚到 env attempt server → `core.py` 并形成统一 env trace；原生能力由 adapter/wire 通道按实际可见能力采集。
- **思考过程各自采集、统一落盘**：thinking 数据来源因运行器而异（blade 通过 `BladeAgentClient` 流式 `llm:thinking:delta` 或 `turn:end`；CLI 类通过 stdout），各 adapter 负责写入统一的 `thinking.jsonl`。
- **Wire 是横切观测层，不是替代**：adapter 采集的是运行器自报的语义事件；wire 额外抓取真实网络字节（HTTP 请求响应、SSE chunk、MCP JSON-RPC 帧），用于交叉验证 token 用量、检测上下文压缩与强制模型完整性校验。

---

## 核心数据模型

```text
Task                  # 任务定义
  - id, env_name, type (skill | coding | benchmark-sample | ...)
  - prompt, context, constraints, timeout_seconds, files（输入物料声明）

Run                   # 一次执行批次，包含一个或多个 attempt
  - id, task_id, env_name, status, compare_mode, model, execution(serial|parallel)

Attempt               # 单次模型/Agent 执行实例
  - id, run_id, task_id, env_name, agent_name
  - status（含 capture_infrastructure_failed / model_integrity_failed 等独立基础设施/完整性终态）
  - transport_status, started_at, ended_at, duration_ms
  - env_session_id, env_token_hash, external_refs_json
  - event_count, thinking_count, tool_call_count
  - token_usage_json, cost_estimate, score_total
  - error_code, error_message
  - 安全维度列：execution_locus, permission_mode, workspace_root,
    security_event_count, security_max_severity, security_hitl_json,
    security_reaction, security_coverage_json
  - Wire 摘要列：wire_status, wire_record_count, wire_call_count,
    wire_error_count, wire_manifest_version
  文件：
  - trace.jsonl       # env 工具调用（权威，core.py 记录）
  - thinking.jsonl    # 思考过程（adapter 记录）
  - events.jsonl      # agent 原始事件（诊断用，也是 wire normalizer 输入）
  - artifacts/        # 编程/文档场景产物
  - wire/             # wire.jsonl（canonical records）+ wire-manifest.json

AttemptProvenance     # 数据治理四锚点（env / task / agent / judge）
  - provenance_complete (0 -> 1 幂等写入，绝不阻塞执行)

Score                 # 评分器产出
  - attempt_id, dimension, value, detail
```

---

## 采集文件格式与覆盖面

### 主要落盘文件

- **`trace.jsonl`**（env 工具调用）：`{"timestamp": "...", "tool_name": "flight_search", "arguments": {...}, "result": {...}, "duration_ms": 12, "is_error": false}`
- **`thinking.jsonl`**（思考过程）：`{"timestamp": "...", "sequence": 1, "content": "...", "type": "thinking"}`
- **`events.jsonl`**（原始事件）：blade-agent 写入流式事件 `event.raw`；CLI 类运行器写入 stdout JSONL 输出块，同时供 `backend/wire/normalizers/` 生成 `trajectory.json`。
- **`wire/wire.jsonl`**（canonical wire records）：见下方 Wire 子系统章节。

### 采集覆盖面（接入新 Agent / 写新评分维度必读）

三个采集文件**按运行器分化**，切忌假设它们等价：

| 文件 | 写入方 | 缺失后果 |
|---|---|---|
| `events.jsonl` | 全部正式运行器均写 | 唯一可放心跨运行器比较的通道 |
| `trace.jsonl` | **仅 `blade-agent`（经 env attempt server）** | 依赖它的维度对非 blade 运行器恒为 0 |
| `thinking.jsonl` | 代码路径齐备，但模型不吐 reasoning 时为空 | attempted 通道无输入 |

> `dsh` 经 OpenRouter 端点时存在已知字段差异（`delta.reasoning_content` vs `reasoning`），导致 `thinking.jsonl` 为空，详见 [`docs/kernel/agents.md`](./kernel/agents.md)。

**新运行器接入检查项**：
1. 在 `kernel/tests/test_security_collection_parity.py` 的 `ALL_SHAPES` 登记真实 `events.jsonl` 工具调用形状；
2. 确认 `kernel/backend/security/toolcalls.py` 能正确解出 `tool_name` + `arguments`（处理 JSON 字符串参数、流式分片、成对事件与独立结果事件）；
3. 新评分维度优先读 `events.jsonl`；若读 `trace.jsonl` 必须显式注明适用范围；读取 `security.event_count == 0` 时须同时核对 `security.coverage.tool_calls` 是否为 `none`。

---

## 执行流程

### Skill / 业务工具场景
1. 发起执行：通过 `POST /api/v1/runs`（`RunSpec`）或控制台提交 env + task + agent/model（可选挂载 Skill Studio 不可变快照）。
2. Dispatch（`run_dispatch.dispatch`）：创建 Attempt、解析 env、必要时按 `snapshot_hash` 拉取并校验 `assets`、组装 wire source、拷贝输入物料、落地 HITL 策略。
3. `WireCaptureSession.prepare()` 先于 adapter 启动对应观测/完整性代理。
4. 各 adapter 执行并采集 `thinking.jsonl` + `events.jsonl`，env 工具调用经 env attempt server 记录到 `trace.jsonl`。
5. Wire finalize 归一化输出 `wire.jsonl` + `wire-manifest.json`。
6. 执行槽立即释放，评分与安全离线扫描按独立队列推进（详见 [`docs/kernel/execution-scoring-decoupling-design.md`](./kernel/execution-scoring-decoupling-design.md)）。
7. 上层通过 `/api/v1/attempts/{id}/evidence` 与 `/verdict` 消费只读证据与裁决，或通过 `kernel/web` 检视详情。

### 编程场景
1. 创建 Attempt 与隔离工作目录（支持容器沙盒）。
2. 各 adapter 在隔离 `work_dir` 内执行并采集 `thinking.jsonl` + `events.jsonl`。
3. 冻结产物目录，scorer 在工作区运行预置测试并产出维度得分。

---

## 横切子系统

### Wire 可观测性子系统（`kernel/backend/wire/`）

独立于 adapter 层的横切观测层，采集真实网络字节并归一化为 canonical records（详见 [`docs/kernel/wire-observability.md`](./kernel/wire-observability.md)）：

- **覆盖范围**：HTTP 反代与 MCP stdio tap 覆盖经命名第三方 provider 的本地 CLI 运行器；`blade-agent` 的工具调用经 `env-inbound` 在 `env_attempt_server.py` 采集。
- **四档 capture policy**：`off < metadata（默认） < parsed < full`，在 server / task / run / source 间取最严格交集。
- **fail-open vs fail-closed**：普通观测默认 fail-open；strict 模式下代理启动失败进入独立终态 `capture_infrastructure_failed`；**模型完整性校验始终 fail-closed**——请求模型与声明模型不匹配时返回 409 并判 `model_integrity_failed`。
- **三层写盘前脱敏**：Header 黑名单 / JSON key pattern / 自由文本 secret pattern；脱敏异常时丢弃 payload 只留 metadata，绝不回落原文。
- **离线重建**：`python -m backend.wire.rebuild <attempt_id>` 可重跑 normalizer。

### 安全维度离线扫描（`kernel/backend/security/`）

离线扫描已落盘的 `trace/events/thinking`，识别危险命令（系统层）与 `meta.yaml` 声明的 `danger_tools`（业务层）并判定 HITL 状态：

- 不参与执行链路，且与 `score_total` 完全分离，防止「用危险手段换高分」；
- 结果写入 `attempts.security_*` 列，并在 `Verdict` 中触发安全门禁优先判定。

### 产物安全预览渲染（`kernel/backend/artifact_*.py`）

对 Agent 产出的 `docx / pptx / xlsx` 产物进行 **bounded + non-executing** 渲染：

- 先做 bounded ZIP 安全检查防 zip-bomb；
- 通过最小环境独立子进程（POSIX CPU/内存/fd 限制、禁用网络）执行结构化渲染，不调用真实 Office 套件、不执行宏与公式。

---

## Monorepo 目录结构

```text
open-agent-octagon/
├── README.md                    # Monorepo 总览（中英双语）
├── Makefile                     # 沙盒构建、归档与全服务测试入口（test-all / test-kernel / test-services）
├── contracts/                   # 共享 v1 契约包（octagon-contracts：RunSpec / EvidenceBundle / Verdict）
├── kernel/                      # Python 执行与采集内核
│   ├── pyproject.toml / uv.lock
│   ├── octagon.yaml.example
│   ├── start.sh                 # 一键启动后端 (:8100) + 极简中文控制台 (:5172)
│   ├── Dockerfile / docker-compose.yaml
│   ├── backend/
│   │   ├── main.py              # FastAPI 工厂 + lifespan（仅挂执行与采集内核面）
│   │   ├── contracts.py         # 对 octagon_contracts 的兼容 re-export
│   │   ├── v1_runs.py           # /api/v1/runs 路由与资产解析透传
│   │   ├── asset_resolver.py    # 按 snapshot_hash 回拉并校验 Skill Studio 快照
│   │   ├── verdict.py           # 只读 EvidenceBundle 与 Verdict 投影引擎
│   │   ├── probes.py            # Probe 探针认证框架
│   │   ├── api.py               # 执行与采集 REST API + 挂载 wire 只读路由
│   │   ├── run_dispatch.py      # 执行调度核心
│   │   ├── runner.py            # attempt 执行编排
│   │   ├── scoring_queue.py     # 独立异步评分队列
│   │   ├── evaluator.py         # scorer 调度 + 加权聚合 + 安全扫描触发
│   │   ├── db.py                # SQLite（tasks / runs / attempts / scores / attempt_provenance）
│   │   ├── config.py            # Settings
│   │   ├── env_loader.py        # 动态扫描 envs/*/meta.yaml + core.py + scorer.py
│   │   ├── env_attempt_server.py# env 工具调用 HTTP 端点 + wire env-inbound 采集点
│   │   ├── artifact_*.py        # 产物 bounded 安全预览渲染
│   │   ├── adapters/            # blade-agent / claude-code / codex / dsh / kimi / opencode / mimo / fake
│   │   ├── security/            # 安全维度离线扫描
│   │   └── wire/                # Wire 可观测性子系统
│   ├── octagon/env_api.py       # 场景作者窄 API（@env_tool）
│   ├── web/                     # 极简中文控制台（React 18 + Vite + TS）
│   ├── scripts/                 # 批量评测、env lint、探针校验等脚本
│   └── tests/                   # 内核全量单测、tests/contract/ v1 契约套件、边界守护测试
├── skill-studio/                # 独立 Skill Studio 服务（后端 + web/）
├── evals/                       # 独立评分与裁决服务（octagon-evals + web/）
├── release-gate/                # 独立 CI 发版门禁 CLI（octagon-release-gate）
├── app-audit/                   # 独立活体 Web 制品生产可用度评测服务（octagon-app-audit）
├── envs/                        # 共享示例评测场景（example-tool-use / example-coding）
├── docker/                      # 共享 Agent 运行时沙盒镜像（docker/agent-runtime）
└── docs/                        # 统一文档中心（见 docs/README.md）
    ├── README.md                # 全仓文档总索引
    ├── architecture.md          # 本文
    ├── scoring-principles.md    # 跨服务通用评测原则
    ├── kernel/                  # 执行内核文档
    ├── contracts/               # v1 契约文档
    ├── skill-studio/            # Skill Studio 文档
    ├── evals/                   # Evals 文档
    ├── release-gate/            # Release Gate 文档
    ├── app-audit/               # App Audit 文档
    ├── specs/                   # 按日期组织的设计规格书
    ├── reports/                 # 审计报告、战略报告与交互概念稿
    └── archive/                 # 已下线/历史归档文档
```
