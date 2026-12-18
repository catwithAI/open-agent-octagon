# Octagon Kernel (`kernel/`)

OpenAgentOctagon Python 执行与采集内核（后端 FastAPI + 极简中文控制台 `web/` + 场景运行时 SDK `octagon/`）。

## 快速启动

```bash
cd kernel
./start.sh              # 启动后端 (:8100) + 前端 (:5172)
./start.sh --no-frontend
```

## 运行测试

```bash
# 后端全量测试（含 Monorepo 边界守护）
cd kernel
uv sync --locked --extra dev --extra blade
uv run pytest -q

# 前端类型检查与单测
cd kernel/web
npm ci
npx tsc -b && npm test && npm run build
```

## 契约与架构文档

- [Monorepo 总览](../README.md)
- [执行内核接口收敛与极简控制台设计](../docs/specs/261218-kernel-api-and-console/design.md)
- [平台拆分与契约演进清单](../docs/specs/261218-platform-split-and-contracts/tasks.md)
