# OpenAgentOctagon

**English** | [中文](#openagentoctagon-中文)

**A same-task, multi-agent comparison harness.** Give the same batch of tasks to several
coding / model agents, and compare their execution, reasoning, and final artifacts
side by side in one UI.

> Octagon (the UFC cage) — agents compete on the same stage, differences laid bare.

<p align="center">
  <img src="docs/images/en-01-scores.png" alt="Run detail — 7 agents on the same task, scores side by side" width="100%">
  <br>
  <em>One run, seven agents on the same SWE-bench task — scores, cost, and behavior compared column by column.</em>
</p>

OpenAgentOctagon is a **comparison tool**, not a leaderboard. Its core output is
"the visualized difference between several agents doing the same thing"; scoring is only
a quantitative anchor for locating those differences. Each comparison captures three things:

1. **Execution** — tool calls, errors, retries, timing
2. **Reasoning** — task understanding, planning, decision forks, self-correction
3. **Final artifacts** — business state, code files, test results, scores

Stack: Python 3.12+ / FastAPI / SQLite / uv (`kernel/`), React + Vite + TypeScript (`kernel/web/`), Go (`octagon-go/`).

## Monorepo layout

All core services live side-by-side at the repository root — logically decoupled, co-located in one repo, and communicating strictly through the v1 contracts (`RunSpec` / `EvidenceBundle` / `Verdict`). Cross-service zero-coupling boundaries are automatically enforced via AST tests in [`kernel/tests/test_monorepo_boundaries.py`](kernel/tests/test_monorepo_boundaries.py).

| Directory | Role | Independent test command |
| :--- | :--- | :--- |
| [`kernel/`](kernel/) | **Python execution & collection kernel** (FastAPI backend `backend/` + minimal Chinese console `web/` + scenario SDK `octagon/`) | `cd kernel && uv run pytest -q` / `cd kernel/web && npx tsc -b && npm test` |
| [`octagon-go/`](octagon-go/) | **Go lightweight execution plane** (passes language-agnostic v1 HTTP contract conformance tests) | `cd octagon-go && go test ./...` |
| [`release-gate/`](release-gate/) | **CI release gate CLI** (consumes `Verdict` API; tiered exit codes, shadow ledger, audited overrides) | `cd release-gate && uv sync --extra dev && uv run pytest -q` |
| [`skill-studio/`](skill-studio/) | **Standalone Skill Studio service** (isolated SQLite, HTTP-only calls to any kernel, issues `SkillPassport`) | `cd skill-studio && uv sync --extra dev && uv run pytest -q` |
| [`evals/`](evals/) | **Standalone scoring & judge service** (formerly `open-octagon-evals`) | `cd evals && pytest` |
| [`envs/`](envs/) | Shared example scenarios (real production scenario suites stay in separate private repos) | — |
| [`docker/`](docker/) | Shared agent runtime sandbox image (`docker/agent-runtime`) | `make sandbox-image` |
| [`docs/`](docs/) | Shared architecture, v1 contract specs, and evolution reports | — |

Run all kernel + service tests from the repo root:

```bash
make test-all       # test-kernel + test-services
make test-kernel    # kernel backend pytest + kernel/web tsc & vitest
make test-services  # release-gate + skill-studio + octagon-go
```

---

## Framework vs. scenarios

This repo is the **framework**: dispatch, execution, observation, scoring, frontend, and a
stable scenario interface (`octagon.env_api`). It ships **no real evaluation scenarios** —
only two minimal examples (`envs/example-tool-use`, `envs/example-coding`) for quickstart
and contract reference.

Real evaluation **scenarios** (envs) are separate assets, kept in their own repo and mounted
via the `envs_path` config. The framework has zero hard dependency on any scenario: at runtime
it scans the `envs_path` directory and dynamically loads each scenario's
`meta.yaml` / `core.py` / `scorer.py` / `tasks/`.

```
┌──────────────┐   envs_path points to   ┌────────────────────┐
│ OpenAgent    │ ──────────────────────► │ your scenario repo  │
│ Octagon      │                         │ envs/<name>/...     │
│ (framework)  │                         │                     │
└──────────────┘                         └────────────────────┘
```

The full contract for writing scenarios is in [docs/environments.md](docs/environments.md).

---

## Screenshots

Every screenshot below is **one run** — the same SWE-bench task (`sphinx-class-property`) handed to
seven agents (`blade-agent`, `claude-code`, `codex`, `kimi-code`, `opencode`, `mimo-code`, `dsh`) —
read column by column.

| | |
|---|---|
| **Tokens & cost + behavior diff** — per-agent token breakdown, cost, and a side-by-side read of proactive parameters, error recovery, and execution efficiency.<br><img src="docs/images/en-02-tokens-cost.png" alt="Tokens, cost and behavioral difference analysis"> | **Final artifacts** — the full output file tree per agent, aligned so you can spot which files each one touched.<br><img src="docs/images/en-03-artifacts.png" alt="Final artifacts file tree per agent"> |
| **Step-by-step calls** — each agent's full tool-call sequence, business steps vs. helper commands marked.<br><img src="docs/images/en-05-steps.png" alt="Step-by-step tool calls"> | **Conversation flow** — planning, decision forks, and self-correction, laid out per agent.<br><img src="docs/images/en-06-conversation.png" alt="Conversation and reasoning flow"> |
| **Wire timeline** — raw LLM-call timeline captured at the wire level (calls, spans, tokens per call).<br><img src="docs/images/en-07-wire.png" alt="Wire-level call timeline"> | |

---

## Supported agents

| agent | integration | required besides an API key |
|---|---|---|
| `claude-code` | CLI subprocess | `claude` on PATH |
| `codex` | CLI subprocess | `codex` on PATH |
| `kimi-code` | CLI subprocess | `kimi` on PATH |
| `opencode` / `mimo-code` | CLI subprocess | the corresponding CLI on PATH |
| `blade-agent` | REST + Socket.IO | a running blade-agent server (`pip install open-agent-octagon[blade]`) |
| `dsh` | Python SDK | `pip install open-agent-octagon[dsh]` |
| `fake` | in-process | none — a deterministic example agent for credential-free smoke/CI |

Each agent competes with its **full native capabilities**: the framework does not trim an
agent's tools, skills, or task-decomposition to "level the field". Faced with the same task,
different agents pick different paths — and those differences are themselves the result.

---

## Quickstart

```bash
# 1. Clone
git clone https://github.com/catwithAI/open-agent-octagon
cd open-agent-octagon/kernel

# 2. Configure
cp octagon.yaml.example octagon.yaml
# Edit octagon.yaml: at minimum set envs_path (pointing at your scenario checkout);
# to use the bundled examples, point it at ../envs.

# 3. Start (backend 8100, minimal console 5172; first run auto-installs npm deps)
./start.sh
```

After startup:

```bash
curl -s localhost:8100/api/healthz          # health check
curl -s localhost:8100/api/envs | jq        # loaded scenarios
curl -s localhost:8100/api/v1/runs | jq     # recent runs (v1 contract API)
```

`kernel/start.sh` launches both the backend (`uvicorn`) and the minimal Chinese console
(`kernel/web`, `npm run dev`, with light/dark theme toggle, searchable model selector,
readable execution timeline, and one-click jump to Blade Agent sessions). To run the API only:

```bash
cd kernel
uv run uvicorn backend.main:create_app --factory --host 0.0.0.0 --port 8100
```

> **Kernel API boundary:** By default only the execution & collection kernel routes
> (`/api/v1/*`, `/api/runs/*`, `/api/envs*`, `/api/agents`, Wire proxy, Env Attempt Server)
> are mounted. Legacy non-kernel routes (`skill_eval`, `research_api`, `decision_fork`, etc.)
> are disabled by default and can be re-enabled with `OCTAGON_LEGACY_API=1`.

### Credential-free smoke test & contract conformance

Without installing any agent CLI or configuring any key, the built-in `fake` agent runs the
whole pipeline (dispatch → execute → scorer → `EvidenceBundle` / `Verdict` API query). The
example scenarios `envs/example-tool-use` and `envs/example-coding` ship their own
deterministic fake-agent artifacts.

```bash
# Language-agnostic v1 HTTP contract conformance suite (local Python kernel)
cd kernel && uv run pytest tests/contract/test_v1_conformance.py -v
```

---

## Docker

```bash
cd kernel
docker compose up -d --build
```

The image provides the kernel backend API only (no frontend, no agent CLI, no scenarios).
Agent CLIs are bind-mounted from the host, scenarios are mounted via a volume +
`OCTAGON_ENVS_PATH`, and the frontend is started separately from source or deployed elsewhere.
See the top of [`kernel/Dockerfile`](kernel/Dockerfile) and
[`kernel/docker-compose.yaml`](kernel/docker-compose.yaml) for details.

---

## Data governance (attempt_provenance)

From new runs, each attempt gets a `attempt_provenance` row pinning the four version anchors
needed to trust later statistics (registry / portfolio decisions):

- **env** — content hash of the env's scoring contract (`meta.yaml`/`core.py`/`scorer.py`/
  `tasks/`/`private/`/judge assets)
- **task** — canonical task JSON hash
- **agent** — agent name + host CLI version (`claude --version` / `codex --version`,
  best-effort) + canonicalized model id
- **judge** — judge model + prompt version (read back from `scoring-work/<job>/judge_result.json`)
  + rubric hash/version

Written in two idempotent stages: attempt creation (`runner._create_attempt_sync`) writes
env/task/agent/input anchors (`provenance_complete=0`); scoring commit (`scoring_queue`)
adds judge/manifest/cli anchors and sets `provenance_complete=1`. Both are best-effort and
never block execution.

**Existing attempts have no provenance rows** — they are treated as "pre-governance" data and
must be excluded from anchored statistics (filter `provenance_complete=1`), or used with the
caveat that version anchors were not frozen. The schema change is purely additive; no existing
table or column is altered.

Known limitations: 5 scenarios import framework `backend.*`, so `env_dir_hash` does not capture
framework changes for those envs; judge anchors depend on `judge_result.json` surviving in
`scoring-work`.

## Docs

- [docs/architecture.md](docs/architecture.md) — architecture & data flow
- [docs/frontend-and-api.md](docs/frontend-and-api.md) — kernel API boundary & minimal console
- [docs/specs/261218-kernel-api-and-console/design.md](docs/specs/261218-kernel-api-and-console/design.md) — execution kernel API convergence & minimal console design
- [docs/specs/261218-platform-split-and-contracts/design.md](docs/specs/261218-platform-split-and-contracts/design.md) — platform split & v1 contracts (`RunSpec` / `EvidenceBundle` / `Verdict`)
- [docs/reports/261218-octagon-strategic-evolution.md](docs/reports/261218-octagon-strategic-evolution.md) — strategic evolution report
- [kernel/tests/contract/README.md](kernel/tests/contract/README.md) — language-agnostic v1 HTTP contract conformance suite
- [docs/environments.md](docs/environments.md) — scenario & task spec (read before writing scenarios)
- [docs/env-prerequisites.md](docs/env-prerequisites.md) — scenario prerequisite tiers
- [docs/scoring-principles.md](docs/scoring-principles.md) — scoring principles
- [docs/wire-observability.md](docs/wire-observability.md) — Wire observability (capture tiers, redaction boundary, threat model)
- [docs/wire-observability-demo.md](docs/wire-observability-demo.md) — Wire end-to-end demo
- [docs/comparison.md](docs/comparison.md) — multi-agent comparison design

---

## License

MIT — see [LICENSE](LICENSE).

<br>

---
---

<br>

# OpenAgentOctagon (中文)

[English](#openagentoctagon) | **中文**

**同任务、多 agent 的对比评测框架。** 把同一批任务分别交给多个 coding / model agent 去做，
在同一套前端里逐列对比它们的执行过程、思考差异和最终产物。

> Octagon（八角笼，UFC 场地）—— 让 agent 同台较量，差异一目了然。

<p align="center">
  <img src="docs/images/01-scores.png" alt="运行详情 —— 7 个 agent 做同一任务，评分逐列对比" width="100%">
  <br>
  <em>一次运行、七个 agent 做同一个 SWE-bench 任务 —— 评分、成本、行为逐列对比。</em>
</p>

OpenAgentOctagon 是**对比分析工具**，不是打分排行榜。核心输出是「多个 agent 做同一件事的差异
可视化」，评分只是帮助定位差异的量化锚点。每次对比采集三件事：

1. **执行过程** —— 工具调用、错误、重试、耗时
2. **思考差异** —— 任务理解、计划、决策分叉、修正方式
3. **最终产物** —— 业务状态、代码文件、测试结果、评分

技术栈：Python 3.12+ / FastAPI / SQLite / uv（`kernel/`）、React + Vite + TypeScript（`kernel/web/`）、Go（`octagon-go/`）。

## Monorepo 目录结构

各核心服务在仓库根目录**平级并列**，逻辑严格解耦、物理同仓演进，统一经由 `RunSpec / EvidenceBundle / Verdict` v1 契约通信（跨服务零耦合边界由 [`kernel/tests/test_monorepo_boundaries.py`](kernel/tests/test_monorepo_boundaries.py) 通过 AST 自动守护）：

| 目录 | 定位 | 独立测试命令 |
| :--- | :--- | :--- |
| [`kernel/`](kernel/) | **Python 执行与采集内核**（FastAPI 后端 `backend/` + 极简中文控制台 `web/` + 场景运行时 `octagon/`） | `cd kernel && uv run pytest -q` / `cd kernel/web && npx tsc -b && npm test` |
| [`octagon-go/`](octagon-go/) | **Go 轻量执行面参考实现**（已通过跨语言 v1 契约一致性测试） | `cd octagon-go && go test ./...` |
| [`release-gate/`](release-gate/) | **CI 发版门禁 CLI**（消费 `Verdict` API，支持红黄灯退出码、影子模式账本、带审计例外放行） | `cd release-gate && uv sync --extra dev && uv run pytest -q` |
| [`skill-studio/`](skill-studio/) | **独立 Skill Studio 服务**（独立 SQLite、HTTP 调任意内核、生成含对照组净增益的 `SkillPassport`） | `cd skill-studio && uv sync --extra dev && uv run pytest -q` |
| [`evals/`](evals/) | **独立裁决与评分服务**（原 `open-octagon-evals`） | `cd evals && pytest` |
| [`envs/`](envs/) | 共享示例评测场景（真实业务场景库保持独立私仓挂载） | — |
| [`docker/`](docker/) | 共享 Agent 运行时沙盒镜像（`docker/agent-runtime`） | `make sandbox-image` |
| [`docs/`](docs/) | 共享架构、契约规格与调研报告 | — |

在仓库根目录一键跑全部服务测试：

```bash
make test-all       # test-kernel + test-services
make test-kernel    # kernel 后端 pytest + kernel/web 类型检查与单测
make test-services  # release-gate + skill-studio + octagon-go
```

---

## 框架 vs 场景

本仓库是**框架**：调度、执行、观测、评分、前端，以及一个稳定的场景接口
（`octagon.env_api`）。它**不含任何正式评测场景**——只自带两个极简示例
（`envs/example-tool-use`、`envs/example-coding`）用于快速上手和契约参考。

真正的评测**场景**（env）是独立资产，放在单独的场景仓库里，通过配置项 `envs_path`
挂载进来。框架对场景零硬依赖：它只在运行时扫描 `envs_path` 目录，动态加载每个场景的
`meta.yaml` / `core.py` / `scorer.py` / `tasks/`。

```
┌──────────────┐   envs_path 指向    ┌────────────────────┐
│ OpenAgent    │ ──────────────────► │ 你的场景仓库        │
│ Octagon(框架)│                     │ envs/<name>/...     │
└──────────────┘                     └────────────────────┘
```

写场景的完整契约见 [docs/environments.md](docs/environments.md)。

---

## 产品截图

下面每张图都是**同一次运行** —— 同一个 SWE-bench 任务（`sphinx-class-property`）分别交给七个
agent（`blade-agent`、`claude-code`、`codex`、`kimi-code`、`opencode`、`mimo-code`、`dsh`）——
逐列对比着看。

| | |
|---|---|
| **令牌与成本 + 行为差异** —— 每个 agent 的令牌拆解、成本，以及主动参数决策、错误恢复、执行效率的并排解读。<br><img src="docs/images/02-tokens-cost.png" alt="令牌、成本与行为差异分析"> | **最终产物** —— 每个 agent 的完整产物文件树，对齐排列，一眼看出各自动过哪些文件。<br><img src="docs/images/03-artifacts.png" alt="每个 agent 的产物文件树"> |
| **逐步调用** —— 每个 agent 的完整工具调用序列，区分「业务步骤」与「辅助命令」。<br><img src="docs/images/05-steps.png" alt="逐步工具调用"> | **对话流** —— 计划、决策分叉、自我修正，逐个 agent 铺开。<br><img src="docs/images/06-conversation.png" alt="对话与思考流"> |
| **通信时序** —— 在通信层捕获的原始 LLM 调用时间轴（每次调用的次数、跨度、令牌）。<br><img src="docs/images/07-wire.png" alt="通信层调用时间轴"> | |

---

## 支持的 agent

| agent | 接入方式 | 除 API key 外的前置 |
|---|---|---|
| `claude-code` | CLI 子进程 | 本机 PATH 有 `claude` |
| `codex` | CLI 子进程 | 本机 PATH 有 `codex` |
| `kimi-code` | CLI 子进程 | 本机 PATH 有 `kimi` |
| `opencode` / `mimo-code` | CLI 子进程 | 本机 PATH 有对应 CLI |
| `blade-agent` | REST + Socket.IO | 一个运行中的 blade-agent server（装 `open-agent-octagon[blade]`） |
| `dsh` | Python SDK | 装 `open-agent-octagon[dsh]` |
| `fake` | 进程内 | 无——确定性示例 agent，供无凭据的冒烟/CI |

各 agent 使用其**完整原生能力**参与对比：框架不为「拉平能力」而裁剪 agent 的工具、
skills 或任务分解方式。面对同一个任务，不同 agent 选择不同的求解路径，这些差异本身
就是评测结果。

---

## 快速开始

```bash
# 1. 克隆
git clone https://github.com/catwithAI/open-agent-octagon
cd open-agent-octagon/kernel

# 2. 配置
cp octagon.yaml.example octagon.yaml
# 编辑 octagon.yaml：至少设 envs_path（指向你的场景仓 checkout），
# 想用示例场景的话指向 ../envs 即可。

# 3. 启动（后端 8100，极简中文控制台 5172；首次会自动跑 npm install）
./start.sh
```

启动后：

```bash
curl -s localhost:8100/api/healthz          # 健康检查
curl -s localhost:8100/api/envs | jq        # 已加载的场景
curl -s localhost:8100/api/v1/runs | jq     # 最近执行记录（v1 契约接口）
```

`kernel/start.sh` 同时拉起后端（`uvicorn`）与极简中文控制台（`kernel/web`，`npm run dev`，
支持明暗主题切换、可搜索模型下拉框、可读执行时间线、一键跳转 Blade Agent 会话等）。
只想跑 API 的话可以直接起后端：

```bash
cd kernel
uv run uvicorn backend.main:create_app --factory --host 0.0.0.0 --port 8100
```

> **内核接口边界**：默认仅挂载执行与采集内核面（`/api/v1/*`、`/api/runs/*`、`/api/envs*`、
> `/api/agents`、Wire 反代与 Env Attempt Server）。非内核历史路由（`skill_eval`、
> `research_api`、`decision_fork` 等）默认关闭，如需兼容可设置环境变量 `OCTAGON_LEGACY_API=1`。

### 无凭据冒烟与契约一致性测试

不装任何 agent CLI、不配任何 key，也能用内置的 `fake` agent 把整条链路跑通
（dispatch → 执行 → scorer → `EvidenceBundle` / `Verdict` API 查询），示例场景
`envs/example-tool-use` / `envs/example-coding` 都自带 fake agent 的确定性产物。

```bash
# 语言无关 v1 HTTP 契约一致性测试（默认本地 Python 内核）
cd kernel && uv run pytest tests/contract/test_v1_conformance.py -v
```

---

## 容器化

```bash
cd kernel
docker compose up -d --build
```

镜像只提供内核后端 API（不含前端、不含 agent CLI、不含场景）。agent CLI 从宿主机 bind mount
注入，场景通过 volume 挂载 + `OCTAGON_ENVS_PATH` 指定，前端在源码侧单独启动或另行部署。
详见 [`kernel/Dockerfile`](kernel/Dockerfile) 与 [`kernel/docker-compose.yaml`](kernel/docker-compose.yaml) 顶部说明。

---

## 文档

- [docs/architecture.md](docs/architecture.md) — 架构与数据流
- [docs/frontend-and-api.md](docs/frontend-and-api.md) — 内核接口与极简控制台说明
- [docs/specs/261218-kernel-api-and-console/design.md](docs/specs/261218-kernel-api-and-console/design.md) — 执行内核接口收敛与极简控制台设计
- [docs/specs/261218-platform-split-and-contracts/design.md](docs/specs/261218-platform-split-and-contracts/design.md) — 平台拆分与 v1 三契约（`RunSpec` / `EvidenceBundle` / `Verdict`）
- [docs/reports/261218-octagon-strategic-evolution.md](docs/reports/261218-octagon-strategic-evolution.md) — 战略演进报告
- [kernel/tests/contract/README.md](kernel/tests/contract/README.md) — 语言无关 v1 HTTP 契约一致性测试套件
- [docs/environments.md](docs/environments.md) — 场景与任务规范（写场景必读）
- [docs/env-prerequisites.md](docs/env-prerequisites.md) — 场景前置依赖分级
- [docs/scoring-principles.md](docs/scoring-principles.md) — 评分原则
- [docs/wire-observability.md](docs/wire-observability.md) — Wire 通信观测（采集档位、脱敏边界、威胁模型）
- [docs/wire-observability-demo.md](docs/wire-observability-demo.md) — Wire 观测端到端演示
- [docs/comparison.md](docs/comparison.md) — 多 agent 对比方案设计

---

## License

MIT，见 [LICENSE](LICENSE)。
