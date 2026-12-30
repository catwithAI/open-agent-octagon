# Evals 文档入口

对应代码目录：[`evals/`](../../evals/README.md) ｜ 返回 [全仓文档中心](../README.md)

`evals/`（Python 包 `octagon-evals`）是 Agent Octagon 的独立评分与裁决服务，消费已完成采集的运行快照，执行维度级 deterministic / Agent-as-a-Judge / Human 评分与加权聚合。

## 核心文档

| 文档 | 说明 |
|---|---|
| [服务启动与使用说明 (`evals/README.md`)](../../evals/README.md) | 安装、启动 API / pi Judge / 控制台、执行评分与 Human 评审完整流程 |
| [开发约定与 MVP 边界 (`agent-guide.md`)](./agent-guide.md) | 仓库交付边界、MVP 硬约束、默认判断与延期项 |
| [架构与生命周期 (`architecture.md`)](./architecture.md) | 组件边界、对象层级、评分生命周期与任务状态 |
| [评分模型 (`scoring.md`)](./scoring.md) | 能力库、维度定义、输出格式、加权聚合与评分血统 |
| [集成契约 (`integration.md`)](./integration.md) | 与上游执行层的交付边界、`EvaluationInput` 与 Human/飞书接口原则 |
| [pi Agent-as-a-Judge 协议 (`pi-judge.md`)](./pi-judge.md) | `pi` CLI 安装认证、配置、HTTP `POST /judge` 输入输出协议与安全边界 |
| [设计决策记录 (`decisions.md`)](./decisions.md) | 已确认的设计决策与明确延期事项 |
| [背景与路线 (`context.md`)](./context.md) | 拆分背景、参考实现、接缝与落地路线 |
| [术语说明表 (`glossary.md`)](./glossary.md) | 评测讨论中的对象、证据、Rubric、Judge、Gold 与闭环统一术语 |

## 场景契约与初始规格

| 文档 | 说明 |
|---|---|
| [场景契约 v2 草案 (`scenario-spec.md`)](./scenario-spec.md) | 新建场景的目录、维度字段、扣分码、封顶、证据契约与探针认证要求 |
| [场景契约 v2 样例 (`scenarios/doc-tour-pl-memo/meta.yaml`)](./scenarios/doc-tour-pl-memo/meta.yaml) | 示例场景完整配置与私有 Rubric 样例 |
| [代表场景集差距评审 (`review-representative-envs.md`)](./review-representative-envs.md) | 11 个代表场景与场景契约 v2 的逐项差距与迁移分档 |
| [初始实现任务书 (`specs/init_spec/tasks.md`)](./specs/init_spec/tasks.md) | MVP 评分层实现任务与前端原型图说明（[`specs/init_spec/design/README.md`](./specs/init_spec/design/README.md)） |

## 相关文档与报告

- 跨服务通用评测原则：[`docs/scoring-principles.md`](../scoring-principles.md)
- Agent 评测与自进化阶段调研报告：[`docs/reports/261218-evals-stage-report.md`](../reports/261218-evals-stage-report.md)
