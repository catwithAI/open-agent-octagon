# App Audit（软件工厂制品生产可用度评测）文档

对应独立子服务目录：[`app-audit/`](../../app-audit/README.md)（Python 包名 `octagon-app-audit`，与 `skill-studio/`、`evals/`、`release-gate/` 并列，零耦合于 `kernel/backend`） ｜ 返回 [全仓文档中心](../README.md)

## 文档导航

- [**Web 控制台与看板概念原型 (`concept-console.html`)**](./concept-console.html)：零外链单文件可交互概念图（含以 `场景 + 模型 + 时间` 为唯一键的全部体检记录表、点击下钻的分数与带截图 Bug 清单详情页、对话链接一键自动解析控制台，支持深/浅色切换）。
- [**Layer 2 分布式执行节点设计 (`layer2-distributed-runner.md`)**](./layer2-distributed-runner.md)：参考 Towery 的 BYOA 接入方案，复用用户本机 `claude / codex / agy / opencode` + Playwright 组建 Leader（强模型规划与终审）+ 多快速视觉 Worker 并发深度试跑。
- [**设计方案与架构说明 (`design.md`)**](./design.md)：定位、为什么独立于 BA 与 `evals/`、三层黑盒测试框架、结构化问题归因、首批真实样本校准与演进路线。
- [**五维底线评分与定级标准 (`scoring-rubric.md`)**](./scoring-rubric.md)：默认 100 分扣分细则、P0/P1/P2 熔断红线（Grade `A / B / C / D / ERR`）、`octagon-verdict-v1` 映射与实测样板分。

## 快速使用

```bash
cd app-audit
uv sync --extra dev --extra server

# 运行单测与 Monorepo 边界校验
uv run pytest -q
cd ../kernel && uv run pytest tests/test_monorepo_boundaries.py -q

# 对任意活体 Web 制品执行黑盒体检（输出 JSON / Markdown / 离线 HTML / Verdict）
cd ../app-audit
uv run --with playwright app-audit run target.json --out ./audit-out

# 作为 CI 发布门禁（Grade A/B 返回 0，C/D 返回 2，设施不可达 ERR 返回 3）
uv run --with playwright app-audit run target.json --out ./audit-out --gate

# 启动独立 FastAPI 服务（默认 127.0.0.1:8040）
uv run app-audit serve --port 8040
```

## HTTP 接口一览

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 健康检查 |
| `POST /api/audits` | 提交 `AuditTarget`，执行探针并持久化返回 `AuditReport` |
| `GET /api/audits` | 查看历史体检列表（用于跨模型/跨模式横向对比） |
| `GET /api/audits/{audit_id}` | 获取完整 JSON 报告 |
| `GET /api/audits/{audit_id}/verdict` | 导出标准 `octagon-verdict-v1` 裁决 |
| `GET /api/audits/{audit_id}/report.md` | 获取 Markdown 成绩单与问题表 |
| `GET /api/audits/{audit_id}/report.html` | 获取零外链离线 HTML 体检报告 |
| `GET /api/audits/{audit_id}/bug-list.md` | 获取带可复现步骤与截图链接的 Markdown Bug 清单 |
| `GET /api/audits/{audit_id}/bug-list.html` | 获取内嵌 base64 步骤截图的独立单文件 HTML Bug 清单 |
