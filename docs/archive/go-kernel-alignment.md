> **⚠️ 历史归档文档**：`octagon-go` 已在 PR #61 中从 Monorepo 移除，本文仅保留作跨语言契约对齐历史记录；现行 v1 契约见 [`docs/contracts/`](../contracts/README.md)。返回 [归档索引](./README.md)。

# Go 内核契约对齐记录（T2.2）

> 日期：2026-12-18  
> 对应仓库：`/Users/thoma/self_codes/open-agent-octagon-go`  
> 对应规范：`open-agent-octagon/docs/specs/261218-platform-split-and-contracts/design.md`、`tasks.md`（T2.2）  
> Python 契约基线：`open-agent-octagon/backend/contracts.py`

## 1. 契约对齐状态

| 契约 | Schema 版本 | Go 类型 | 对齐状态 |
|---|---|---|---|
| RunSpec | `octagon-run-spec-v1` | `internal/contracts.RunSpec` | 已完成：字段、默认值、必填校验、未知字段拒绝、枚举与 Budget 约束与 Pydantic 模型一致 |
| EvidenceBundle | `octagon-evidence-bundle-v1` | `internal/contracts.EvidenceBundle` | 已完成：`provenance` 全量锚字段、`wire_summary.coverage`、`cost`、`failure_kind` 可空字段与 JSON null 对齐 |
| Verdict | `octagon-verdict-v1` | `internal/contracts.Verdict` | 已完成：四态 `decision`（含 `infra_error`）、`hard_gates` / `soft_findings` / `requested_changes` / `diff_vs_baseline` / `replay_cmd` 对齐 |

实现要点：

- `internal/contracts/contracts.go`：定义三张契约的 Go struct、schema 常量与校验函数（`ParseRunSpec`、`ValidateEvidenceBundle`、`ValidateVerdict`）。
- `ProvenanceSnapshot` 输入兼容 Python 列名别名 `task_content_hash` / `agent_name`，输出固定使用契约字段名 `task_hash` / `agent`。
- 所有可选字段使用指针类型，序列化为显式 JSON `null`；所有列表字段保证输出 `[]` 而非 `null`。
- `internal/api/server.go` 已注册并接通：
  - `POST /api/v1/runs`：严格校验 `RunSpec`，用 `fake` adapter 执行，落盘 `trajectory.atif.json` / `workspace_frozen` / 事件 segment，并写入 SQLite `tasks` / `runs` / `attempts`，返回 `{run_id, attempt_ids, status}`（HTTP 201）。
  - `GET /api/v1/attempts/{attempt_id}/evidence`：返回只读 `octagon-evidence-bundle-v1`；不存在返回 404。
  - `GET /api/v1/attempts/{attempt_id}/verdict`：返回只读 `octagon-verdict-v1`；不存在返回 404；支持可选 `?baseline_attempt_id=...`；`failure_kind=infra` 或 infra status 会判定为 `infra_error`，不会被误判为 `block`。
- `internal/repository/contracts.go`：新增跨 schema 的持久化与动态列读取（兼容精简旧库与 Python 全量 schema），并支持首次启动自动初始化最小 schema（`OpenOrCreate`）。

## 2. 验证结果

```bash
# 全部 Go 单测
go test ./...
# ok  github.com/catwithAI/open-agent-octagon-go/internal/contracts
# ok  github.com/catwithAI/open-agent-octagon-go/internal/api
# ok  （其余既有包全部通过）

# 构建并启动
go build -o ./bin/octagon-api ./cmd/octagon-api
OCTAGON_GO_LISTEN=127.0.0.1:8100 OCTAGON_DATA_PATH=./data ./bin/octagon-api
curl -s http://127.0.0.1:8100/healthz
```

冒烟验证（真实进程）：

- `GET /healthz` 返回 200。
- `POST /api/v1/runs` 使用 `fake` adapter 返回 201：
  ```json
  {"attempt_ids":["att_run_smoke_1_01"],"run_id":"run_smoke_1","status":"completed"}
  ```
- `GET /api/v1/attempts/att_run_smoke_1_01/evidence` 与 `GET /api/v1/attempts/att_run_smoke_1_01/verdict` 均通过严格契约校验（无未知字段，`decision=pass`）。

新增测试文件：

- `internal/contracts/contracts_test.go`：三契约 round-trip、默认值、非法枚举/缺必填/未知字段/约束拦截、provenance 别名兼容。
- `internal/api/contracts_test.go`：`POST /api/v1/runs` 端到端、严格响应解析、404、只读幂等、`infra_error` 不误判 `block`、旧数据降级投影、硬门禁 `block` 裁决。

## 3. 启动方式

```bash
cd /Users/thoma/self_codes/open-agent-octagon-go
go test ./...
go build ./cmd/octagon-api
OCTAGON_GO_LISTEN=127.0.0.1:8100 OCTAGON_DATA_PATH=./data go run ./cmd/octagon-api
```

可用环境变量（`internal/config/config.go`）：

- `OCTAGON_GO_LISTEN`：监听地址，默认 `:8100`。
- `OCTAGON_DATA_PATH`：数据目录，默认 `./data`；数据库位于 `<data>/octagon.db`，attempt 产物位于 `<data>/attempts/<attempt_id>/`。
- 其余并发、队列、事件 segment 上限与优雅退出参数保持既有默认值。

注意：`OCTAGON_DATA_PATH` 下的 `octagon.db` 若不存在会自动创建最小兼容 schema；已存在的数据库只读/写入现有列，不做 schema migration。

## 4. 与 Python 内核的功能边界对照

| 能力域 | Python 内核（open-agent-octagon） | Go 内核（open-agent-octagon-go） |
|---|---|---|
| 三契约模型 | `backend/contracts.py` 基线定义 | `internal/contracts/contracts.go` 字段/枚举/schema_version 对齐 |
| `/api/v1` 契约 API | FastAPI 投影层（T1.1） | 原生 `net/http` 路由：runs / evidence / verdict |
| 执行采集内核 | 多 Agent + Docker 沙盒 + Wire 抓包 + ATIF-v1.7 | 当前接入 `fake` adapter；产物落盘 ATIF 占位与事件 segment，保留后续按需接入 CLI Adapter 的边界 |
| 裁决与评分 | `open-octagon-evals` / `backend/verdict.py` 只读投影 | 仅按 EvidenceBundle 规则投影 `octagon-verdict-v1`；不参与打分，不改写权威分数 |
| SQLite 持久化 | 全量业务 schema 与历史迁移兼容 | 仅兼容读取既有列并写入 runs/attempts/tasks 必要列；不执行生产数据迁移 |
| `skill_eval/` | 独立演进为 Skill Studio，走 HTTP 契约调用内核 | **不迁入** |
| `rubric_evolution/` | 已冻结并剥离运行时钩子 | **不迁入** |
| 横评前端 / 实验分析 / 多轮返工编排 | 保留在主仓业务层 | **不迁入**：Go 侧定位为轻量高并发执行与采集内核 |

后续灰度路径：先以 `fake` 完成语言无关契约测试（T2.1），再按需接入真实 CLI Adapter 与 `open-octagon-evals` 评分调用；Go 内核绝不复制主仓的业务编排、前端或冻结模块。
