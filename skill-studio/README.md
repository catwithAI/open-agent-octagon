# octagon-skill-studio

面向 `blade-hub`（`skill / solution / plugin / miniapp`）的独立 Skill 评估、对比压测与认证（SkillPassport）发行服务骨架（T3.3）。

## 定位与边界

- **承接拆分来源**：从 `open-agent-octagon/backend/skill_eval/` 逐步拆出（盘点见 [`docs/extracted-skill-eval.md`](docs/extracted-skill-eval.md)）；
- **独立部署**：自有进程 + 独立 SQLite（默认 `skill_studio.db`，WAL + 短事务 + 不可变触发器），与 Octagon `octagon.db` 完全物理隔离；
- **零源码耦合**：`skill_studio/` 不 import `open-agent-octagon` 任何源码，运行期仅依赖 `fastapi / pydantic / httpx / sqlite3`（及标准库）；
- **统一走 HTTP 契约**：只通过 `POST /api/v1/runs`、`GET /api/v1/attempts/{id}/evidence`、`GET /api/v1/attempts/{id}/verdict` 调用任意兼容 Octagon 内核（Python / Go 均可），支持全部 7 家 Agent 与多模型矩阵：
  `blade-agent`、`claude-code`、`codex`、`dsh`、`kimi-code`、`opencode`、`mimo-code`。

## 架构

```text
 ┌────────────────────────────┐
 │ blade-hub / CI / 发版门禁   │
 └─────────────┬──────────────┘
               │ FastAPI /v1（资产、快照、对比压测、SkillPassport）
 ┌─────────────▼──────────────────────────────────────────────┐
 │ octagon-skill-studio（独立进程）                             │
 │                                                            │
 │  app.py            FastAPI 路由 + 对比压测编排              │
 │  db.py             独立 SQLite（skill_studio.db）           │
 │    ├─ assets            资产（4 种 kind + blade-hub 映射）   │
 │    ├─ snapshots         不可变内容寻址快照（SHA-256）        │
 │    ├─ benchmarks        对照 vs 实验成对压测记录             │
 │    └─ passports         不可变认证记录（SkillPassport）      │
 │  octagon_client.py 三契约 Pydantic 模型 + HTTP 客户端        │
 │  passport.py       净增益 / 兼容矩阵 / 成本 / 失效边界       │
 └─────────────┬──────────────────────────────────────────────┘
               │ HTTP JSON（RunSpec → EvidenceBundle → Verdict）
 ┌─────────────▼──────────────────────────────────────────────┐
 │ 任意兼容 Octagon 内核（open-agent-octagon / -go）            │
 └────────────────────────────────────────────────────────────┘
```

### 核心模块

| 文件 | 职责 |
|---|---|
| `skill_studio/db.py` | 独立 SQLite：资产 upsert（`skill/solution/plugin/miniapp`）、内容寻址快照（规范化 JSON SHA-256，`expected_hash` 校验，UPDATE/DELETE 触发器拒绝）、压测记录、Passport 认证记录（不可变触发器） |
| `skill_studio/octagon_client.py` | `RunSpec / EvidenceBundle / Verdict` v1 独立模型（`extra="forbid"`）+ `OctagonClient`（`create_run`、`get_evidence`、`get_verdict`、`collect_attempt` 轮询重试、Bearer Token、`Idempotency-Key`） |
| `skill_studio/passport.py` | 对比“无 Skill 对照组 Verdict vs 加载 Skill 实验组 Verdict”，计算净增益、多模型兼容矩阵、成本/耗时增量与已知失效边界，生成 `blade-hub-skill-passport-v1` JSON（含 hash 与可选 HMAC-SHA256 签名） |
| `skill_studio/app.py` | FastAPI 应用工厂 `create_app`、统一错误格式 `{"error":{"code","message"}}`、资产快照注册、矩阵压测执行、Passport 生成与查询 |
| `tests/test_studio.py` | 独立 SQLite / 契约客户端 / Passport 计算 / mock Octagon HTTP 契约端到端 / AST 依赖边界守护测试 |

## 启动

依赖已存在于 `open-agent-octagon/.venv`（含 `fastapi / pydantic / httpx / uvicorn`），直接以 factory 模式启动：

```bash
cd /Users/thoma/self_codes/octagon-skill-studio
PYTHONPATH=. /Users/thoma/self_codes/open-agent-octagon/.venv/bin/uvicorn \
  skill_studio.app:create_app --factory --host 127.0.0.1 --port 8090
```

或作为独立包安装后启动：

```bash
pip install -e ".[server]"
SKILL_STUDIO_DB_PATH=./skill_studio.db \
OCTAGON_BASE_URL=http://127.0.0.1:8100 \
uvicorn skill_studio.app:create_app --factory --host 0.0.0.0 --port 8090
```

启动后：`GET http://127.0.0.1:8090/healthz`、OpenAPI 文档 `http://127.0.0.1:8090/docs`。

### 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SKILL_STUDIO_DB_PATH` | `skill_studio.db` | Studio 独立 SQLite 路径（不指向 `octagon.db`） |
| `OCTAGON_BASE_URL` | `http://127.0.0.1:8100` | Octagon 内核根地址（可带或不带 `/api` 后缀） |
| `OCTAGON_TOKEN` / `OCTAGON_API_TOKEN` | 空 | 调用 Octagon 的 Bearer Token（仅服务端持有） |
| `OCTAGON_HTTP_TIMEOUT_SECONDS` | `30` | 单次 HTTP 请求超时 |
| `OCTAGON_WAIT_TIMEOUT_SECONDS` | `30` | 轮询等待 Evidence/Verdict 就绪的超时 |
| `OCTAGON_POLL_INTERVAL_SECONDS` | `0.1` | 轮询间隔 |
| `SKILL_STUDIO_PASSPORT_TTL_DAYS` | `90` | SkillPassport 默认有效期 |
| `SKILL_STUDIO_PASSPORT_SECRET` | 空 | 设置后对 Passport 做 HMAC-SHA256 签名 |
| `SKILL_STUDIO_PASSPORT_KEY_ID` | `default` | 签名 key 标识 |

## HTTP API

统一前缀 `/v1`；错误统一返回 `{"error": {"code": "...", "message": "..."}}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | 健康检查 |
| `GET` | `/v1/capabilities` | 支持的 7 家 Agent、4 种资产类别、契约/Passport 版本 |
| `POST` | `/v1/assets` | 注册/更新 blade-hub 资产（`kind: skill\|solution\|plugin\|miniapp`） |
| `GET` | `/v1/assets?kind=` | 列出资产 |
| `GET` | `/v1/assets/{studio_asset_id}` | 资产详情（含快照列表） |
| `POST` | `/v1/assets/{studio_asset_id}/snapshots` | 注册不可变内容寻址快照（返回 `snapshot_hash`） |
| `GET` | `/v1/assets/{studio_asset_id}/snapshots` | 列出资产快照 |
| `GET` | `/v1/snapshots/{snapshot_hash}` | 查询快照内容 |
| `POST` | `/v1/benchmarks` | 发起对比压测：对每个 `agent × model` 目标分别跑对照组（`assets=[]`）与实验组（携带快照），实验组 Verdict 带 `baseline_attempt_id` 拉取 |
| `GET` | `/v1/benchmarks/{benchmark_id}` | 压测详情（含成对 EvidenceBundle / Verdict） |
| `GET` | `/v1/benchmarks?asset_id=&snapshot_hash=&status=` | 压测列表 |
| `POST` | `/v1/passports` | 由已完成 benchmark 生成并固化 SkillPassport（同一 benchmark 幂等） |
| `GET` | `/v1/passports/{passport_id}` | 查询 Passport |
| `GET` | `/v1/passports/latest?asset_id=&snapshot_hash=&kind=` | 发版门禁：按 blade-hub 资产 ID + 快照 hash 查询最新 Passport（也支持 `studio_asset_id`） |
| `GET` | `/v1/passports?asset_id=&studio_asset_id=&snapshot_hash=&kind=` | 列出 Passport |

### 调用示例

```bash
BASE=http://127.0.0.1:8090

# 1. 注册资产（kind: skill | solution | plugin | miniapp）
ASSET=$(curl -s -X POST $BASE/v1/assets -H 'content-type: application/json' -d '{
  "kind": "skill",
  "asset_id": "finance-amortization",
  "name": "Finance Amortization",
  "source": "blade-hub",
  "source_revision": "rev-20261218"
}')
ASSET_PK=$(echo "$ASSET" | python -c 'import sys,json; print(json.load(sys.stdin)["id"])')

# 2. 注册不可变快照（内容规范化后 SHA-256 寻址）
SNAP=$(curl -s -X POST $BASE/v1/assets/$ASSET_PK/snapshots -H 'content-type: application/json' -d '{
  "content": {
    "files": [{"path": "SKILL.md", "content": "# Finance Amortization"}],
    "entrypoint": "scripts/run.py"
  }
}')
SNAP_HASH=$(echo "$SNAP" | python -c 'import sys,json; print(json.load(sys.stdin)["snapshot_hash"])')

# 3. 发起 7 家 Agent × 多模型对比压测（对照组自动为 assets=[]）
BENCH=$(curl -s -X POST $BASE/v1/benchmarks -H 'content-type: application/json' -d "{
  \"asset_id\": \"$ASSET_PK\",
  \"snapshot_hash\": \"$SNAP_HASH\",
  \"targets\": [
    {\"agent\": \"blade-agent\", \"model\": \"qianwen/qwen3.8-max\"},
    {\"agent\": \"claude-code\", \"model\": \"claude-opus-4.6\"},
    {\"agent\": \"codex\", \"model\": \"gpt-5.2-codex\"},
    {\"agent\": \"dsh\", \"model\": \"deepseek-v4.1\"},
    {\"agent\": \"kimi-code\", \"model\": \"kimi-k2.5\"},
    {\"agent\": \"opencode\", \"model\": \"gemini-3.1-pro\"},
    {\"agent\": \"mimo-code\", \"model\": \"mimo-v3\"}
  ],
  \"env_ref\": {\"name\": \"example-coding\", \"version\": \"v1\", \"task_ids\": [\"sum_of_squares\"]},
  \"budget\": {\"timeout_seconds\": 900, \"max_cost_usd\": 2.0, \"repeats\": 1},
  \"metadata\": {\"caller\": \"blade-hub-ci\", \"trigger\": \"pr#142\"}
}")
BENCH_ID=$(echo "$BENCH" | python -c 'import sys,json; print(json.load(sys.stdin)["benchmark_id"])')

# 4. 生成 SkillPassport
PASSPORT=$(curl -s -X POST $BASE/v1/passports -H 'content-type: application/json' \
  -d "{\"benchmark_id\": \"$BENCH_ID\"}")

# 5. 发版门禁查询最新 Passport
curl -s "$BASE/v1/passports/latest?asset_id=finance-amortization&snapshot_hash=$SNAP_HASH&kind=skill"
```

## SkillPassport（`blade-hub-skill-passport-v1`）

只读、版本化 JSON，关键字段：

- `asset`：`kind / asset_id / snapshot_hash / source_revision / studio_asset_id`；
- `evaluation`：`benchmark_id / run_spec_hash / env_ref / budget / targets`；
- `summary`：`overall_decision`（`pass | warn | block | infra_error`）、`recommendation`、`gate_action`（`allow | allow_with_warnings | deny | retry`）、`certified / requires_ack / retryable`、`probe_certified`、`verdict_states`、`compatibility` 计数；
- `net_gain`：对照组 vs 实验组的通过率、决策分（`pass=1 / warn=0.5 / block=0`）、硬门禁通过率、恢复/回归门禁 ID、成本与耗时增量；
- `compatibility_matrix`：每个 `agent × model` 的兼容级别（`full | partial | none | unknown`）、对照/实验统计与逐次 attempt 映射；
- `cost`：`control_total_usd / treatment_total_usd / delta_usd / comparability(complete|partial|none)` 与 settling 计数；
- `capabilities_and_gates`：硬门禁（L1/L2）逐项通过率、`soft_findings`（L3）、`probe_certified`；
- `known_failure_boundaries`：硬门禁失败、软告警、回归、`infra_error`（含是否计入能力统计）；
- `behavior_diff`：`requested_changes`、`gate_regressions`、`recovered_gate_ids`、`diff_vs_baseline`；
- `evidence`：每条对照/实验记录的 `provenance` 四锚、`atif_uri`、`artifacts_manifest_hash`、`wire_summary.coverage`、`cost` 引用；
- `expires_at`、`passport_hash`（规范化 SHA-256）与可选 `signature`（`hmac-sha256`）。

语义约束：

- **`infra_error` 不计入能力失败**：只要 `Verdict.decision == "infra_error"` 或 `EvidenceBundle.failure_kind == "infra"`，该观测即归一为 `infra_error`，从净增益/兼容矩阵的能力统计中剔除，并记录在 `known_failure_boundaries`；全部观测不可比时 Passport 裁决为 `infra_error`（`gate_action=retry`），绝不误判为 `block`；
- **成本宁可标 settling 也不写偏小假数**：仅在双侧 `total_usd` 均已知时计算 `delta_usd`，否则标记 `comparability=partial|none` 与 settling 计数。

## 测试

```bash
cd /Users/thoma/self_codes/octagon-skill-studio
PYTHONPATH=. /Users/thoma/self_codes/open-agent-octagon/.venv/bin/pytest tests/test_studio.py -v
```

测试包含：

- AST 依赖边界守护：`skill_studio/` 仅允许标准库 + `fastapi / pydantic / httpx`，禁止 import `backend` / `open-agent-octagon`；
- 独立 SQLite：4 种资产类别、内容寻址快照去重/`expected_hash`/不可变触发器；
- `OctagonClient`：7 家 Agent + 多模型、契约往返、错误/非法响应/传输失败；
- `passport.py`：净增益、兼容矩阵、成本 settling、签名与篡改检测；
- mock Octagon HTTP 契约端到端：资产注册 → 快照 → 7 Agent 矩阵对比压测 → SkillPassport 生成/查询/发版门禁查询、失败边界、全 `infra_error` 场景与轮询重试。
