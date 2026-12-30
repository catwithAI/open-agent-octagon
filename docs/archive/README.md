# 历史归档文档（Archive）

返回 [全仓文档中心](../README.md)

本目录存放**已下线模块、已移除子仓或历史运维快照**对应的文档，仅保留用于架构追溯与考古参考，**不代表当前系统行为**。

| 归档文档 | 原路径 | 归档原因 | 现行替代 / 参考 |
|---|---|---|---|
| [archived-rubric-evolution.md](./archived-rubric-evolution.md) | `release-gate/docs/` | `backend/rubric_evolution` 已在 PR #61 彻底移除 | [docs/release-gate/extracted-probes-and-gate.md](../release-gate/extracted-probes-and-gate.md) |
| [go-kernel-alignment.md](./go-kernel-alignment.md) | `release-gate/docs/` | `octagon-go` 已在 PR #61 从 Monorepo 移除 | [docs/contracts/README.md](../contracts/README.md) |
| [extracted-skill-eval.md](./extracted-skill-eval.md) | `skill-studio/docs/` | 内核旧 `backend/skill_eval` 已彻底移除并完成独立重建 | [docs/skill-studio/design.md](../skill-studio/design.md) |
| [research-attack-authoring.md](./research-attack-authoring.md) | `docs/` | `research_api` 与研究实验路由已从内核下线 | [docs/kernel/environments.md](../kernel/environments.md) |
| [research-mutator-authoring.md](./research-mutator-authoring.md) | `docs/` | 同上（TaskVariant / Mutator 已随研究路由下线） | [docs/kernel/environments.md](../kernel/environments.md) |
| [research-profile-authoring.md](./research-profile-authoring.md) | `docs/` | 同上（Research Profile 已从内核下线） | [docs/kernel/frontend-and-api.md](../kernel/frontend-and-api.md) |
| [research-release-notes.md](./research-release-notes.md) | `docs/` | 同上（历史内部发布说明） | [docs/architecture.md](../architecture.md) |
| [eval-machine-config.md](./eval-machine-config.md) | `docs/` | 2026-09-21 特定评测机（49 号机）历史配置快照，含旧路径与已弃用配置段 | `kernel/octagon.yaml.example` |
