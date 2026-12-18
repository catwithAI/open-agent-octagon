# Octagon Monorepo Packages

本目录收拢 OpenAgentOctagon 生态的独立子包。**逻辑严格解耦、物理同仓演进**：每个子包拥有独立的 `pyproject.toml` / `go.mod`、独立数据存储与启动入口，**严禁直接 `import backend.*` 耦合主仓内部实现**（由根目录 `tests/test_monorepo_boundaries.py` 通过 AST 自动守护），统一经由 `RunSpec / EvidenceBundle / Verdict` v1 契约通信。

## 目录说明

| 子包 | 定位 | 独立测试命令 |
| :--- | :--- | :--- |
| `packages/release-gate/` | CI 发版门禁 CLI（消费 `Verdict` API，支持红黄灯退出码、影子模式统计账本、带审计例外放行） | `PYTHONPATH=packages/release-gate .venv/bin/pytest packages/release-gate/tests -q` |
| `packages/skill-studio/` | 独立 Skill Studio 服务（独立 SQLite、HTTP 调任意 Octagon 内核、面向 `blade-hub` 生成含对照组净增益的 `SkillPassport`） | `PYTHONPATH=packages/skill-studio .venv/bin/pytest packages/skill-studio/tests -q` |
| `packages/evals/` | 原 `open-octagon-evals` 独立裁决与评分服务 | `cd packages/evals && pytest` |
| `packages/octagon-go/` | 原 `open-agent-octagon-go` Go 轻量执行面参考实现（已通过跨语言 v1 契约一致性实测） | `cd packages/octagon-go && go test ./...` |

> **说明**：保密的业务代表场景库（`agent-octagon-representative-envs`）因含隐藏考题与私有物料，继续保持独立私仓，不合入本 Monorepo。
