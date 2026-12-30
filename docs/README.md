# OpenAgentOctagon 文档中心

本目录是整个 Monorepo 的统一文档中心。各子服务代码目录（`kernel/`、`contracts/`、`skill-studio/`、`evals/`、`release-gate/`、`app-audit/`）只保留面向开发者的快速启动 `README.md`，所有架构说明、设计方案、接口规范、场景契约与操作指南统一收拢在 `docs/` 下管理。

---

## 1. 跨服务总纲

| 文档 | 说明 |
|---|---|
| [架构与数据流 (`architecture.md`)](./architecture.md) | Monorepo 6 服务拓扑、零耦合边界、执行内核内部架构、Wire/安全/产物预览子系统与目录树 |
| [通用评测原则 (`scoring-principles.md`)](./scoring-principles.md) | 跨 `kernel/`、`evals/`、`app-audit/` 共同遵循的 5 条评测底线原则 |

---

## 2. 子服务文档入口

| 文档目录 | 对应代码目录 | 定位与核心内容 |
|---|---|---|
| [`docs/kernel/`](./kernel/README.md) | [`kernel/`](../kernel/README.md) | **执行与采集内核**：接口与极简中文控制台、Agent 接入、场景/任务契约、前置依赖、Wire 通信观测、对比分析与执行/评分解耦 |
| [`docs/contracts/`](./contracts/README.md) | [`contracts/`](../contracts/README.md) | **跨服务 v1 契约**：零依赖 `octagon-contracts` 模型（`RunSpec` / `EvidenceBundle` / `Verdict`）与 HTTP 消费指南 |
| [`docs/skill-studio/`](./skill-studio/README.md) | [`skill-studio/`](../skill-studio/README.md) | **Skill 评测与迭代工作台**：多模型 × 重复次数稳定性矩阵、`v1 → vN` 改写复测与 `SkillPassport` 设计/任务 |
| [`docs/evals/`](./evals/README.md) | [`evals/`](../evals/README.md) | **独立评分与裁决服务**：维度评分模型、pi Agent-as-a-Judge 协议、场景契约 v2 草案、术语表与集成边界 |
| [`docs/release-gate/`](./release-gate/README.md) | [`release-gate/`](../release-gate/README.md) | **CI/CD 发版门禁 CLI**：基于 `Verdict` 的红黄灯退出码、影子账本、审计放行与 Probe 探针认证规范 |
| [`docs/app-audit/`](./app-audit/README.md) | [`app-audit/`](../app-audit/README.md) | **活体 Web 制品生产可用度评测**：三层黑盒体检架构、五维底线评分标准与熔断定级规则 |

---

## 3. 设计规格、阶段报告与历史归档

| 目录 | 说明 |
|---|---|
| [`docs/specs/`](./specs/README.md) | 按日期编号的历史与现行架构规格书（含沙盒镜像、存储回收、内核收敛、平台拆分与三契约） |
| [`docs/reports/`](./reports/README.md) | 项目综合审计、战略演进报告、Evals 阶段调研报告与前端交互概念演示稿 |
| [`docs/archive/`](./archive/README.md) | 已下线或被替代的历史模块文档（`research_*`、`octagon-go`、`rubric_evolution`、`backend/skill_eval`、旧评测机快照） |

---

## 文档维护约定

1. **单一存放点**：子服务详细文档统一放入 `docs/<service>/`，不要在子服务目录下新建 `docs/`；子服务根目录仅保留面向开发者的 `README.md`（安装、启动、测试、环境变量与指向 `docs/<service>/` 的链接）。
2. **契约与跨服务文档**：涉及多服务共享的契约规范放入 `docs/contracts/`；全仓架构与通用原则放在 `docs/` 顶层。
3. **历史资料只归档不混放**：已下线功能的文档统一移入 `docs/archive/` 并在文首注明归档日期与现行替代入口；被测试或 CI 引用的 `docs/specs/` 目录路径保持稳定，通过 `docs/specs/README.md` 标注状态。
