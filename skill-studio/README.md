# octagon-skill-studio

面向 **Skill 能力提升与多模型执行稳定性验证** 的独立调优工作台，通过标准 HTTP 契约对接 Octagon 执行与裁决内核（[`kernel/`](../kernel/README.md)）。

> 完整设计、任务清单与文档索引见 [`docs/skill-studio/`](../docs/skill-studio/README.md)（[设计文档](../docs/skill-studio/design.md) ｜ [实施任务](../docs/skill-studio/tasks.md) ｜ [交互概念原型](../docs/reports/261221-skill-studio-concept.html)）。

## 核心定位与目标

Skill Studio 的重点不是证明「不带 Skill 会怎样」，而是解决两个最核心的 Skill 工程问题：

1. **提升 Skill 能力**：在代表场景下检验 Skill 产物质量、L1/L2 硬门禁与 L3 软评分，快速定位未达预期的原因并持续迭代 `SKILL.md` 与辅助脚本；
2. **保证多模型执行稳定**：同一份不可变 Skill 快照搭配 **强模型 / 主力模型 / 弱（快）模型** 并设置多次重复（如 `repeats=3/5`），验证 Skill 在弱模型条件下能否稳定听话、按预期执行、不偶发翻车；改写 `v1 → v2 → v3` 后复测，确保弱模型拉齐且强模型零回归。

## 架构边界

- **独立部署**：自有进程 + 独立 SQLite（默认 `skill_studio.db`，WAL + 短事务 + 不可变触发器），与 Octagon `octagon.db` 完全物理隔离；
- **零源码耦合**：`skill_studio/` 不 import `kernel/` 任何源码，运行期仅依赖 `fastapi / pydantic / httpx / sqlite3`（及标准库）；
- **统一走 HTTP 契约**：仅通过 `POST /api/v1/runs`、`GET /api/v1/attempts/{id}/evidence`、`GET /api/v1/attempts/{id}/verdict` 与任意兼容 Octagon v1 契约的内核交互，支持全部 7 家 Agent 与多模型矩阵：`blade-agent`、`claude-code`、`codex`、`dsh`、`kimi-code`、`opencode`、`mimo-code`；
- **不重造轮子**：单次执行的完整 ATIF 轨迹、工具调用、Token 统计、Wire 抓包与 Office/PPTX 产物渲染预览完全复用 `kernel/web`，Studio 提供按次一键跳转链接；
- **面向未来扩展**：数据模型保留 `kind`（`skill | solution | plugin | miniapp`）、`asset_id`、`snapshot_hash` 与只读 `SkillPassport` 契约，当前不强依赖 `blade-hub`，后续可即插即用对接资产市场或 CI 门禁。

## 闭环架构

```text
 ┌───────────────────────────────────────────────────────────────┐
 │ octagon-skill-studio（独立进程 :8090 · 独立 skill_studio.db）  │
 │                                                               │
 │  ① 资产与不可变快照   SHA-256 内容寻址 · v1 → v2 → v3 演进链   │
 │  ② 多模型稳定性编排   强/中/弱模型 × repeats 并发压测与复测     │
 │  ③ 稳定性矩阵与诊断   按模型汇总通过率/失败门禁/修改建议        │
 │  ④ 兼容稳定性证书     SkillPassport（标注最低稳定可用模型）     │
 └──────────────┬────────────────────────────────▲───────────────┘
                │ 1. POST /api/v1/runs (RunSpec) │ 2. GET /v1/snapshots/{sha256}
                │ 3. GET /api/v1/attempts/{id}/{evidence,verdict}
 ┌──────────────▼────────────────────────────────┴───────────────┐
 │ Octagon Kernel（kernel/）                                      │
 │  · 按 snapshot_hash 拉取 Skill 文件并动态挂载进 Agent 会话      │
 │  · 独立会话执行代表场景 → 输出 EvidenceBundle + Verdict        │
 │  · kernel/web 提供单次运行的完整轨迹、Wire 抓包与产物预览       │
 └───────────────────────────────────────────────────────────────┘
```

### 核心模块（当前代码结构）

| 文件 | 职责 |
|---|---|
| `skill_studio/db.py` | 独立 SQLite：资产注册（`skill/solution/plugin/miniapp`）、内容寻址不可变快照（规范化 JSON SHA-256，`expected_hash` 校验，UPDATE/DELETE 触发器拒绝）、评测记录、只读认证记录（`SkillPassport`） |
| `skill_studio/octagon_client.py` | `RunSpec / EvidenceBundle / Verdict` v1 独立模型（`extra="forbid"`）+ `OctagonClient`（`create_run`、`get_evidence`、`get_verdict`、`collect_attempt`、Bearer Token、`Idempotency-Key`） |
| `skill_studio/passport.py` | 汇总多 Agent × 多模型兼容性矩阵、通过率、硬门禁统计、成本/耗时与已知失效边界，生成 `blade-hub-skill-passport-v1` 只读证书（含 SHA-256 hash 与可选 HMAC-SHA256 签名） |
| `skill_studio/app.py` | FastAPI 应用工厂 `create_app`、统一错误格式 `{"error":{"code","message"}}`、资产快照注册、矩阵评测编排、证书生成与查询 |
| `tests/test_studio.py` | 独立 SQLite / 契约客户端 / 证书计算 / mock Octagon HTTP 契约端到端 / AST 依赖边界守护测试 |

> 注：完整架构设计、异步多模型稳定性压测、版本纵向对比 `v1 → v2`、失败模型快速复测、极简 Web 工作台及 `kernel/` 动态挂载 `RunSpec.assets` 见 [`docs/skill-studio/design.md`](../docs/skill-studio/design.md)。

## 启动

推荐使用 `uv` 在 `skill-studio/` 目录下以 factory 模式启动：

> `octagon-contracts` 是本仓库 `/contracts` 下的**本地工作区包**（`pyproject.toml`
> 里 `[tool.uv.sources] octagon-contracts = { path = "../contracts" }`），**不在 PyPI 上**。
> 一律用 `uv sync` / `uv run` 在 `skill-studio/` 内安装运行；**不要用裸 `pip install .`**
> —— pip 不认 `[tool.uv.sources]`，会去 PyPI 找同名包（安装失败或依赖混淆）。
> 必须用 pip 生态时请显式带上本地契约包：`pip install -e ../contracts -e .`
> （或 `uv pip install -e ../contracts -e .`）。

```bash
cd skill-studio
uv sync --extra server
SKILL_STUDIO_DB_PATH=./skill_studio.db \
OCTAGON_BASE_URL=http://127.0.0.1:8100 \
uv run uvicorn skill_studio.app:create_app --factory --host 127.0.0.1 --port 8090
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
| `SKILL_STUDIO_PASSPORT_TTL_DAYS` | `90` | 兼容稳定性证书默认有效期 |
| `SKILL_STUDIO_PASSPORT_SECRET` | 空 | 设置后对证书做 HMAC-SHA256 签名 |
| `SKILL_STUDIO_PASSPORT_KEY_ID` | `default` | 签名 key 标识 |

## HTTP API（当前已实现 `/v1` 接口）

统一前缀 `/v1`；错误统一返回 `{"error": {"code": "...", "message": "..."}}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | 健康检查 |
| `GET` | `/v1/capabilities` | 支持的 7 家 Agent、4 种资产类别、契约/证书版本 |
| `POST` | `/v1/assets` | 注册/更新资产（`kind: skill\|solution\|plugin\|miniapp`） |
| `GET` | `/v1/assets?kind=` | 列出资产 |
| `GET` | `/v1/assets/{studio_asset_id}` | 资产详情（含快照列表） |
| `POST` | `/v1/assets/{studio_asset_id}/snapshots` | 注册不可变内容寻址快照（返回 `snapshot_hash`） |
| `GET` | `/v1/assets/{studio_asset_id}/snapshots` | 列出资产快照 |
| `GET` | `/v1/snapshots/{snapshot_hash}` | 查询快照内容（供 `kernel/` 按哈希回拉挂载） |
| `POST` | `/v1/benchmarks` | 发起多 Agent × 多模型评测 |
| `GET` | `/v1/benchmarks/{benchmark_id}` | 评测详情（含 EvidenceBundle / Verdict） |
| `GET` | `/v1/benchmarks?asset_id=&snapshot_hash=&status=` | 评测列表 |
| `POST` | `/v1/passports` | 由已完成评测生成并固化兼容性与稳定性证书（同一 benchmark 幂等） |
| `GET` | `/v1/passports/{passport_id}` | 查询证书 |
| `GET` | `/v1/passports/latest?asset_id=&snapshot_hash=&kind=` | 按资产 ID + 快照 hash 查询最新证书（也支持 `studio_asset_id`） |
| `GET` | `/v1/passports?asset_id=&studio_asset_id=&snapshot_hash=&kind=` | 列出证书 |

## SkillPassport（兼容性与稳定性证书）

只读、版本化 JSON（`blade-hub-skill-passport-v1`），核心语义：

- **回答核心问题**：这份不可变 Skill 快照在哪些模型上「稳定可用（`full`）」、哪些模型「偶发不稳定（`partial`）」、哪些模型「不可用（`none`）」，以及已知的失败门禁与失效边界是什么；
- **`infra_error` 不计入能力失败**：只要 `Verdict.decision == "infra_error"` 或 `EvidenceBundle.failure_kind == "infra"`，该次观测即从能力与稳定性统计中剔除，绝不把网络/底座故障误判为 Skill 能力缺陷；
- **成本如实记录**：成本未结算完成时保留 `settling` 状态，不写入偏小假数；
- **防篡改可校验**：包含规范化内容 `passport_hash`（SHA-256）、有效期 `expires_at` 与可选 HMAC-SHA256 签名。

## 测试

```bash
cd skill-studio
uv sync --extra dev
uv run pytest tests/test_studio.py -v
```
