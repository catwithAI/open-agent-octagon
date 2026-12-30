> **⚠️ 历史归档文档**：内核旧 `backend/skill_eval/` 已彻底下线并由独立服务 [`skill-studio/`](../../skill-studio/README.md) 承接；现行设计见 [`docs/skill-studio/design.md`](../skill-studio/design.md)。返回 [归档索引](./README.md)。

# `backend/skill_eval/` 拆出盘点与迁移改造清单

> **盘点日期**：2026-12-18（历史拆出基线）  
> **来源**：`open-agent-octagon/backend/skill_eval/`（T1.3 时点）  
> **目标承接仓**：`octagon-skill-studio`  
> **目标形态**：独立进程 + 独立 SQLite + 独立文件存储；通过三契约 HTTP（`RunSpec` / `EvidenceBundle` / `Verdict`）调用 Octagon 执行与裁决内核，聚焦 **Skill 能力提升与多模型执行稳定性调优**（最新架构设计见 [`docs/skill-studio/design.md`](../skill-studio/design.md)）。

---

## 1. 模块盘点（23 个 Python 文件，约 4,319 行）

| 模块 | 行数 | 职责 | 当前对主仓/外部依赖 |
|---|---:|---|---|
| `__init__.py` | 1 | 包声明，说明 Skill Eval 独立于场景评分与 attempt | 无 |
| `schema.py` | 201 | `skill_eval_*` 表、索引、不可变触发器的幂等迁移 `migrate(conn)` | 纯 `sqlite3` |
| `repository.py` | 82 | 短事务 SQLite 连接/`transaction()`/`initialize()`，WAL、`busy_timeout`、`foreign_keys`、`BEGIN IMMEDIATE` | 纯 `sqlite3` |
| `storage.py` | 293 | 内容寻址不可变 blob/manifest/previews 存储，串行化发布与孤儿回收（`Store.guard()` 进程内 RLock + `flock`） | 纯标准库（本 Task 新增 re-export `resolve_skill_eval_db_path`） |
| `service.py` | 399 | 资产域：导入/提交/草稿/快照/发布/导出、输入上传、实验 CRUD；`SkillService`、`EvalError` | 内部模块 |
| `runs.py` | 262 | 运行域：`RunService`（`create_run`、消息/交互/停止/完成/备注、幂等键、队列 job 入库、display_only/execution 开关） | `SKILL_EVAL` 配置（`Settings.skill_eval` / `octagon.display_only`） |
| `packages.py` | 233 | Skill ZIP/目录解析、frontmatter 校验、限额、路径安全、导出 | `PyYAML`；`.repository` / `.storage` |
| `catalog.py` | 92 | 只读扫描服务器配置的 catalog roots，复制为不可变包；不暴露服务器路径 | `.packages` / `.service` / `.storage` |
| `artifacts.py` | 82 | 从远端会话回收最终产物到不可变 blob，记录缺口/输入修改观测，两次读取一致性校验 | `.service` / `.storage`；runtime 协议 |
| `body_limits.py` | 45 | ASGI 中间件：在 FastAPI 解析/落盘前限制 `/api/skill-eval` 的 multipart/JSON 请求体 | `starlette` |
| `capabilities.py` | 82 | 只读发现：SDK/CLI 版本、Blade 模型目录、能力声明与限额 | `httpx`；`backend.config.Settings` |
| `capture.py` | 48 | 事件采集策略解析 + 脱敏边界，生成 capture manifest | **`backend.wire.policy`、`backend.wire.redaction`** |
| `events.py` | 98 | 事件持久化（顺序号、source 去重、事务内追加）与内存级 SSE 订阅通知 | `.capture` / `.repository` |
| `process.py` | 133 | 将公开 Blade 事件投影为 turn/action 视图与 ATIF 摘要输入；不重建隐藏推理 | 无 |
| `queries.py` | 162 | 历史/记录组 keyset 分页、比较 manifest 冻结、skill/artifact 文本 diff | `.service` / `.runs` / `.storage` |
| `reruns.py` | 97 | 人工确认的重跑计划（`reuse_all` / `replace`），上下文 hash/过期/并发校验 | `.service` / `.storage` |
| `previews.py` | 56 | 通过 blob hash 生成受限文本/Office 预览描述符 | **`backend.artifact_preview`** |
| `runtime.py` | 129 | `BladeSkillRuntime`：直接调用 `blade-agent-kit` SDK 创建会话/上传 skill/input/chat/stop/history/list_files/download | **`blade_agent_kit`（当前仅 blade-agent）**、`httpx` |
| `worker.py` | 432 | 持久化 job 领取/租约续期/检查点/执行：prepare、skill 上传、chat、消息投递、finish、collect；模型观测与事件落库 | **`backend.wire.redaction`**；runtime 协议 |
| `recovery.py` | 112 | 启动/租约过期恢复：先对账远端事实，再安全续跑或标 `acceptance_unknown`；不盲目重发动作 | **`backend.wire.redaction`**（动态 import）；runtime 协议 |
| `bridge.py` | 723 | 只读桥：列出/解析不可变 snapshots 供 Experiment Matrix 选择；由 run 事件计算 token/成本曲线与 ATIF-v1.7 摘要 | **`backend.config`**、**`backend.cost.estimate`**；可直接接收独立 Skill Eval DB / Settings |
| `api.py` | 227 | 资产域 FastAPI 路由与 `create_app(service)` 测试 harness、异常映射 | `fastapi`/`pydantic`/`starlette`；`backend.display_only`（仅 `create_app` 测试 harness） |
| `run_api.py` | 330 | 运行/证据/流式/产物/历史/比较/rerun/bridge HTTP 契约 | `fastapi`/`pydantic`/`starlette`；内部模块 |

### 1.1 当前进程内组合方式

`backend/main.py` 在 `create_app()` 中：

1. 构造 `RunService(db_path, data_path, limits=..., settings=cfg)` —— T1.3 已将 `db_path` 改为 `resolve_skill_eval_db_path(cfg)`；
2. 注册 `api.py`（资产域）与 `run_api.py`（运行域）路由到同一个 FastAPI app；
3. `lifespan` 中若 `cfg.skill_eval.enabled` 且非 `display_only`，构造 `BladeSkillRuntime` + `Recovery` + `Worker`，作为同进程后台任务运行；
4. 注册 `BodyLimits` 中间件；
5. `backend/main.py` 末尾安装 `display_only` 全局写拦截中间件。

### 1.2 文件存储布局

`Store(data_path)` 根目录为 `<data_path>/skill-eval/`：

```text
<data_path>/skill-eval/
├── .store.lock                # flock 串行化发布/GC
├── blobs/sha256/<2位前缀>/<64位sha256>   # 不可变文件内容
├── manifests/<64位sha256>.json           # 文件清单（Entry[]）
└── previews/<64位sha256>/<filename>/...  # 派生预览缓存
```

DB 只保存内容 hash / manifest ref；历史资产不随草稿修改漂移。

---

## 2. 数据库表结构（全部 `skill_eval_*`）

T1.3 后 Skill Eval 可使用独立 `<data_path>/skill_eval.db`（`OCTAGON_SKILL_EVAL_DB_PATH` / `skill_eval.db_path` 可覆盖；未配置时优先独立文件，仅当只有历史 `octagon.db` 存在时兼容回落 `octagon.db`）。以下结构由 `schema.py::migrate()` 在一个 `SAVEPOINT skill_eval_migration` 中幂等创建/补齐。

### 2.1 资产域（`ASSET_SCHEMA`）

- **`skill_eval_skills`**：`id PK`、`scope_id`、`name`、`name_key`、`source_kind`（默认 `upload`）、`source_ref`、`created_at`、`updated_at`；`UNIQUE(scope_id, name_key)`。
- **`skill_eval_versions`**（不可变 snapshot）：`id PK`、`skill_id FK`、`content_hash`、`manifest_ref`、`created_at`；`UNIQUE(skill_id, content_hash)`、`UNIQUE(id, skill_id)`。
- **`skill_eval_releases`**：`id PK`、`skill_id FK`、`version_label`、`version_key`、`status`（`unpublished|published`）、`current_version_id`、`revision`、`source_release_id FK`、`published_at`、`source_ref`、`created_at`、`updated_at`；`UNIQUE(skill_id, version_key)`、`UNIQUE(id, skill_id)`；复合 FK 指向 `skill_eval_versions(id, skill_id)`。
- **`skill_eval_experiments`**：`id PK`、`skill_id FK`、`name`、`created_at`、`updated_at`；`UNIQUE(id, skill_id)`。
- **`skill_eval_imports`**：`id PK`、`scope_id`、`staging_ref`、`detected_name`、`detected_version`、`metadata_json`、`state`（`pending|committed|expired`）、`expires_at`、`created_at`、`committed_release_id FK`、`committed_result_json`。
- **`skill_eval_drafts`**：`id PK`、`skill_id FK`、`source_run_id FK`、`base_version_id`、`source_release_id`、`target_release_id`、`manifest_hash`、`revision`、`created_at`、`updated_at`；base/source/target 复合 FK 指向版本/发布记录。
- **`skill_eval_blobs`**：`hash PK`、`size`、`storage_ref`、`created_at`。
- **`skill_eval_inputs`**：`id PK`、`scope_id`、`hash FK → skill_eval_blobs`、`original_name`、`media_type`、`size`、`state`（`uploading|complete|failed`）、`created_at`。

### 2.2 运行域（`RUN_SCHEMA`）

- **`skill_eval_runs`**：`id PK`、`experiment_id`、`skill_id`、`draft_id FK`、`skill_version_id`、`source_release_id FK`、`source_release_label`、`source_release_revision`、`source_run_id FK`、`input_snapshot_json`、`input_hash`、`agent`（CHECK 目前仅 `blade-agent`）、`requested_provider`、`requested_model`、`resolved_provider`、`resolved_model`、`model_resolution_source`、`group_key`、`run_status`（`queued|preparing|active|waiting_input|waiting_continue|finishing|completed|failed|cancelled`）、`generation_status`（`idle|queued|running|paused|stopping|stopped|completed|failed`）、`capture_status`、`artifact_status`、`revision`、`finish_requested_at`、`finalized_result_ref`、`heartbeat_at`、`created_at`、`started_at`、`ended_at`、`error_code`、`error_message`、`external_refs_json`，以及迁移新增列 `stop_requested_at`。复合 FK：`(experiment_id, skill_id) → skill_eval_experiments(id, skill_id)`、`(skill_version_id, skill_id) → skill_eval_versions(id, skill_id)`。
- **`skill_eval_messages`**：`id PK`、`run_id FK`、`seq`、`kind`（`initial|followup|answer|context_reuse`）、`text`、`attachment_refs_json`、`interaction_id FK`、`source_message_refs_json`、`delivery_state`、`remote_receipt_json`、`created_at`、迁移新增 `answer_json`；`UNIQUE(run_id, seq)`。
- **`skill_eval_interactions`**：`id PK`、`run_id FK`、`remote_tool_call_id`、`question_json`、`state`（`pending|answering|answered|closed`）、`revision`、`answer_message_id FK`、`created_at`；`UNIQUE(run_id, remote_tool_call_id)`。
- **`skill_eval_generations`**：`id PK`、`run_id FK`、`generation_index`、`triggering_message_id FK`、`chat_run_id`、`status`、`started_at`、`ended_at`、`error`；`UNIQUE(run_id, generation_index)`。
- **`skill_eval_rerun_plans`**：`id PK`、`source_run_id FK`、`through_user_seq`、`mode`（`reuse_all|replace`）、`state`（`pending|confirmed`）、`confirmed_at`、`confirmed_message_refs_json`、`confirmed_input_refs_json`、`hash`、`expires_at`，以及迁移新增 `consumed_run_id FK → skill_eval_runs(id)`。
- **`skill_eval_notes`**：`run_id PK/FK`、`text`、`revision`、`updated_at`。
- **`skill_eval_jobs`**：`id PK`、`run_id FK`、`operation_id UNIQUE`、`phase`、`state`、`owner`、`lease_until`、`retry_count`、`next_retry_at`、`last_error`，以及迁移新增 `payload_json`、`checkpoint_json`。
- **`skill_eval_requests`**：`scope`、`operation`、`idempotency_key`、`request_hash`、`resource_id`、`created_at`；主键 `(scope, operation, idempotency_key)`。
- **`skill_eval_events`**：`run_id FK`、`seq`、`event_id`、`source`、`source_key`、`type`、`payload_json`、`raw_ref`、`occurred_at`、`observed_at`；主键 `(run_id, seq)`、`UNIQUE(run_id, event_id)`；唯一索引 `skill_eval_event_source(run_id, source, source_key) WHERE source_key IS NOT NULL`。
- **`skill_eval_artifacts`**：`id PK`、`run_id FK`、`relative_path`、`hash FK → skill_eval_blobs`、`size`、`media_type`、`state`、`error`、`provenance_json`；`UNIQUE(run_id, relative_path)`。
- **`skill_eval_result_collections`**：`run_id FK`、`generation`、`result_json`、`created_at`；主键 `(run_id, generation)`。
- **`skill_eval_comparisons`**：`id PK`、`scope_id`、`baseline_run_id`、`manifest_json`、`created_at`。

### 2.3 索引与触发器

- 索引：`skill_eval_runs_skill(skill_id, created_at, id)`、`skill_eval_runs_experiment(experiment_id, created_at, id)`、`skill_eval_runs_group(group_key, created_at, id)`、`skill_eval_runs_status(run_status, created_at, id)`、`skill_eval_jobs_claim(state, next_retry_at, lease_until)`。
- 部分唯一索引：`skill_eval_one_remote_writer(run_id) WHERE state='running'`、`skill_eval_one_remote_or_recovery_writer(run_id) WHERE state IN ('running','reconciling')`。
- 触发器：
  - `skill_eval_version_immutable`：禁止 `UPDATE skill_eval_versions`（不可变 snapshot）；
  - `skill_eval_published_immutable`：禁止更新已 `published` 的 release；
  - `skill_eval_experiment_skill_immutable`：禁止更改 experiment 的 `skill_id`。
- 共 **19 张表**（资产 8 + 运行 11）、索引/触发器见上。

---

## 3. HTTP 路由清单（统一前缀 `/api/skill-eval`）

> 合计 **62** 条（资产域 31 + 运行域 31）；`api.py` 在传入 `capabilities` 时才注册 `/capabilities` 与 `/models`。`/api/skill-eval` 的路由共用 `BodyLimits` 与 `EvalError` 错误格式 `{"error":{"code","message"}}`。

### 3.1 资产与草稿/发布域（`api.py`）

| 方法 | 路径 | 状态码/说明 |
|---|---|---|
| GET | `/capabilities` | 本地能力声明（传 `Capabilities` 时注册） |
| GET | `/models` | 发现模型目录（传 `Capabilities` 时注册，依赖 Blade 配置） |
| GET | `/skills` | 列出当前 scope 的 Skill |
| GET | `/skills/{id_}` | Skill 详情（含 releases） |
| GET | `/releases/{id_}` | Release 详情 |
| GET | `/releases/{id_}/export` | 导出 release ZIP |
| GET | `/catalog` | 只读 catalog 列表（`unconfigured` 时返回空） |
| POST | `/skills/from-catalog` | 201，从 catalog 复制为 import |
| POST | `/skills/import` | 201，上传 ZIP/单文件包并创建 pending import |
| GET | `/imports/{id_}` | 查询 import 状态/检测元数据 |
| POST | `/imports/{id_}/commit` | 201，提交 import 为 skill/draft/release/snapshot |
| POST | `/drafts` | 201，从 release 状态建草稿 |
| GET | `/drafts/{id_}` | 草稿元数据与文件树 |
| GET | `/drafts/{id_}/files?path=` | 读取草稿内单个文本/二进制文件 |
| GET | `/drafts/{id_}/download?path=` | 下载草稿原始文件 |
| PATCH | `/drafts/{id_}` | 原子整树修改（write/delete/rename 等，带 expected_revision） |
| POST | `/drafts/{id_}/snapshots` | 201，从草稿生成不可变 snapshot |
| POST | `/drafts/{id_}/save` | 保存草稿并更新 release/snapshot 指针 |
| POST | `/drafts/{id_}/publish` | 201，保存并发布正式版本 |
| POST | `/drafts/{id_}/export` | 导出草稿 ZIP |
| GET | `/versions/{id_}` | 不可变 snapshot 元数据 + entries |
| GET | `/versions/{id_}/files?path=` | 读取 snapshot 文件 |
| GET | `/versions/{id_}/export` | 导出 snapshot ZIP |
| POST | `/versions/{id_}/publish` | 201，将已有 snapshot 发布为新版本 |
| POST | `/inputs` | 201，上传运行输入物料 |
| GET | `/inputs/{id_}` | 输入元数据 |
| GET | `/inputs/{id_}/download` | 下载输入原始字节 |
| POST | `/experiments` | 201，创建命名实验 |
| GET | `/experiments?skill_id=` | 列出某 skill 的实验 |
| GET | `/experiments/{id_}` | 实验详情 |
| PATCH | `/experiments/{id_}` | 实验改名 |

### 3.2 运行、证据、对比与 Bridge 域（`run_api.py`）

| 方法 | 路径 | 状态码/说明 |
|---|---|---|
| POST | `/runs` | 202，创建 run（需 `Idempotency-Key`，校验模型 catalog/技能快照归属） |
| GET | `/runs/{id_}` | run 详情（含 input_snapshot、skill、experiment、note、chat_replies、final_result） |
| GET | `/runs/{id_}/messages` | 消息列表 |
| POST | `/runs/{id_}/messages` | 202，追问/发送消息（幂等键） |
| GET | `/runs/{id_}/interactions` | AskUserQuestion 交互列表 |
| POST | `/runs/{id_}/interactions/{interaction_id}/answer` | 202，回答一次交互 |
| POST | `/runs/{id_}/stop-generation` | 202，停止当前生成 |
| POST | `/runs/{id_}/finish` | 202，结束 run 并入库回收 job |
| PUT | `/runs/{id_}/note` | 带 revision 保存备注 |
| GET | `/runs/{id_}/events?after=&limit=` | 事件游标分页 |
| GET | `/runs/{id_}/evidence/{event_id}` | 取单条事件证据 |
| GET | `/runs/{id_}/process?limit=&cursor=&search=` | turn/action 投影（带游标与 head 校验） |
| GET | `/runs/{id_}/events/stream?after=` | SSE 事件流（Last-Event-ID、心跳、终态结束帧） |
| GET | `/runs/{id_}/artifacts` | 最终产物索引 |
| GET | `/artifacts/{artifact_id}/preview` | 产物预览描述符（`display_only` 只读降级） |
| GET | `/artifacts/{artifact_id}` | 下载产物字节（nosniff） |
| GET | `/runs?skill_id=&experiment_id=&...` | 历史 keyset 查询 |
| GET | `/record-groups?...` | 按 group_key 聚合的记录组 |
| POST | `/runs/{id_}/drafts` | 201，从 run 的 snapshot 派生草稿 |
| GET | `/runs/{id_}/skill/export` | 导出 run 时冻结的 skill ZIP |
| POST | `/rerun-plans` | 201，创建重跑计划 |
| GET | `/rerun-plans/{id_}` | 查询重跑计划 |
| POST | `/rerun-plans/{id_}/confirm` | 确认重跑计划（hash/过期/来源变更校验） |
| POST | `/comparisons/query` | 冻结多 run 比较 manifest |
| GET | `/comparisons/{id_}` | 查询已冻结比较 |
| GET | `/comparisons/{id_}/diff?left=&right=&kind=&path=` | result/skill/artifact 文本 diff |
| GET | `/comparisons/{id_}/artifact?run_id=&path=` | 下载比较冻结产物 |
| GET | `/comparisons/{id_}/artifact-preview?run_id=&path=` | 比较产物预览 |
| POST | `/runs/{id_}/collect` | 202，对已结束 run 重新回收产物 |
| GET | `/bridge/snapshots?limit=` | 向 Experiment Matrix 暴露不可变 snapshot 列表 |
| GET | `/runs/{id_}/telemetry` | token/成本曲线 + ATIF-v1.7 摘要 |

---

## 4. 当前对主仓的剩余依赖

### 4.1 `backend/skill_eval/` 内部直接 import 的主仓模块

| 依赖 | 使用方 | 用途 | 迁移处理 |
|---|---|---|---|
| `backend.config`（`Settings`、`SkillEvalSection`、`resolve_skill_eval_db_path`） | `capabilities.py`、`bridge.py`、`storage.py` | 读取 Blade/Skill Eval 配置、解析 DB 路径 | Studio 自建配置模型；删除主仓 config 依赖 |
| `backend.wire.policy.resolve_effective_policy` | `capture.py` | capture 策略交集/上限 | Studio 自有采集策略模块，或改为读取 `EvidenceBundle.wire_summary` |
| `backend.wire.redaction`（`redact_json`、`safe_redact_payload`、`scrub_text`） | `capture.py`、`worker.py`、`recovery.py` | 事件脱敏/敏感值清理 | 抽为共享独立包或复制到 Studio；不得反向依赖主仓 |
| `backend.cost.estimate.compute_breakdown` | `bridge.py` | 依据 pricing table 估算 token 成本 | 直接使用 `/v1/attempts/{id}/evidence` 的 `cost` 字段；删除本地估算依赖 |
| `backend.artifact_preview`（`scheduled_preview_descriptor` 等） | `previews.py` | Office/文本产物预览扫描与渲染 | Studio 自带预览器或独立预览服务 |
| `backend.display_only.install` | `api.py::create_app`（测试 harness） | 测试 app 的只读守卫 | Studio 自有只读守卫 middleware |
| `backend.db`（方向相反） | `backend/db.py::_init_db_sync` import `skill_eval.schema.migrate` | 历史单库 `octagon.db` 初始化时创建 `skill_eval_*` 表 | T1.4/后续拆出时移除该迁移钩子，主库不再创建 `skill_eval_*` 新表（历史表保留兼容读取） |

### 4.2 主仓内部对 `skill_eval` 的反向依赖

| 位置 | 依赖方式 | 说明 |
|---|---|---|
| `backend/main.py` | 构造 `RunService`（T1.3 已改用 `resolve_skill_eval_db_path(cfg)`）、注册两套路由、启动/停止 `Worker`/`Recovery`/`BladeSkillRuntime`、构造 `SkillCatalog`/`Capabilities` | 进程与路由仍在主仓装配，是拆出 Studio 的最后断点 |
| `backend/experiments/protocol.py` | `from backend.skill_eval.bridge import resolve_skill_snapshots` | Experiment Matrix 直接调用 bridge 冻结 skill snapshots；T1.3 起若传入的 `octagon.db` 无 `skill_eval_*` 表而同级存在 `skill_eval.db`，bridge 自动回落读取独立库；彻底解耦应改走 Studio HTTP 或标准契约 |
| `backend/db.py` | `migrate_skill_eval(conn)` | 旧单库迁移兼容；新增独立部署不再需要 |
| `tests/test_skill_eval_bridge.py`、`tests/skill_eval/**` | 直接 import 内部模块与 `RunService`/`SkillService` | 迁移前需保留双轨测试或改为 Studio 包测试 |

### 4.3 外部/运行环境依赖

- Python 包：`fastapi`、`starlette`、`pydantic`、`httpx`、`PyYAML`；可选 `blade-agent-kit==2612.0.0b41`（仅 `runtime.py` 使用）。
- 运行环境：`BLADE_BASE_URL`、`BLADE_API_KEY`、`OCTAGON_SKILL_EVAL_DB_PATH`、`OCTAGON_DATA_PATH`、`OCTAGON_WIRE_CAPTURE_*` 等主仓配置/环境变量；`<data_path>/skill-eval/` 文件目录。
- 外部服务：Blade Agent 会话/模型目录 REST + Socket.IO（当前只支持 `blade-agent`，schema 中 `runs.agent` 有 CHECK 约束）。

### 4.4 已守住的架构边界

- `tests/test_skill_eval_isolation.py` 的 AST 守护测试扫描 `backend/skill_eval/**/*.py`，禁止新增直接 import：
  - `backend.runner`
  - `backend.scoring_queue`
  - `backend.rubric_evolution`
  - `backend.experiments`
- 当前基线：以上四类内部模块直接 import 数为 0；后续任何提交若破坏该边界，测试立即失败。

### 4.5 T1.3 独立 SQLite 运行状态

- `SkillEvalSection.db_path: str | None = None`；`OCTAGON_SKILL_EVAL_DB_PATH` 可覆盖 YAML。
- `resolve_skill_eval_db_path(cfg)` 解析顺序：
  1. 显式 `skill_eval.db_path`（含环境变量）；
  2. `<data_path>/skill_eval.db`（新部署或独立文件已存在）；
  3. 仅存在历史 `<data_path>/octagon.db` 时回落 `octagon.db`，保证存量单库平滑兼容。
- `main.py` 第 84 行 `RunService` 与 `bridge.py` 均使用该解析函数；`bridge.py` 的 `list_bridge_snapshots` / `resolve_skill_snapshots` 支持传路径、`Settings` 或 `settings=`，且对旧 `octagon.db` 无表情况可回落同级 `skill_eval.db`。
- 独立库写入不再与主库执行/评分写事务竞争同一 SQLite 写锁（隔离测试在主库持有 `BEGIN IMMEDIATE` 时完成 Skill Eval 写入）。
- 注意：主仓 `db.py` 仍保留旧库迁移兼容；`build_skill_run_telemetry` 的计价仍依赖 `backend.cost.estimate`；`BladeSkillRuntime` 仍仅支持 `blade-agent`；`previews.py` / `capture.py` / `worker.py` 仍有主仓内部引用。这些是拆到 Studio 时必须处理的事项。

---

## 5. 迁移到 `octagon-skill-studio` 并对接 `blade-hub` 的接口改造清单

### 5.1 仓库与包结构

- [ ] 在 `octagon-skill-studio` 建立 Python 包（建议 `skill_studio/`，保持 FastAPI 服务与 worker 可独立部署），迁入 `schema/repository/storage/service/runs/packages/catalog/artifacts/events/capture/process/queries/reruns/previews/bridge/runtime/worker/recovery/capabilities/api/run_api/body_limits`。
- [ ] 拆分入口：`api`（读写 API）、`worker`（执行/回收，可多副本按租约领取）、`migrate`（独立 DB 迁移）、`cli`（live 验收/导入导出）。
- [ ] 配置模型：`StudioSettings` 独立管理 `db_path`、`data_path`、`artifacts_path`、`public_base_url`、`blade_hub_base_url`、服务鉴权、Octagon 内核地址/令牌、限额与超时；移除对 `backend.config` 的 import。
- [ ] 保留 `display_only` 语义与 `BodyLimits` 中间件，错误格式统一为 Studio API 契约。

### 5.2 存储与数据迁移

- [ ] Studio 自有 SQLite（建议默认 `<data_path>/skill_eval.db` 或 Studio 专属路径）+ WAL + 短事务 + `busy_timeout`；与 Octagon `octagon.db` 完全物理隔离，禁止任何直连。
- [ ] 文件存储沿用 `<data_path>/skill-eval/{blobs,manifests,previews}`；资产快照 `snapshot_hash` 在 Studio 内生成并作为 `RunSpec.assets[].snapshot_hash` 输出。
- [ ] 历史数据迁移脚本：从旧 `octagon.db` 中导出全部 `skill_eval_*` 表与 blob/manifest（保持外键顺序/触发器/列），导入 Studio DB 后校验行数、hash、immutable 触发器；保留只读备份。
- [ ] 主仓移除 `backend/db.py` 的 `skill_eval.schema.migrate` 调用与 `skill_eval` 路由注册（拆分完成阶段），旧表不删除以保兼容。

### 5.3 去除对主仓内部模块的依赖

- [ ] `capture.py`：将 `backend.wire.policy` / `backend.wire.redaction` 替换为 Studio 自有的策略/脱敏实现（或独立共享包），并改用标准 `EvidenceBundle.evidence.wire_summary`（`coverage: full|partial|none`）。
- [ ] `worker.py` / `recovery.py`：移除 `backend.wire.redaction` 直接依赖；事件模型不再绑定主仓 `Capture` 内部字段。
- [ ] `previews.py`：替换 `backend.artifact_preview` 为 Studio 自己的受限预览器/独立渲染服务。
- [ ] `bridge.py`：移除 `backend.cost.estimate`，成本直接取 `EvidenceBundle.cost`（保留 `settling/partial` 语义，不写偏小假数）；Experiment Matrix 对接改为 HTTP API/标准契约，不再跨仓直接读 SQLite。
- [ ] `capabilities.py`：移除 `backend.config`，改为 Studio 配置 + Blade Hub/Octagon 能力发现；`runtime.py` 不再由 Studio 直接持有 Blade SDK 凭据。
- [ ] 将 AST 边界守护测试移植到 Studio CI（禁止 `skill_studio/**` 导入 Octagon 内部模块，所有跨仓调用仅走 HTTP 契约）。

### 5.4 执行链路改造：从 Blade SDK 直连改为 Octagon 三契约 HTTP

- [ ] 新增 Octagon HTTP 客户端（`octagon_client`）：
  - `POST /v1/runs`（当前 Python 实现实际挂在 `/api/v1/...`，对接时需统一路由前缀/版本协商）：提交 `RunSpec`：
    - `schema_version: "octagon-run-spec-v1"`
    - `run_id` / `target`（`agent`, `model`, `policy_mode: eval_unrestricted|prod_sandbox`）
    - `env_ref`（场景/任务引用）
    - `assets[]`（`kind: skill|solution|plugin|miniapp`, `source: blade-hub`, `asset_id`, `snapshot_hash`）
    - `budget`（timeout/max_cost/repeats）
    - `metadata.caller/trigger`（Studio / blade-hub CI）
  - 轮询/订阅 `GET /api/v1/attempts/{attempt_id}/evidence`，读取 `EvidenceBundle`（`provenance` 四锚、ATIF URI、`artifacts_dir`、`wire_summary`、`cost`、`failure_kind`）。
  - `GET /api/v1/attempts/{attempt_id}/verdict` 读取只读 `Verdict`（`pass|warn|block|infra_error`、`hard_gates`、`soft_findings`、`requested_changes`、`diff_vs_baseline`）。
  - `POST /v1/verdicts/{verdict_id}/replay` 支持重跑（可选）。
- [ ] `runtime.py` 改为 Octagon 执行适配器：`create_run` 生成 RunSpec，`chat/stop/history` 映射为运行/消息/控制接口；取消 `agent` 仅 `blade-agent` 的 CHECK 限制，支持 7 家 Agent。
- [ ] `worker.py`：`skill_upload/input_upload/chat/collect` 改为提交/轮询/读取 EvidenceBundle；`failure_kind == "infra"` 进入自动重试或 `infra_error` 状态，不进入能力失败统计与硬门禁误杀。
- [ ] `artifacts.py`：从 `EvidenceBundle.evidence.artifacts_dir/artifacts_manifest_hash` 冻结产物；事件/步骤从 `atif_uri`（ATIF-v1.7）读取，而不是解析 Blade 原始 socket 事件。
- [ ] `bridge.py::build_skill_run_telemetry`：token/cost/token_curve/atif_summary 改为投影 `EvidenceBundle + Verdict`，保留原有响应字段兼容 Studio 前端。
- [ ] 修订 `skill_eval_runs` 状态机与字段：新增或映射 `attempt_id`、`verdict_id`、`failure_kind`、`evidence_bundle_ref`；`resolved_model/model_integrity` 取 provenance；`source_release_*` 保持 Studio 资产版本锚点。
- [ ] 审计与幂等：以 `request_id`/`Idempotency-Key` 关联 `RunSpec.metadata`；同一 snapshot/repeat 使用确定性 `run_id` 或外部映射表防重复扣费。

### 5.5 对接 `blade-hub`（`skill / solution / plugin / miniapp`）

- [ ] 资产模型扩展（Studio 自有表，不改主仓）：记录 `asset_kind`（`skill|solution|plugin|miniapp`）、`blade_hub_asset_id`、`source_revision`、`snapshot_hash`、`visibility/status`、外部同步时间；导入/发布时与 `blade-hub` 资产 ID 建立不可变映射。
- [ ] `blade-hub` 适配器 API：
  - 拉取资产/版本（按 `asset_id`/`kind`/`revision`）并生成 Studio 不可变 snapshot；
  - 推送认证结果/发布版本/snapshot 元数据；
  - 鉴权：服务间 token/签名（不把 `BLADE_API_KEY` 暴露给被测 skill）、`caller`/`trigger` 透传到 `RunSpec.metadata`；
  - 资产类别差异：`solution/plugin/miniapp` 在包校验、运行入口、快照导出/安装说明、验收脚本上做 kind-aware 扩展。
- [ ] 新增 **Skill Passport** 产出（只读、版本化 JSON/Markdown）：
  - 资产身份：`asset_kind`、`asset_id`、`snapshot_hash`、版本/来源；
  - 评测矩阵：Agent/模型/环境/重复次数、`RunSpec` 哈希；
  - 能力与门禁：`Verdict` 四态、`hard_gates` L1/L2、`soft_findings` L3、`probe_certified`；
  - 证据与成本：`attempt_id`、`evidence_bundle` 引用（provenance 四锚、ATIF 路径/hash、wire coverage）、真实/结算中成本；
  - 行为 Diff：相对 baseline 的 `diff_vs_baseline`、`requested_changes`、token/时延曲线摘要；
  - 签名/过期时间/生成器版本，便于 `blade-hub` 与发版门禁只读消费。
- [ ] `blade-hub` 发版门禁接口：按 `asset_id + snapshot_hash` 查询最新 Passport/Verdict；`block`/`infra_error` 语义区分；允许影子模式与历史回放链接。
- [ ] API 兼容层：保留现有 `/api/skill-eval/*` 路由供旧 UI 过渡，内部改为 Studio service；新增 Studio 版本化路由（如 `/v1/assets`、`/v1/snapshots`、`/v1/runs`、`/v1/passports`）并写 OpenAPI 契约测试。
- [ ] 安全与限额：沿用路径安全（`safe_path`）、ZIP 炸弹限额、BodyLimits、脱敏、scope 隔离、display_only；blade-hub token 仅存服务端环境变量/密钥管理；日志不含密钥。

### 5.6 验收清单

- [ ] Studio 独立部署：无 `octagon.db` 也可启动；独立 SQLite 与主库零锁竞争（可复用 T1.3 锁测试）。
- [ ] 旧数据迁移幂等：旧库导入后 snapshots/releases/runs/events/artifacts/comparisons 数量与 hash 一致，不可变触发器仍生效。
- [ ] 模型/Agent 扩展：至少 7 家 Agent 通过 `RunSpec` 可配置；schema CHECK 与 capabilities 不再写死 `blade-agent`。
- [ ] 契约测试：Studio 仅通过 `RunSpec/EvidenceBundle/Verdict` HTTP 调用 Octagon，Go/Python 内核均可对接；`infra_error` 不误判 `block`。
- [ ] blade-hub 端到端：`skill/solution/plugin/miniapp` 各至少 1 个资产完成 导入→快照→RunSpec 评测→Evidence/Verdict→Skill Passport→发版门禁查询。
- [ ] 架构守护：Studio CI 中 AST 测试禁止 import Octagon 内部实现；Octagon 主仓不再新增 `skill_eval` 运行时耦合。
- [ ] 清理主仓：Skill Eval 路由/worker/`skill_eval_*` 新表迁移从主仓下线，仅保留必要历史兼容读取或归档说明。
