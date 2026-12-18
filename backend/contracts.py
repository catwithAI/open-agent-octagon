"""三张平台边界契约（v1）的强类型数据模型。

对应 ``docs/specs/261218-platform-split-and-contracts/design.md`` 第 3 节：

* ``RunSpec``        ``octagon-run-spec-v1``     上层产品 → 执行内核
* ``EvidenceBundle`` ``octagon-evidence-bundle-v1`` 执行内核 → 裁决内核
* ``Verdict``        ``octagon-verdict-v1``      裁决内核 → 所有上层产品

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

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

RUN_SPEC_SCHEMA_VERSION = "octagon-run-spec-v1"
EVIDENCE_BUNDLE_SCHEMA_VERSION = "octagon-evidence-bundle-v1"
VERDICT_SCHEMA_VERSION = "octagon-verdict-v1"
PROVENANCE_SCHEMA_VERSION = "octagon-attempt-provenance-v1"

AssetKind = Literal["skill", "solution", "plugin", "miniapp"]
PolicyMode = Literal["eval_unrestricted", "prod_sandbox"]
WireCoverage = Literal["full", "partial", "none"]
FailureKind = Literal["infra", "agent", "timeout", "model_integrity"]
VerdictDecision = Literal["pass", "warn", "block", "infra_error"]
HardGateLayer = Literal["L1", "L2"]
SoftFindingLayer = Literal["L3"]
# 与 backend/iteration/models.py::FeedbackPriority 保持一致。
FeedbackPriority = Literal["high", "medium", "low"]
ModelIntegrityStatus = Literal["not_observed", "verified", "violated"]


class _ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        protected_namespaces=(),
    )


# ---------- 契约一：RunSpec -------------------------------------------------


class AssetRef(_ContractModel):
    kind: AssetKind
    source: str
    asset_id: str
    snapshot_hash: str


class TargetSpec(_ContractModel):
    agent: str
    model: str
    policy_mode: PolicyMode


class EnvRef(_ContractModel):
    name: str
    version: str
    task_ids: list[str] = Field(default_factory=list)


class BudgetSpec(_ContractModel):
    timeout_seconds: int | None = Field(default=None, gt=0)
    max_cost_usd: float | None = Field(default=None, ge=0)
    repeats: int = Field(default=1, ge=1)


class RunSpec(_ContractModel):
    schema_version: Literal["octagon-run-spec-v1"] = RUN_SPEC_SCHEMA_VERSION
    run_id: str
    target: TargetSpec
    env_ref: EnvRef
    assets: list[AssetRef]
    budget: BudgetSpec
    baseline_verdict_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------- 契约二：EvidenceBundle ------------------------------------------


class ProvenanceSnapshot(_ContractModel):
    """provenance 四锚快照，兼容 ``backend/provenance.py`` 全量锚字段。"""

    schema_version: Literal["octagon-attempt-provenance-v1"] = PROVENANCE_SCHEMA_VERSION
    env_dir_hash: str | None = None
    # design.md 字段名 task_hash；兼容 provenance.py 列名 task_content_hash。
    task_hash: str | None = Field(
        default=None,
        validation_alias=AliasChoices("task_hash", "task_content_hash"),
    )
    input_snapshot_ref: str | None = None
    # design.md 字段名 agent；兼容 provenance.py 列名 agent_name。
    agent: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agent", "agent_name"),
    )
    agent_cli_version: str | None = None
    model_declared: str | None = None
    model_verified: str | None = None
    model_integrity: ModelIntegrityStatus | None = None

    # provenance.py 额外持久化的锚字段（旧数据可为空）。
    task_id: str | None = None
    model_canonical: str | None = None
    judge_model: str | None = None
    judge_prompt_version: str | None = None
    rubric_hash: str | None = None
    rubric_version: str | None = None
    manifest_ref: str | None = None
    provenance_complete: bool | None = None

    # Verdict.provenance 追加的裁决侧版本锚。
    eval_plan_hash: str | None = None
    scorer_version: str | None = None

    @property
    def task_content_hash(self) -> str | None:
        """provenance.py 列名兼容只读属性。"""
        return self.task_hash

    @property
    def agent_name(self) -> str | None:
        """provenance.py 列名兼容只读属性。"""
        return self.agent


class WireSummary(_ContractModel):
    coverage: WireCoverage
    claims_checked: int = Field(default=0, ge=0)
    unverified_claims: int = Field(default=0, ge=0)
    security_events: list[dict[str, Any]] = Field(default_factory=list)


class EvidencePayload(_ContractModel):
    atif_uri: str | None = None
    artifacts_dir: str | None = None
    artifacts_manifest_hash: str | None = None
    wire_summary: WireSummary = Field(
        default_factory=lambda: WireSummary(coverage="none")
    )


class CostSummary(_ContractModel):
    source: str = "unknown"
    status: str = "settling"
    total_usd: float | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(default=None, ge=0)


class EvidenceBundle(_ContractModel):
    schema_version: Literal["octagon-evidence-bundle-v1"] = (
        EVIDENCE_BUNDLE_SCHEMA_VERSION
    )
    attempt_id: str
    run_id: str
    execution_status: str
    failure_kind: FailureKind | None = None
    provenance: ProvenanceSnapshot
    evidence: EvidencePayload
    cost: CostSummary


# ---------- 契约三：Verdict -------------------------------------------------


class HardGateResult(_ContractModel):
    id: str
    layer: HardGateLayer
    status: str
    probe_certified: bool
    detail: str | None = None


class SoftFinding(_ContractModel):
    id: str
    layer: SoftFindingLayer
    severity: str
    detail: str
    score_hint: float | None = None


class RequestedChangeItem(_ContractModel):
    """字段与 ``backend/iteration/models.py::RequestedChange`` 完全对齐。"""

    priority: FeedbackPriority
    area: str
    problem: str
    request: str
    acceptance_signal: str


class BaselineDiff(_ContractModel):
    baseline_verdict_id: str
    gate_regressions: list[str] = Field(default_factory=list)
    first_divergence_step: int | None = None
    cost_delta_usd: float | None = None
    duration_delta_seconds: float | None = None


class Verdict(_ContractModel):
    schema_version: Literal["octagon-verdict-v1"] = VERDICT_SCHEMA_VERSION
    verdict_id: str
    attempt_id: str
    decision: VerdictDecision
    decision_reason: str
    provenance: ProvenanceSnapshot
    hard_gates: list[HardGateResult] = Field(default_factory=list)
    soft_findings: list[SoftFinding] = Field(default_factory=list)
    requested_changes: list[RequestedChangeItem] = Field(default_factory=list)
    diff_vs_baseline: BaselineDiff | None = None
    replay_cmd: str


def export_json_schemas() -> dict[str, dict[str, Any]]:
    """导出三张契约的 JSON Schema（供 Go 侧 / CI 做语言无关校验）。"""

    return {
        "RunSpec": RunSpec.model_json_schema(),
        "EvidenceBundle": EvidenceBundle.model_json_schema(),
        "Verdict": Verdict.model_json_schema(),
    }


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
    "RunSpec",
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
