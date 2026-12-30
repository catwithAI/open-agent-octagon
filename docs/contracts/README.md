# Contracts 文档入口

对应代码目录：[`contracts/`](../../contracts/README.md) ｜ 返回 [全仓文档中心](../README.md)

`octagon-contracts` 是跨服务零业务依赖的 Python 契约包，统一定义三张 v1 核心契约，供 `kernel/`、`skill-studio/`、`release-gate/`、`app-audit/` 共享消费：

- **`RunSpec`**（`octagon-run-spec-v1`）：上层产品 → 执行内核
- **`EvidenceBundle`**（`octagon-evidence-bundle-v1`）：执行内核 → 评分/裁决与上层消费方
- **`Verdict`**（`octagon-verdict-v1`）：裁决/体检输出 → CI 门禁与全部上层产品

## 核心文档

| 文档 | 说明 |
|---|---|
| [契约包说明 (`contracts/README.md`)](../../contracts/README.md) | 安装方式、golden fixtures 与单测命令 |
| [契约定义源码 (`octagon_contracts/__init__.py`)](../../contracts/octagon_contracts/__init__.py) | Pydantic v2 模型、枚举与 schema 版本常量唯一事实源 |
| [Verdict / EvidenceBundle HTTP 契约消费指南 (`verdict-api-contract.md`)](./verdict-api-contract.md) | 只读 `/api/v1/attempts/{id}/evidence` 与 `/verdict` 接口规范、字段含义与向后兼容规则 |
| [v1 HTTP 契约一致性测试 (`kernel/tests/contract/README.md`)](../../kernel/tests/contract/README.md) | 语言无关的 v1 HTTP 契约一致性测试套件说明 |
| [平台拆分与三契约规格 (`261218-platform-split-and-contracts`)](../specs/261218-platform-split-and-contracts/design.md) | 架构拆分背景与三契约接口演进规格 |
