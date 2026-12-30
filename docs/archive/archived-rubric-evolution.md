> **⚠️ 历史归档文档**：`backend/rubric_evolution/` 已在 PR #61 中从执行内核彻底移除；现行确定性门禁与探针规范见 [`docs/release-gate/extracted-probes-and-gate.md`](../release-gate/extracted-probes-and-gate.md)。返回 [归档索引](./README.md)。

# Rubric Evolution 归档与剥离记录

- **记录日期**：2026-12-18
- **对应任务**：T1.4 主仓瘦身：剥离已冻结的 `rubric_evolution` 运行时钩子（`chore/detach-rubric-evolution`）
- **状态**：运行时钩子已断开；目录与历史表暂留，后续独立清理 PR 处理
- **关联设计**：[`design.md`](../specs/261218-platform-split-and-contracts/design.md) 第 5 节；审计报告 [`docs/reports/261127-project-evaluation/`](../reports/261127-project-evaluation/README.md)

---

## 1. 剥离清单

本次只断开主仓执行/评分/启动链路对 `backend/rubric_evolution/` 的运行时调用钩子，不删除目录、不经由 git 重写历史。

### 1.1 已移除的运行时钩子

| 文件 | 移除内容 | 原行为 |
|---|---|---|
| `backend/runner.py` | 评分事务 `commit_scoring_result` 之后对 `rubric_evolution.collector.record_evaluation_outcome_sync` 的懒 import 与调用（`metadata={"source": "runner"}`） | 把官方评分结果派生写入 Product Judge Record |
| `backend/scoring_queue.py` | 官方评分提交并完成 provenance 补全后，对 `record_evaluation_outcome_sync` 的懒 import 与调用（`metadata={"source": "scoring_queue", "scoring_job_id": ...}`） | 异步评分队列派生写入 Product Judge Record |
| `backend/main.py`（启动修复） | `not display_only` 分支内对 `reconcile_unexecutable_active_rubrics_sync` 与 `reconcile_unversioned_process_evidence_sync` 的 import 与启动修复 | 启动时隔离不可执行的 Active Rubric / 无版本溯源的跨层证据 |
| `backend/main.py`（演进调度器） | 受 `cfg.octagon.rubric_evolution_enabled` 控制的整个后台启动块：`register_process_rubric_v1_sync`、`bootstrap_environment_rubrics_sync`、`backfill_process_analysis_artifacts_sync` 后台回填、`run_scheduler_loop` 常驻任务与 `app.state.rubric_evolution_stop` 事件 | 注册 Process Rubric、按环境 judge 契约 bootstrapping、跨层回填与周期演进调度 |
| `backend/config.py` | `rubric_evolution_*` 配置字段全部标记为 deprecated no-op | 仅保留 YAML 解析兼容，不再驱动任何运行时行为 |

### 1.2 保留的兼容配置项（deprecated no-op）

`backend/config.py` 的 `OctagonSection` 继续接受以下旧 `octagon.yaml` 字段，并对字段声明 `deprecated=True`；值会被正常解析但运行时完全忽略：

- `rubric_evolution_enabled`
- `rubric_evolution_scan_interval_seconds`
- `rubric_evolution_environment_threshold`
- `rubric_evolution_cross_environment_threshold`
- `rubric_evolution_process_threshold`
- `rubric_evolution_association_threshold`
- `rubric_evolution_overlap_ratio`

### 1.3 暂未删除 / 明确保留的部分

- `backend/rubric_evolution/`（19 个 Python 文件，约 5,318 LOC）：按任务约定“先断钩子不删目录”，本次不删除，待确认无任何测试或工具引用后再以独立清理 PR 移除。
- `backend/db.py` 中的历史表结构与迁移逻辑：全部原样保留（见第 3 节）。
- 只读历史查询接口（`backend/api.py` 中的 `/api/rubrics`、`/api/rubric-evolution/batches`、`/api/rubric-evolution/candidates` 等）：保留现状；无新数据时安全返回已有历史记录或空列表，不返回 500。
- 旧文件系统产物路径（`<data_path>/rubric-evolution/` 下的 batches / proposals / memory / replays）：不主动清理，作为只读历史留存。

---

## 2. 冻结原因（审计决策 D1）

依据 2026-11-27 项目审计确认决策 **D1 — 冗余 Research 子系统处置**（见 `docs/reports/261127-project-evaluation/05-master-task-plan.md` 与 `03-research-analytics-audit.md`）：

1. **过度设计且核心路径无法闭合**：`backend/rubric_evolution/` 约 5,318 LOC、19 文件、8 套 schema，但当前无法激活环境 rubric，核心演进循环实际没有持续生产数据。
2. **缺少数据生产者**：主执行与评分链路此前仅以 fail-open 方式写入派生 Judge Record，无法形成可验证的闭环；归档后不再从官方评分路径派生写入。
3. **离线回放存在金标自证缺陷**：`active_loop.py` 的离线回放以自身标注为证据，无法独立证明评分器有效性，不能作为硬门禁依据。
4. **处置决定**：按 D1 冻结，不再修复其非关键 bug，也不复活该子系统；架构演进明确以可执行、可验真的 **Probe / Verdict** 体系替代（见第 4 节）。

---

## 3. 保留兼容的表结构

`backend/db.py` 的建表脚本与 `_migrate_rubric_evolution()` 保持不变，保证存量 SQLite 数据库（含历史 Rubric 数据）可继续正常打开、迁移与只读查询：

### 3.1 历史表

| 表名 | 用途 |
|---|---|
| `rubric_versions` | Rubric 版本注册表（含 `evolution_domain`、`executor_kind` 扩展列） |
| `active_rubrics` | 各环境当前激活 Rubric 指针（`runs` / `attempts` 仍可读取 `rubric_version` 冻结值） |
| `rubric_score_revisions` | 只追加的评分修订记录（含 `operation_id` 幂等索引） |
| `rubric_judge_records` | 历史 Judge Record（含 `operation_id` 幂等索引） |
| `rubric_evolution_batch_members` | Product Judge Record 批次成员关系 |
| `evolution_contract_versions` | Process / Association 演进契约版本 |
| `evolution_active_contracts` | Process / Association 当前激活契约指针 |
| `process_judge_records` | 历史 Process Judge Record |
| `process_evolution_batch_members` | Process Judge Record 批次成员关系 |
| `association_cases` | Process/Product 关联案例 |
| `association_evolution_batch_members` | Association 案例批次成员关系 |
| `association_hypotheses` | Association 假设版本 |

### 3.2 兼容列与迁移

- `runs.rubric_version TEXT`
- `attempts.rubric_version TEXT`
- `_migrate_rubric_evolution()` 仍随 `_init_db_sync()` 执行，补充历史缺失列与唯一索引（`idx_rubric_score_revisions_operation`、`idx_rubric_judge_records_operation` 等）。

**写入边界**：剥离后 `runner.py`、`scoring_queue.py`、`main.py` 不再向上述演进表派生写入；仅有只读查询接口与旧数据兼容读取保留。因此历史数据库不会因旧字段或旧表缺失而报错。

---

## 4. 未来演进方向：以可执行 Probe / Verdict 替代

`rubric_evolution` 不复活；动态评分与门禁能力统一收口到三契约体系（`RunSpec` → `EvidenceBundle` → `Verdict`）：

1. **执行与裁决分离**：`open-agent-octagon` / `open-agent-octagon-go` 只负责按 `RunSpec` 隔离运行并采集不可变 `EvidenceBundle`；裁决与评分由 `open-octagon-evals` 只读产出 `Verdict`，绝不回写执行态或修改权威分数。
2. **可执行 Probe 替代离线 Rubric 演进**：场景与探针资产库（`agent-octagon-representative-envs`）为每个可进硬门禁的维度维护已知好/坏 Probe 样本，作为评分器的单元测试；`POST /v1/probes/verify` 输出 `probe_certified` 认证结果。
3. **硬门禁以 Probe 认证为前提**：`Verdict` 中只有 `probe_certified: true` 的 L1/L2 硬门禁失败才触发 `block`；L3 语义检查只产生 `soft_findings` 黄灯告警；基础设施故障显式归为 `infra_error`，不误判为能力失败。
4. **动态演进的合法载体**：后续如需演进评分维度，应通过版本化 Probe 集与受约束 Verdict/评估规则演进，在 CI 中持续验证防误报与防漏报，而不是恢复静态离线 Rubric 自证循环。
5. **跨语言一致**：`open-agent-octagon-go` 只承接轻量高并发执行与采集内核，不迁入 `skill_eval/` 或 `rubric_evolution/`。

---

## 5. 验证

- `tests/test_rubric_evolution_detached.py`：
  - AST 断言 `backend/runner.py`、`backend/scoring_queue.py`、`backend/main.py` 不再引用 `rubric_evolution`；
  - 验证包含旧 `rubric_evolution_*` 字段的 `octagon.yaml` 仍可被 `Settings.model_validate` 正常解析且字段值保留为 deprecated no-op；
  - 验证历史 Rubric Evolution 表结构与 `rubric_version` 列仍由 `_init_db_sync` 创建。
- 命令：`/Users/thoma/self_codes/open-agent-octagon/.venv/bin/pytest tests/test_rubric_evolution_detached.py -v` 及受影响既有单测。
