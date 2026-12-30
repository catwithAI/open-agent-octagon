# Release Gate 文档入口

对应代码目录：[`release-gate/`](../../release-gate/README.md) ｜ 返回 [全仓文档中心](../README.md)

`release-gate/`（Python 包 `octagon-release-gate`，CLI 命令 `octagon-gate`）是面向 CI/CD 的独立发版门禁工具，零耦合于 `kernel/backend`，只消费标准 `octagon-verdict-v1` 契约。

## 核心文档

| 文档 | 说明 |
|---|---|
| [CLI 使用与 CI 接入指南 (`release-gate/README.md`)](../../release-gate/README.md) | 安装、`check` / `stats` 命令、影子模式、审计例外放行、退出码约定与 GitHub Actions 模板 |
| [Probe 探针认证规范与发版门禁边界 (`extracted-probes-and-gate.md`)](./extracted-probes-and-gate.md) | 零 LLM 确定性探针规范（`probe_certified`）、好坏样本清单与硬门禁准入边界 |
| [Verdict / EvidenceBundle HTTP 契约消费指南 (`docs/contracts/verdict-api-contract.md`)](../contracts/verdict-api-contract.md) | 只读 `/api/v1/attempts/{id}/verdict` 接口规范与字段详解 |

## 历史归档记录

- Rubric Evolution 剥离与归档记录：[`docs/archive/archived-rubric-evolution.md`](../archive/archived-rubric-evolution.md)
- 历史 Go 内核契约对齐记录：[`docs/archive/go-kernel-alignment.md`](../archive/go-kernel-alignment.md)
