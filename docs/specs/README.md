# 设计规格目录（Specs）

返回 [全仓文档中心](../README.md)

本目录按 `YYMMDD-<topic>` 记录架构与功能设计规格书。其中部分目录路径被 `Makefile`、GitHub Actions 工作流及单元测试注释直接引用，因此所有规格目录保持原位不变，并通过下表标明当前生命周期状态。

| 规格目录 | 状态 | 核心内容 | 现行参考 / 替代 |
|---|---|---|---|
| [`261218-platform-split-and-contracts/`](./261218-platform-split-and-contracts/design.md) | **现行基线（已落地）** | Monorepo 多服务拆分与 v1 三契约（`RunSpec` / `EvidenceBundle` / `Verdict`）架构与任务清单（[tasks.md](./261218-platform-split-and-contracts/tasks.md)） | [docs/architecture.md](../architecture.md)、[docs/contracts/](../contracts/README.md) |
| [`261218-kernel-api-and-console/`](./261218-kernel-api-and-console/design.md) | **现行基线（已落地）** | 执行内核路由收敛与极简中文控制台设计 | [docs/kernel/frontend-and-api.md](../kernel/frontend-and-api.md) |
| [`260921-eval-storage-and-artifact-recovery/`](./260921-eval-storage-and-artifact-recovery/design.md) | **已落地** | 磁盘保护、Attempt 归档（`make archive-attempts`）、产物恢复与评分快照（含 [requirements.md](./260921-eval-storage-and-artifact-recovery/requirements.md) / [tasks.md](./260921-eval-storage-and-artifact-recovery/tasks.md)） | `kernel/backend/tools/archive_attempts.py` |
| [`260909-agent-sandbox/`](./260909-agent-sandbox/design.md) | **已落地** | Agent 运行时 Docker 沙盒镜像（`make sandbox-image`）设计与实施计划（含 [requirements.md](./260909-agent-sandbox/requirements.md) / [tasks.md](./260909-agent-sandbox/tasks.md)） | `docker/agent-runtime/` |
| [`261021-eval-skill/`](./261021-eval-skill/README.md) | **历史归档（已由 `skill-studio/` 替代）** | 早期内核内置 `backend/skill_eval/` 的需求、规格、Pencil 设计与验收记录 | [docs/skill-studio/design.md](../skill-studio/design.md) |
