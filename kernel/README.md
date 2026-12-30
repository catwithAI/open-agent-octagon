# Octagon Kernel (`kernel/`)

OpenAgentOctagon Python 执行与采集内核（FastAPI 后端 `backend/` + 极简中文控制台 `web/` + 场景运行时 SDK `octagon/`）。

## 快速启动

```bash
cd kernel

# 首次配置（如需使用仓库自带示例场景，把 envs_path 指向 ../envs）
cp octagon.yaml.example octagon.yaml

# 启动后端 (:8100) + 极简中文控制台 (:5172)
./start.sh
./start.sh --no-frontend   # 仅启动 API
```

容器化启动（仅后端 API）：

```bash
cd kernel
docker compose up -d --build
```

构建上下文是**仓库根目录**（compose 里 `context: ..`）：镜像需要同时看到
`contracts/` 与 `kernel/`，`kernel/pyproject.toml` 的 `octagon-contracts =
{ path = "../contracts" }` 才能在镜像内解析。等价的手工构建：

```bash
# 在仓库根目录执行
docker build -f kernel/Dockerfile -t open-agent-octagon:latest .
```

## 核心接口与边界

- **v1 三契约主接口**：`POST /api/v1/runs`、`GET /api/v1/runs`、`GET /api/v1/runs/{run_id}`、`POST /api/v1/runs/{run_id}/stop`、`GET /api/v1/attempts/{attempt_id}/evidence`、`GET /api/v1/attempts/{attempt_id}/verdict`
- **基建与采集接口**：`/api/healthz`、`/api/envs*`、`/api/agents`、`/api/runs/*`（含 SSE 实时流、ATIF 轨迹、产物预览、Wire 抓包反代与 Env Attempt Server）
- **非内核历史路由已剥离**：`skill_eval`、`research_api`、`decision_fork`、`rubric_evolution`、`compare`/`attribute` 等非内核历史接口不再挂载，也没有恢复开关

## 极简中文控制台（`web/`）

基于 React + Vite + TypeScript，聚焦四个核心视图：
- **执行记录 (`/`)**：任务列表、状态筛选、运行中自动刷新
- **发起执行 (`/new`)**：基于 `RunSpec v1` 结构化配置场景/任务、可搜索模型下拉框、可选预算与折叠资产挂载、实时 JSON 预览
- **执行详情 (`/runs/:runId`)**：评分与结果 / 可读执行过程时间线 / 产物文件（含 Office 预览与 Blade 绝对路径产物同步）/ Wire 抓包，支持一键跳转至 Blade Agent 原会话，右上角支持明暗主题切换
- **评测场景 (`/envs`)**：只读场景目录、维度权重、前置依赖与一键跳转发起执行

## 运行测试

```bash
# 后端全量测试（含 Monorepo 边界守护）
cd kernel
uv sync --locked --extra dev --extra blade
uv run pytest -q

# 语言无关 v1 HTTP 契约一致性测试
uv run pytest tests/contract/test_v1_conformance.py -v

# 前端类型检查、单测与构建
cd kernel/web
npm ci
npx tsc -b && npm test && npm run build
```

## 契约与架构文档

- [Monorepo 总览](../README.md) ｜ [全仓文档中心](../docs/README.md)
- [Kernel 文档导航](../docs/kernel/README.md)
- [内核接口与极简控制台说明](../docs/kernel/frontend-and-api.md)
- [执行内核接口收敛与极简控制台设计](../docs/specs/261218-kernel-api-and-console/design.md)
- [平台拆分与契约演进清单](../docs/specs/261218-platform-split-and-contracts/tasks.md)
