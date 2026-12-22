"""三张平台边界契约（v1）的强类型数据模型。

对应 ``docs/specs/261218-platform-split-and-contracts/design.md`` 第 3 节：

* ``RunSpec``        ``octagon-run-spec-v1``     上层产品 → 执行内核
* ``EvidenceBundle`` ``octagon-evidence-bundle-v1`` 执行内核 → 裁决内核
* ``Verdict``        ``octagon-verdict-v1``      裁决内核 → 所有上层产品

模型与常量已收敛到仓库根目录的 ``octagon-contracts`` 包
（``contracts/octagon_contracts``），本模块只负责原样再导出，保证
``backend.contracts`` 的历史公开 API 100% 向后兼容，不再独立维护一份定义。

约束：

* 三模型均为 Pydantic v2 ``BaseModel``，默认拒绝未知字段（``extra="forbid"``），
  避免拼写错误或未冻结字段悄悄穿透契约边界。
* ``ProvenanceSnapshot`` 与 ``backend/provenance.py`` 的
  ``octagon-attempt-provenance-v1`` 对齐：除 design.md 示例字段外，同时保留
  provenance 表的全部锚字段；``task_hash`` / ``agent`` 分别接受数据库列名
  ``task_content_hash`` / ``agent_name`` 作为校验别名，便于 T1.1 从数据库直接
  映射。
* ``RequestedChangeItem`` 字段与 ``backend/iteration/models.py::RequestedChange``
  完全一致（priority / area / problem / request / acceptance_signal）。
"""

from __future__ import annotations

from octagon_contracts import (
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    VERDICT_SCHEMA_VERSION,
    AssetKind,
    AssetRef,
    BaselineDiff,
    BudgetSpec,
    CostSummary,
    EnvRef,
    EvidenceBundle,
    EvidencePayload,
    FailureKind,
    FeedbackPriority,
    HardGateLayer,
    HardGateResult,
    ModelIntegrityStatus,
    PolicyMode,
    ProvenanceSnapshot,
    RequestedChangeItem,
    RunBudget,
    RunSpec,
    RunTarget,
    SoftFinding,
    SoftFindingLayer,
    TargetSpec,
    Verdict,
    VerdictDecision,
    WireCoverage,
    WireSummary,
    export_json_schemas,
)

__all__ = [
    "AssetKind",
    "AssetRef",
    "BaselineDiff",
    "BudgetSpec",
    "CostSummary",
    "EVIDENCE_BUNDLE_SCHEMA_VERSION",
    "EnvRef",
    "EvidenceBundle",
    "EvidencePayload",
    "FailureKind",
    "FeedbackPriority",
    "HardGateLayer",
    "HardGateResult",
    "ModelIntegrityStatus",
    "PROVENANCE_SCHEMA_VERSION",
    "PolicyMode",
    "ProvenanceSnapshot",
    "RUN_SPEC_SCHEMA_VERSION",
    "RequestedChangeItem",
    "RunBudget",
    "RunSpec",
    "RunTarget",
    "SoftFinding",
    "SoftFindingLayer",
    "TargetSpec",
    "VERDICT_SCHEMA_VERSION",
    "Verdict",
    "VerdictDecision",
    "WireCoverage",
    "WireSummary",
    "export_json_schemas",
]