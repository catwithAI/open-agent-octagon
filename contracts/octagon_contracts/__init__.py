"""Canonical Python models for the three Octagon v1 wire contracts.

This package is the single source of truth shared by:

* ``kernel/backend/contracts.py``
* ``release-gate/release_gate/gate.py``
* ``skill-studio/skill_studio/octagon_client.py``

Contracts:

* ``RunSpec``        ``octagon-run-spec-v1``         upper-layer product -> execution kernel
* ``EvidenceBundle`` ``octagon-evidence-bundle-v1``  execution kernel -> verdict kernel
* ``Verdict``        ``octagon-verdict-v1``          verdict kernel -> all upper-layer products

The package deliberately has **no business dependencies**: only ``pydantic`` and
the standard library. Models reject unknown fields (``extra="forbid"``) so a
typo or un-frozen field can never silently cross a contract boundary.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

# ---------- schema versions & decisions -------------------------------------

RUN_SPEC_SCHEMA_VERSION = "octagon-run-spec-v1"
EVIDENCE_BUNDLE_SCHEMA_VERSION = "octagon-evidence-bundle-v1"
VERDICT_SCHEMA_VERSION = "octagon-verdict-v1"
PROVENANCE_SCHEMA_VERSION = "octagon-attempt-provenance-v1"

#: Verdict decisions defined by ``octagon-verdict-v1``.
DECISIONS: tuple[str, ...] = ("pass", "warn", "block", "infra_error")

# ---------- shared type aliases ---------------------------------------------

AssetKind = Literal["skill", "solution", "plugin", "miniapp"]
PolicyMode = Literal["eval_unrestricted", "prod_sandbox"]
WireCoverage = Literal["full", "partial", "none"]
FailureKind = Literal["infra", "agent", "timeout", "model_integrity"]
VerdictDecision = Literal["pass", "warn", "block", "infra_error"]
HardGateLayer = Literal["L1", "L2"]
SoftFindingLayer = Literal["L3"]
# Mirrors ``backend/iteration/models.py::FeedbackPriority``.
FeedbackPriority = Literal["high", "medium", "low"]
ModelIntegrityStatus = Literal["not_observed", "verified", "violated"]


class _ContractModel(BaseModel):
    """Common strict base: reject unknown fields, accept DB column aliases."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        protected_namespaces=(),
    )


# ---------- contract one: RunSpec -------------------------------------------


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


# Descriptive aliases used by some design documents; the canonical class names
# above are kept for backwards compatibility with the kernel.
RunTarget = TargetSpec
RunBudget = BudgetSpec


# ---------- contract two: EvidenceBundle ------------------------------------


class ProvenanceSnapshot(_ContractModel):
    """Provenance four-anchor snapshot, compatible with ``backend/provenance.py``."""

    schema_version: Literal["octagon-attempt-provenance-v1"] = PROVENANCE_SCHEMA_VERSION
    env_dir_hash: str | None = None
    # design.md calls this ``task_hash``; compatibility with provenance.py column
    # name ``task_content_hash`` is provided through a validation alias.
    task_hash: str | None = Field(
        default=None,
        validation_alias=AliasChoices("task_hash", "task_content_hash"),
    )
    input_snapshot_ref: str | None = None
    # design.md calls this ``agent``; compatibility with provenance.py column
    # name ``agent_name`` is provided through a validation alias.
    agent: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agent", "agent_name"),
    )
    agent_cli_version: str | None = None
    model_declared: str | None = None
    model_verified: str | None = None
    model_integrity: ModelIntegrityStatus | None = None

    # Extra anchors persisted by provenance.py (nullable for legacy rows).
    task_id: str | None = None
    model_canonical: str | None = None
    judge_model: str | None = None
    judge_prompt_version: str | None = None
    rubric_hash: str | None = None
    rubric_version: str | None = None
    manifest_ref: str | None = None
    provenance_complete: bool | None = None

    # Verdict-side version anchors appended by Verdict.provenance.
    eval_plan_hash: str | None = None
    scorer_version: str | None = None

    @property
    def task_content_hash(self) -> str | None:
        """Read-only alias for the provenance.py column name."""
        return self.task_hash

    @property
    def agent_name(self) -> str | None:
        """Read-only alias for the provenance.py column name."""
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


# ---------- contract three: Verdict -----------------------------------------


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
    """Fields align exactly with ``backend/iteration/models.py::RequestedChange``."""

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
    """Export JSON Schemas for the three contracts (consumed by Go / CI)."""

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
    "DECISIONS",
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