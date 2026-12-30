# Kernel 文档入口

对应代码目录：[`kernel/`](../../kernel/README.md) ｜ 返回 [全仓文档中心](../README.md)

## 核心文档

| 文档 | 说明 |
|---|---|
| [内核接口与极简控制台 (`frontend-and-api.md`)](./frontend-and-api.md) | `kernel/web` 极简中文控制台 4 视图与 `/api/v1/*`、`/api/runs/*`、Wire、Env Attempt Server 路由清单 |
| [Agent 接入说明 (`agents.md`)](./agents.md) | `blade-agent`、Claude Code、Codex、Kimi Code、opencode、MiMo Code、dsh 等 Adapter 协议与采集细节 |
| [环境与任务规范 (`environments.md`)](./environments.md) | 编写评测场景（`meta.yaml`、`core.py`、`scorer.py`、`tasks/`）的完整契约 |
| [场景前置依赖清单 (`env-prerequisites.md`)](./env-prerequisites.md) | 场景运行依赖分级（网络、外部服务、运行环境等） |
| [Wire 通信观测 (`wire-observability.md`)](./wire-observability.md) | Wire 采集档位（`off / metadata / parsed / full`）、写盘前脱敏边界与威胁模型 |
| [Wire 观测端到端演示 (`wire-observability-demo.md`)](./wire-observability-demo.md) | Wire 通信抓包与对比分析实操示例 |
| [对比分析方案 (`comparison.md`)](./comparison.md) | 同任务多模型/多运行器的思考过程、工具调用与产物差异分析方法 |
| [执行与评分解耦方案 (`execution-scoring-decoupling-design.md`)](./execution-scoring-decoupling-design.md) | 独立异步评分队列、执行槽释放与超时边界设计 |

## 相关跨服务文档与规格

- 整体架构与数据流：[`docs/architecture.md`](../architecture.md)
- 语言无关 v1 HTTP 契约一致性测试：[`kernel/tests/contract/README.md`](../../kernel/tests/contract/README.md)
- 设计规格目录：[`docs/specs/README.md`](../specs/README.md)（含沙盒镜像、存储回收、内核收敛与三契约规格）
