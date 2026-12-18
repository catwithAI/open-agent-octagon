# 平台拆分与三契约落地任务书（多子智能体并行开发版）

> **关联设计**：[`design.md`](./design.md)  
> **适用模式**：多路并行子智能体开发（`opencode` + `magpie/auto/deepseek-v4.1-flash` + `--worktree`）→ 逐 Task 审阅 `git diff` 与单测 → 按 Wave 顺序提交并合入 PR。

---

## 一、并行波次与依赖 DAG

```text
Wave 0 (串行底座，先合入 main)
  └── T0.1  三契约 Pydantic 模型 & JSON Schema 冻结  [PR #1]
        │
        ▼ (基于 Wave 0 合入后的 main，以下 4 个任务文件完全不重叠，可 4 路并行)
Wave 1 (4 路完全并行 --worktree)
  ├── T1.1  只读 EvidenceBundle & Verdict 投影引擎 + /v1 API      [PR #2]
  ├── T1.2  Probe 探针认证框架 & 内置场景探针 CI 样板              [PR #3]
  ├── T1.3  skill_eval 独立 SQLite 解耦 & 架构边界守护测试         [PR #4]
  └── T1.4  主仓瘦身：剥离 rubric_evolution 运行时钩子与死代码     [PR #5]
        │
        ▼ (Wave 1 全部合入后，进入跨语言契约验证)
Wave 2 (2 路并行，跨仓独立)
  ├── T2.1  语言无关 HTTP 契约一致性测试套件 (open-agent-octagon)  [PR #6]
  └── T2.2  open-agent-octagon-go 契约对齐与首轮跑通 (Go 独立仓)    [Go PR #1]
```

### 全局并行开发硬纪律（发给每个子智能体）
1. **严格遵守 Write Scope**：禁止修改本任务范围外的文件；若发现外部依赖缺失，在汇报中标注而不是越界改代码。
2. **禁止破坏既有测试与向后兼容**：老数据库（无新字段/保留历史表）必须可正常打开读取；既有 `/api/*` 路由行为不得回归。
3. **禁止触碰生产/部署配置**：不修改 `octagon.yaml`、`.env`、远端 k8s 配置。
4. **每个 Task 完成必须附带**：新增单测全部通过 + 既有受影响单测通过 + 干净的 `git diff`。

---

## 二、Wave 0：契约冻结（串行，先合入）

### `T0.1` 定义三契约强类型模型与 JSON Schema

- **分支 / PR**：`feat/contracts-v1` → PR #1
- **依赖**：无
- **Write Scope（独占文件）**：
  - 新增 `backend/contracts.py`
  - 新增 `tests/test_contracts.py`
- **Do Not Touch**：不改 `backend/main.py`、`backend/api.py`、`backend/db.py`、`backend/skill_eval/`
- **实现清单**：
  1. 在 `backend/contracts.py` 用 Pydantic v2 定义三张 v1 契约模型，字段严格对齐 `design.md` 第 3 节：
     - `RunSpec`（`schema_version: Literal["octagon-run-spec-v1"]`，含 `AssetRef(kind: Literal["skill", "solution", "plugin", "miniapp"], source, asset_id, snapshot_hash)`、`TargetSpec(agent, model, policy_mode)`、`EnvRef`、`BudgetSpec`、`baseline_verdict_id`）
     - `EvidenceBundle`（`schema_version: Literal["octagon-evidence-bundle-v1"]`，含 `ProvenanceSnapshot`、`WireSummary(coverage: Literal["full", "partial", "none"], ...)`、`CostSummary`、`failure_kind: Literal["infra", "agent", "timeout", "model_integrity"] | None`）
     - `Verdict`（`schema_version: Literal["octagon-verdict-v1"]`，含 `decision: Literal["pass", "warn", "block", "infra_error"]`、`HardGateResult(layer: Literal["L1", "L2"], status, probe_certified)`、`SoftFinding(layer: Literal["L3"], severity, detail, score_hint)`、`RequestedChangeItem`（字段与 `backend/iteration/models.py` 的 `RequestedChange` 完全对齐）、`BaselineDiff`、`replay_cmd`）
  2. 提供 `export_json_schemas() -> dict[str, dict]` 辅助函数，方便后续 Go 侧或 CI 做 Schema 校验。
  3. 编写 `tests/test_contracts.py`：覆盖合法样本往返序列化（round-trip）、非法枚举/缺必填字段拦截、JSON Schema 导出校验。
- **验收命令**：
  ```bash
  uv run pytest tests/test_contracts.py -v
  ```

---

## 三、Wave 1：4 路并行开发（文件完全不重叠）

> **注意**：Wave 1 四个任务均从合入 `T0.1` 后的最新 `main` 拉出独立 worktree。为避免同时修改 `backend/main.py` 产生冲突，`T1.1` 负责注册新路由，`T1.3` / `T1.4` 仅修改各自独立模块（或把 `main.py` 的微小接线留给最后合入的 PR 统一处理）。

### `T1.1` 实现只读 `EvidenceBundle` & `Verdict` 投影引擎与 `/v1` API

- **分支 / PR**：`feat/verdict-projection-api` → PR #2
- **依赖**：`T0.1`
- **Write Scope（独占文件）**：
  - 新增 `backend/verdict.py`（纯只读投影逻辑 + FastAPI APIRouter）
  - 修改 `backend/main.py`（**仅允许**新增 2 行 `register_verdict_routes(app)` 注册路由，不得改动其他行）
  - 新增 `tests/test_verdict.py`
- **Do Not Touch**：不改 `backend/db.py`、`backend/runner.py`、`backend/scoring_queue.py`、`backend/skill_eval/`、`backend/rubric_evolution/`
- **实现清单**：
  1. 在 `backend/verdict.py` 实现纯只读投影函数：
     - `build_evidence_bundle(db_path, data_path, attempt_id) -> EvidenceBundle`：从现有 `attempts`、`attempt_provenance`、`cost` 与磁盘 `trajectory.atif.json` / `workspace` 组装，缺字段安全降级（`coverage="none"`、`status="settling"`），**绝不写库、绝不改权威分**。
     - `build_verdict(db_path, data_path, attempt_id, baseline_attempt_id=None) -> Verdict`：
       - 若 `failure_kind == "infra"` → `decision = "infra_error"`；
       - 汇聚确定性门禁（`hard_gates`）与语义检查（`soft_findings`），以及若存在 `iteration` 评审记录则映射为 `requested_changes`；
       - 若提供 `baseline_attempt_id`，复用 `backend/decision_fork.py` 计算 `first_divergence_step` 与 `cost_delta_usd`；
       - 决策规则：任一 `hard_gates` 失败且 `probe_certified=True` → `block`；全过但有 `soft_findings` 告警 → `warn`；否则 `pass`。
  2. 注册只读 HTTP 路由：
     - `GET /api/v1/attempts/{attempt_id}/evidence`
     - `GET /api/v1/attempts/{attempt_id}/verdict`（支持可选查询参数 `?baseline_attempt_id=...`）
  3. 编写 `tests/test_verdict.py`：覆盖 `pass` / `warn` / `block` / `infra_error` 四态、历史无 provenance 旧数据兼容、缺失 attempt 返回 404、只读不写库断言。
- **验收命令**：
  ```bash
  uv run pytest tests/test_verdict.py tests/test_contracts.py -v
  ```

---

### `T1.2` Probe 探针认证框架 & 内置示例场景探针 CI 样板

- **分支 / PR**：`feat/probe-certification` → PR #3
- **依赖**：`T0.1`
- **Write Scope（独占文件）**：
  - 新增 `backend/probes.py`
  - 新增 `scripts/verify_probes.py`
  - 新增 `envs/example-coding/probes/`（含 1 个已知好产物 + 2 个已知坏产物与 `manifest.yaml`）
  - 新增 `envs/example-tool-use/probes/`（含 1 个已知好产物 + 2 个已知坏产物与 `manifest.yaml`）
  - 新增 `tests/test_probes.py`
- **Do Not Touch**：不改 `backend/main.py`、`backend/api.py`、`backend/skill_eval/`、`envs/*/scorer.py`（只读调用 scorer，不修改已有评分逻辑）
- **实现清单**：
  1. 在 `backend/probes.py` 定义探针清单模型 `ProbeSpec(id, expected_pass: bool, expected_failed_dims: list[str], workspace_dir, description)` 与执行器 `verify_env_probes(env_dir) -> ProbeReport`。
  2. 探针校验逻辑（零 LLM、纯确定性断言）：
     - 加载对应 env 的 `scorer.py`，分别对每个 probe 样本执行评分；
     - `expected_pass=True` 样本必须通过（测防误报）；
     - `expected_pass=False` 样本必须失败且命中 `expected_failed_dims`（测防漏报）；
     - 输出每个维度的 `probe_certified: bool` 与汇总报告（JSON）。
  3. 为仓库内置的两个自包含场景 `envs/example-coding` 和 `envs/example-tool-use` 各编写 3 个离线探针样本（1 好 + 2 坏），确保无外网、无 API Key 下 CI 100% 可跑绿。
  4. 提供 CLI 入口 `scripts/verify_probes.py --envs-path ./envs`（全部通过 exit 0，任一失败 exit 1 并打印失败明细）。
- **验收命令**：
  ```bash
  uv run pytest tests/test_probes.py -v
  uv run python scripts/verify_probes.py --envs-path ./envs
  ```

---

### `T1.3` `skill_eval` 独立 SQLite 解耦 & 架构边界守护测试

- **分支 / PR**：`feat/skill-eval-db-isolation` → PR #4
- **依赖**：`T0.1`
- **Write Scope（独占文件）**：
  - 修改 `backend/config.py`（仅在 `SkillEvalConfig` 新增 `db_path: str | None = None` 及环境变量 `OCTAGON_SKILL_EVAL_DB_PATH` 解析）
  - 修改 `backend/skill_eval/storage.py` 或新增 `resolve_skill_eval_db_path(cfg)` 辅助函数
  - 修改 `backend/skill_eval/bridge.py`（允许从独立 `skill_eval` DB 读取 snapshots 与 telemetry）
  - 新增 `tests/test_skill_eval_isolation.py`
- **Do Not Touch**：不改 `backend/verdict.py`、`backend/probes.py`、`backend/rubric_evolution/`；**注意**：`backend/main.py` 若需把 `resolve_skill_eval_db_path(cfg)` 传给 `RunService`，仅改第 84 行 1 处并在 PR 描述标明（与 `T1.1` 在文件末尾注册路由无行冲突）。
- **实现清单**：
  1. 在 `SkillEvalConfig` 新增 `db_path: str | None = None`：
     - 未显式配置时，若 `<data_path>/skill_eval.db` 已存在或新部署环境，默认支持切到独立 `<data_path>/skill_eval.db`（同时保留显式指回 `octagon.db` 的兼容选项，避免破坏存量单库数据）。
  2. 确保 `backend/skill_eval/bridge.py` 查表时指向 `resolve_skill_eval_db_path(cfg)` 而非硬编码 `octagon.db`。
  3. 在 `tests/test_skill_eval_isolation.py` 中编写两部分测试：
     - **独立库运行测试**：验证 `skill_eval` 读写独立 `skill_eval.db` 时与主库 `octagon.db` 零锁竞争，且 `bridge.py` 能正常读取快照；
     - **AST 架构边界守护测试**：扫描 `backend/skill_eval/**/*.py` 的 import，断言不新增对 `backend.runner`、`backend.scoring_queue`、`backend.rubric_evolution`、`backend.experiments` 内部实现的直接耦合（防止“城中之城”继续膨胀）。
- **验收命令**：
  ```bash
  uv run pytest tests/test_skill_eval_isolation.py tests/test_skill_eval*.py -v
  ```

---

### `T1.4` 主仓瘦身：剥离已冻结的 `rubric_evolution` 运行时钩子

- **分支 / PR**：`chore/detach-rubric-evolution` → PR #5
- **依赖**：`T0.1`（建议在 `T1.1` / `T1.3` 合入后再 rebase 合入，避免 `main.py` 冲突）
- **Write Scope（独占文件）**：
  - 修改 `backend/runner.py`（移除第 645 行 `record_evaluation_outcome_sync` 调用）
  - 修改 `backend/scoring_queue.py`（移除第 1031 行 `record_evaluation_outcome_sync` 调用）
  - 修改 `backend/main.py`（移除启动时 `reconcile_unexecutable_active_rubrics_sync` 与 `rubric_evolution_enabled` 后台任务启动钩子）
  - 修改 `backend/config.py`（标记 `rubric_evolution_*` 配置项为 deprecated no-op，保留字段防旧 `octagon.yaml` 解析报错）
  - 新增/更新 `tests/test_rubric_evolution_detached.py`
- **Do Not Touch**：
  - **严禁删除 `backend/db.py` 中的历史表结构**（保证存量 SQLite 数据库向前兼容）；
  - 本 PR **先断钩子不删目录**（或在确认无任何测试引用后再做独立清理 PR），保持改动小且可回滚；
  - 不改 `backend/verdict.py`、`backend/probes.py`、`backend/skill_eval/`。
- **实现清单**：
  1. 移除主执行/评分链路（`runner.py`、`scoring_queue.py`、`main.py`）对 `backend/rubric_evolution/` 的全部运行时调用。
  2. 保留只读查询接口（如 `api.py` 里的历史查询端点）或让其在无数据时安全返回空列表，确保前端不报 500。
  3. 编写 `tests/test_rubric_evolution_detached.py`：AST 断言 `runner.py`、`scoring_queue.py`、`main.py` 不再 import `rubric_evolution`，且包含旧 `rubric_evolution_*` 字段的 `octagon.yaml` 仍可正常 `Settings.model_validate`。
- **验收命令**：
  ```bash
  uv run pytest tests/test_rubric_evolution_detached.py -v
  ```

---

## 四、Wave 2：跨语言契约验收与 Go 内核首测

> 在 Wave 1 全部合入 `main` 后启动。`T2.1` 与 `T2.2` 位于不同仓库，可完全并行。

### `T2.1` 语言无关 HTTP 契约一致性测试套件

- **仓库**：`open-agent-octagon`
- **分支 / PR**：`test/contract-conformance-suite` → PR #6
- **Write Scope**：新增 `tests/contract/test_v1_conformance.py`、`tests/contract/README.md`
- **实现清单**：
  1. 通过环境变量 `OCTAGON_CONTRACT_BASE_URL` 指向任意后端实现（默认启动本地 Python FastAPI `TestClient`，设了 URL 则直接打真实 HTTP 服务，如 `open-agent-octagon-go`）。
  2. 使用 `T0.1` 的 Pydantic 模型校验：
     - `GET /api/v1/attempts/{id}/evidence` 返回严格符合 `octagon-evidence-bundle-v1`；
     - `GET /api/v1/attempts/{id}/verdict` 返回严格符合 `octagon-verdict-v1`；
     - `infra_error` 不会被误判为 `block`；只读接口重复调用幂等。
- **验收命令**：
  ```bash
  uv run pytest tests/contract/test_v1_conformance.py -v
  ```

---

### `T2.2` `open-agent-octagon-go` 契约对齐与首轮验证

- **仓库**：`/Users/thoma/self_codes/open-agent-octagon-go`
- **分支 / PR**：`feat/contracts-v1-alignment` → Go PR #1
- **Write Scope**：`internal/api/`、`internal/scoring/`、`internal/events/` 及对应 `*_test.go`
- **实现清单**：
  1. 在 `internal/api/server.go` 对齐 `octagon-run-spec-v1` 接收与 `GET /api/v1/attempts/{id}/evidence`、`GET /api/v1/attempts/{id}/verdict` 响应格式。
  2. 跑通 `go test ./...`，并用 `fake` adapter 跑通 `T2.1` 的契约一致性测试套件（`OCTAGON_CONTRACT_BASE_URL=http://127.0.0.1:<go-port> uv run pytest tests/contract/`）。
  3. 明确不迁入 `skill_eval/` 或 `rubric_evolution/`，保持 Go 版为纯粹轻量执行与采集内核。
- **验收命令**：
  ```bash
  go test ./...
  ```

---

## 五、Wave 3：Monorepo 收拢与上层产品落地（已完成）

> **架构决策更新**：为避免多仓碎片化 PR 与跨仓上下文割裂，同时用工程纪律（独立 `pyproject.toml`/`go.mod` + 独立 SQLite + AST 跨包边界守护）防止大泥球，将 Octagon 系列服务以根目录平级方式统一收拢为 Monorepo（`kernel/`、`octagon-go/`、`release-gate/`、`skill-studio/`、`evals/`），保密场景库 `agent-octagon-representative-envs` 仍保持独立私仓。

- **`T3.1`（`kernel/` `/api/v1/runs` + Probe 接线）**：新增 `kernel/backend/v1_runs.py`，补齐 Python 主内核 `POST /api/v1/runs`（支持 `agent="fake"` 与外部契约测试模式），并在 `kernel/backend/verdict.py` 接入 `kernel/backend/probes.py` 的真实探针认证状态。
- **`T3.2`（`release-gate/`）**：落地独立可运行的 CI 发版门禁 CLI（消费 `Verdict` API，支持红黄灯退出码、影子模式统计账本、带审计例外放行）。
- **`T3.3`（`skill-studio/`）**：落地独立可运行的 Skill Studio 服务骨架（独立 SQLite、HTTP 调任意 Octagon 内核、面向 `blade-hub` 生成含对照组净增益的 `SkillPassport` 药效证书）。
- **Monorepo 根目录平级收拢**：将 `kernel/`、`evals/`（原 `open-octagon-evals`）、`octagon-go/`（原 `open-agent-octagon-go`）、`release-gate/`、`skill-studio/` 平级并列于仓库根目录，并由 `kernel/tests/test_monorepo_boundaries.py` 守护零内部耦合。

---

## 六、多开子智能体并发执行参考命令

遵循并发开发规范（使用 `opencode` + `magpie/auto/deepseek-v4.1-flash` + `--worktree` 隔离）：

```bash
# Step 1: 先串行跑 Wave 0 (T0.1)，Review 并合入 main
opencode run -m magpie/auto/deepseek-v4.1-flash --auto --archived --worktree \
  "阅读 docs/specs/261218-platform-split-and-contracts/design.md 和 tasks.md，严格按 T0.1 的 Write Scope 和验收标准实现 backend/contracts.py 和 tests/test_contracts.py，运行 pytest 验证通过并汇报 git diff。"

# Step 2: T0.1 合入 main 后，4 路并行起 Wave 1 (T1.1 / T1.2 / T1.3 / T1.4)
# 每个 worker 独立 --worktree，文件互不重叠，完成后逐个 review git diff + pytest 并分别提 PR
```

---

## 六、PR 合并检查表（每个 PR 提交前必过）

- [ ] `git diff --stat` 仅包含当前 Task 声明的 Write Scope 文件
- [ ] 本 Task 新增单测与既有相关单测全部通过（`uv run pytest ...`）
- [ ] `git status` 无未追踪的临时文件、无 `.env` / `octagon.yaml` 泄露
- [ ] PR 描述中注明对应的 Task ID、验证命令输出及对下游 Wave 的影响
