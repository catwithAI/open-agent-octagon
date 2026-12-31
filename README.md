# OpenAgentOctagon

**English** | [中文](#openagentoctagon-中文)

**An execution, evidence-collection, and multi-model evaluation platform for Blade Agent (BA) + arbitrary models.**

Octagon runs Blade Agent or any supported model against your built-in scenarios or Skills,
faithfully captures the full execution history (ATIF / Wire / trace) and final artifacts, and
keeps scoring and release gating decoupled from the execution path. **Same-task, multi-model
comparison** is the primary use case; side-by-side comparison of different agents is *not* the goal.

> Octagon (the UFC cage) — every model on the same stage, evidence laid bare.

## Product pillars

| Layer | Responsibility |
| :--- | :--- |
| **Kernel** ([`kernel/`](kernel/)) | **Stable execution & collection plane.** Runs BA + any model on scenarios or Skills, reliably captures execution history (ATIF / Wire / trace) and final artifacts, and exposes the v1 `RunSpec` / `EvidenceBundle` / `Verdict` APIs. Same-task multi-model comparison is a core use case; multi-agent side-by-side comparison is not the primary goal. |
| **Skill Studio** ([`skill-studio/`](skill-studio/)) | **Skill evaluation & iteration workbench.** Standalone Skill evaluation, multi-model matrix comparison, failure diagnosis, and `SKILL.md` iteration. |
| **Evals** ([`evals/`](evals/)) | **Decoupled scoring & judge service.** Consumes completed runs and produces dimension-level scores; scoring is decoupled from the execution kernel. |
| **Release Gate** ([`release-gate/`](release-gate/)) | **CI/CD release gate CLI.** Consumes `Verdict` and enforces tiered exit codes: `0` = pass/warn, `2` = block, `3` = infra_error. |
| **App Audit** ([`app-audit/`](app-audit/)) | **Live web artifact production-readiness audit service.** Runs black-box Playwright UI crawling, cross-role API red-team checks, and static checks against live web apps, producing a 5-dimension grade (`A–D / ERR`) and `Verdict`. |

Stack: Python 3.12+ / FastAPI / SQLite / uv (`kernel/`), React + Vite + TypeScript (`kernel/web/`).

## Monorepo layout

All core services live side-by-side at the repository root — logically decoupled, co-located in one repo, and communicating strictly through the v1 contracts (`RunSpec` / `EvidenceBundle` / `Verdict`). Cross-service zero-coupling boundaries are automatically enforced via AST tests in [`kernel/tests/test_monorepo_boundaries.py`](kernel/tests/test_monorepo_boundaries.py).

| Directory | Role | Independent test command |
| :--- | :--- | :--- |
| [`kernel/`](kernel/) | **Python execution & collection kernel** (FastAPI backend `backend/` + minimal Chinese console `web/` + scenario SDK `octagon/`) | `cd kernel && uv run pytest -q` / `cd kernel/web && npx tsc -b && npm test` |
| [`release-gate/`](release-gate/) | **CI release gate CLI** (consumes `Verdict` API; tiered exit codes, shadow ledger, audited overrides) | `cd release-gate && uv sync --extra dev && uv run pytest -q` |
| [`skill-studio/`](skill-studio/) | **Standalone Skill Studio service** (isolated SQLite, HTTP-only calls to any kernel, issues `SkillPassport`) | `cd skill-studio && uv sync --extra dev && uv run pytest -q` |
| [`evals/`](evals/) | **Standalone scoring & judge service** (`octagon-evals`) | `cd evals && uv run --extra dev pytest -q` |
| [`app-audit/`](app-audit/) | **Live web artifact production-readiness audit service** (`octagon-app-audit`: 5-dimension black-box probes + `Verdict`) | `cd app-audit && uv sync --extra dev --extra server && uv run pytest -q` |
| [`contracts/`](contracts/) | **Shared v1 contract models** (`octagon-contracts`: zero-dependency Python models for `RunSpec` / `EvidenceBundle` / `Verdict`) | `cd contracts && uv run --with pytest pytest -q` |
| [`envs/`](envs/) | Shared example scenarios (real production scenario suites stay in separate private repos) | — |
| [`docker/`](docker/) | Shared agent runtime sandbox image (`docker/agent-runtime`) | `make sandbox-image` |
| [`docs/`](docs/README.md) | Unified monorepo documentation hub (cross-service architecture, per-service guides, specs, reports & archive) | — |

Run all kernel + service tests from the repo root:

```bash
make test-all       # test-kernel + test-services
make test-kernel    # kernel backend pytest + kernel/web tsc & vitest
make test-services  # standalone service test suites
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

The full contract for writing scenarios is in [docs/kernel/environments.md](docs/kernel/environments.md).

---

## Supported agents & models

The kernel runs Blade Agent (`blade-agent`) together with arbitrary models, and also supports
these agent harnesses:

| agent | integration | required besides an API key |
|---|---|---|
| `blade-agent` | REST + Socket.IO | a running blade-agent server (`pip install open-agent-octagon[blade]`) |
| `claude-code` | CLI subprocess | `claude` on PATH |
| `codex` | CLI subprocess | `codex` on PATH |
| `kimi-code` | CLI subprocess | `kimi` on PATH |
| `opencode` / `mimo-code` | CLI subprocess | the corresponding CLI on PATH |
| `workbuddy` | CLI subprocess | `workbuddy` / `codebuddy` on PATH, `WORKBUDDY_CLI_PATH`, or macOS `WorkBuddy.app` |
| `dsh` | Python SDK | `pip install open-agent-octagon[dsh]` |
| `fake` | in-process | none — a deterministic example agent for credential-free smoke/CI |

Each agent runs with its **full native capabilities**: the framework does not trim an agent's
tools, skills, or task-decomposition to "level the field". Fairness means the same task, inputs,
time budget, and external resource boundary — not the same toolset. The observed differences
are themselves part of the evidence.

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

> **Kernel API boundary:** The kernel mounts only the core execution & collection routes
> (`/api/v1/*`, `/api/runs/*`, `/api/envs*`, `/api/agents`, Wire proxy, Env Attempt Server).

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

Start from the unified documentation hub: **[docs/README.md](docs/README.md)**.

- [docs/architecture.md](docs/architecture.md) — monorepo architecture & data flow
- [docs/scoring-principles.md](docs/scoring-principles.md) — shared evaluation principles
- [docs/kernel/README.md](docs/kernel/README.md) — Kernel guides ([frontend & API](docs/kernel/frontend-and-api.md), [agents](docs/kernel/agents.md), [scenarios](docs/kernel/environments.md), [prerequisites](docs/kernel/env-prerequisites.md), [Wire observability](docs/kernel/wire-observability.md), [comparison](docs/kernel/comparison.md))
- [docs/contracts/README.md](docs/contracts/README.md) — v1 contracts & [Verdict/EvidenceBundle HTTP consumer guide](docs/contracts/verdict-api-contract.md)
- [docs/skill-studio/README.md](docs/skill-studio/README.md) — Skill Studio design & tasks
- [docs/evals/README.md](docs/evals/README.md) — Evals scoring architecture, pi-judge & scenario spec v2
- [docs/release-gate/README.md](docs/release-gate/README.md) — Release Gate CLI & probe certification spec
- [docs/app-audit/README.md](docs/app-audit/README.md) — App Audit design & 5-dimension scoring rubric
- [docs/specs/README.md](docs/specs/README.md) & [docs/reports/README.md](docs/reports/README.md) — design specs & strategic reports
- [kernel/tests/contract/README.md](kernel/tests/contract/README.md) — language-agnostic v1 HTTP contract conformance suite

---

## License

MIT — see [LICENSE](LICENSE).

<br>

---
---

<br>

# OpenAgentOctagon (中文)

[English](#openagentoctagon) | **中文**

**面向 Blade Agent（BA）+ 任意模型的执行、证据采集与多模型评测平台。**

Octagon 让 Blade Agent 或任意受支持模型运行在内置场景或 Skill 上，完整采集执行历史
（ATIF / Wire / trace）与最终产物，并把评分与发版门禁从执行链路中解耦出来。
**同一任务、多模型对比**是核心用例；多 agent 并排对比*不是*目标。

> Octagon（八角笼，UFC 场地）—— 让模型同台较量，证据一目了然。

## 产品分层

| 层 | 职责 |
| :--- | :--- |
| **执行内核**（[`kernel/`](kernel/)） | **稳定的执行与采集平面。** 运行 BA + 任意模型跑场景或 Skill，可靠采集执行历史（ATIF / Wire / trace）与最终产物，并暴露 v1 `RunSpec` / `EvidenceBundle` / `Verdict` 接口。同任务多模型对比是核心用例；多 agent 并排对比不是主要目标。 |
| **Skill Studio**（[`skill-studio/`](skill-studio/)） | **Skill 评测与迭代工作台。** 独立完成 Skill 评测、多模型矩阵对比、失败诊断与 `SKILL.md` 迭代。 |
| **Evals**（[`evals/`](evals/)） | **解耦的评分与裁决服务。** 消费已完成的 run 并产出维度级评分；评分与执行内核解耦。 |
| **Release Gate**（[`release-gate/`](release-gate/)） | **CI/CD 发版门禁 CLI。** 消费 `Verdict`，按分层退出码执行：`0` = 放行/告警，`2` = 阻断，`3` = 基础设施错误（infra_error）。 |
| **App Audit**（[`app-audit/`](app-audit/)） | **活体 Web 制品生产可用度评测服务。** 对真实运行的 Web 应用执行多角色黑盒爬点、跨角色 API 越权红队与源码静态检查，输出五维底线分（`A–D / ERR`）与 `Verdict`。 |

技术栈：Python 3.12+ / FastAPI / SQLite / uv（`kernel/`）、React + Vite + TypeScript（`kernel/web/`）。

## Monorepo 目录结构

各核心服务在仓库根目录**平级并列**，逻辑严格解耦、物理同仓演进，统一经由 `RunSpec / EvidenceBundle / Verdict` v1 契约通信（跨服务零耦合边界由 [`kernel/tests/test_monorepo_boundaries.py`](kernel/tests/test_monorepo_boundaries.py) 通过 AST 自动守护）：

| 目录 | 定位 | 独立测试命令 |
| :--- | :--- | :--- |
| [`kernel/`](kernel/) | **Python 执行与采集内核**（FastAPI 后端 `backend/` + 极简中文控制台 `web/` + 场景运行时 `octagon/`） | `cd kernel && uv run pytest -q` / `cd kernel/web && npx tsc -b && npm test` |
| [`release-gate/`](release-gate/) | **CI 发版门禁 CLI**（消费 `Verdict` API，支持红黄灯退出码、影子模式账本、带审计例外放行） | `cd release-gate && uv sync --extra dev && uv run pytest -q` |
| [`skill-studio/`](skill-studio/) | **独立 Skill Studio 服务**（独立 SQLite、HTTP 调任意内核、生成含对照组净增益的 `SkillPassport`） | `cd skill-studio && uv sync --extra dev && uv run pytest -q` |
| [`evals/`](evals/) | **独立评分与裁决服务**（`octagon-evals`） | `cd evals && uv run --extra dev pytest -q` |
| [`app-audit/`](app-audit/) | **活体 Web 制品生产可用度评测服务**（`octagon-app-audit`：五维底线黑盒体检 + `Verdict`） | `cd app-audit && uv sync --extra dev --extra server && uv run pytest -q` |
| [`contracts/`](contracts/) | **共享 v1 契约模型**（`octagon-contracts`：零依赖 Python 模型，定义 `RunSpec` / `EvidenceBundle` / `Verdict`） | `cd contracts && uv run --with pytest pytest -q` |
| [`envs/`](envs/) | 共享示例评测场景（真实业务场景库保持独立私仓挂载） | — |
| [`docker/`](docker/) | 共享 Agent 运行时沙盒镜像（`docker/agent-runtime`） | `make sandbox-image` |
| [`docs/`](docs/README.md) | 统一文档中心（跨服务架构、各子服务指南、设计规格、阶段报告与历史归档） | — |

在仓库根目录一键跑全部服务测试：

```bash
make test-all       # test-kernel + test-services
make test-kernel    # kernel 后端 pytest + kernel/web 类型检查与单测
make test-services  # 独立服务测试套件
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

写场景的完整契约见 [docs/kernel/environments.md](docs/kernel/environments.md)。

---

## 支持的 Agent 与模型

内核以 Blade Agent（`blade-agent`）为核心，搭配任意模型运行，同时支持以下 Agent harness：

| agent | 接入方式 | 除 API key 外的前置 |
|---|---|---|
| `blade-agent` | REST + Socket.IO | 一个运行中的 blade-agent server（装 `open-agent-octagon[blade]`） |
| `claude-code` | CLI 子进程 | 本机 PATH 有 `claude` |
| `codex` | CLI 子进程 | 本机 PATH 有 `codex` |
| `kimi-code` | CLI 子进程 | 本机 PATH 有 `kimi` |
| `opencode` / `mimo-code` | CLI 子进程 | 本机 PATH 有对应 CLI |
| `workbuddy` | CLI 子进程 | 本机 PATH 有 `workbuddy` / `codebuddy`、设 `WORKBUDDY_CLI_PATH` 或安装 macOS `WorkBuddy.app` |
| `dsh` | Python SDK | 装 `open-agent-octagon[dsh]` |
| `fake` | 进程内 | 无——确定性示例 agent，供无凭据的冒烟/CI |

各 agent 使用其**完整原生能力**运行：框架不为「拉平能力」而裁剪 agent 的工具、
skills 或任务分解方式。公平指相同任务、输入材料、时间预算与外部资源边界，而不是相同
工具集；这些差异本身就是证据的一部分。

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

> **内核接口边界**：内核仅挂载核心执行与采集路由（`/api/v1/*`、`/api/runs/*`、`/api/envs*`、
> `/api/agents`、Wire 反代与 Env Attempt Server）。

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

## 数据治理（attempt_provenance）

新产生的每次 attempt 都会写入一行 `attempt_provenance`，固定四个版本锚点，供后续统计
（注册表 / 作品集决策）可信追溯：

- **env** —— 场景评分契约的内容哈希（`meta.yaml`/`core.py`/`scorer.py`/`tasks/`/`private/`/judge 资产）
- **task** —— 规范化 task JSON 哈希
- **agent** —— agent 名称 + 宿主 CLI 版本（`claude --version` / `codex --version`，尽力而为）+ 规范化模型 id
- **judge** —— judge 模型 + prompt 版本（从 `scoring-work/<job>/judge_result.json` 回读）+ rubric 哈希/版本

写入分两个幂等阶段：attempt 创建时（`runner._create_attempt_sync`）写入 env/task/agent/input
锚点（`provenance_complete=0`）；评分提交时（`scoring_queue`）补齐 judge/manifest/cli 锚点并置
`provenance_complete=1`。两步都是尽力而为，绝不阻塞执行。

**存量 attempt 没有 provenance 行**——视为「治理前」数据，统计时须排除（过滤
`provenance_complete=1`），或在使用时接受版本锚点未冻结这一前提。schema 变更为纯增量，
不改动任何既有表或列。

已知局限：有 5 个场景 import 框架的 `backend.*`，因此 `env_dir_hash` 对它们无法捕获框架变更；
judge 锚点依赖 `scoring-work` 中保留的 `judge_result.json`。

## 文档

全仓统一文档入口：**[docs/README.md](docs/README.md)**。

- [docs/architecture.md](docs/architecture.md) — Monorepo 架构与数据流
- [docs/scoring-principles.md](docs/scoring-principles.md) — 跨服务通用评测原则
- [docs/kernel/README.md](docs/kernel/README.md) — 执行内核文档（[接口与控制台](docs/kernel/frontend-and-api.md)、[Agent 接入](docs/kernel/agents.md)、[场景与任务规范](docs/kernel/environments.md)、[场景前置依赖](docs/kernel/env-prerequisites.md)、[Wire 观测](docs/kernel/wire-observability.md)、[对比分析设计](docs/kernel/comparison.md)）
- [docs/contracts/README.md](docs/contracts/README.md) — v1 三契约与 [EvidenceBundle/Verdict HTTP 消费指南](docs/contracts/verdict-api-contract.md)
- [docs/skill-studio/README.md](docs/skill-studio/README.md) — Skill Studio 设计方案与实施清单
- [docs/evals/README.md](docs/evals/README.md) — Evals 独立评分层架构、pi-judge 与场景契约 v2
- [docs/release-gate/README.md](docs/release-gate/README.md) — Release Gate 门禁 CLI 与 Probe 探针认证规范
- [docs/app-audit/README.md](docs/app-audit/README.md) — App Audit 设计方案与五维底线评分标准
- [docs/specs/README.md](docs/specs/README.md) & [docs/reports/README.md](docs/reports/README.md) — 设计规格与阶段调研报告
- [kernel/tests/contract/README.md](kernel/tests/contract/README.md) — 语言无关 v1 HTTP 契约一致性测试套件

---

## License

MIT，见 [LICENSE](LICENSE)。