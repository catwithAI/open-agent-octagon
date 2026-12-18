"""三契约 v1（RunSpec / EvidenceBundle / Verdict）模型与 JSON Schema 测试。"""

from __future__ import annotations

import dataclasses
import json
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from backend.contracts import (
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    VERDICT_SCHEMA_VERSION,
    BaselineDiff,
    BudgetSpec,
    CostSummary,
    EvidenceBundle,
    EvidencePayload,
    HardGateResult,
    ProvenanceSnapshot,
    RequestedChangeItem,
    RunSpec,
    SoftFinding,
    TargetSpec,
    Verdict,
    WireSummary,
    export_json_schemas,
)
from backend.iteration.models import (
    FeedbackPriority as IterationFeedbackPriority,
    RequestedChange,
)
from backend.provenance import PROVENANCE_SCHEMA_VERSION as DB_PROVENANCE_SCHEMA_VERSION


def _run_spec_sample() -> dict[str, Any]:
    return {
        "schema_version": "octagon-run-spec-v1",
        "run_id": "run_20261218_001",
        "target": {
            "agent": "blade-agent",
            "model": "qianwen/qwen3.8-max",
            "policy_mode": "eval_unrestricted",
        },
        "env_ref": {
            "name": "gdpval-prepaid-amortization-official",
            "version": "git:a1b2c3d",
            "task_ids": ["task_001"],
        },
        "assets": [
            {
                "kind": "skill",
                "source": "blade-hub",
                "asset_id": "finance-amortization",
                "snapshot_hash": "sha256:9f86d081",
            }
        ],
        "budget": {
            "timeout_seconds": 900,
            "max_cost_usd": 2.0,
            "repeats": 1,
        },
        "baseline_verdict_id": "vrd_20261210_baseline",
        "metadata": {"caller": "blade-agent-ci", "trigger": "pr#142"},
    }


def _evidence_bundle_sample() -> dict[str, Any]:
    return {
        "schema_version": "octagon-evidence-bundle-v1",
        "attempt_id": "att_20261218_001",
        "run_id": "run_20261218_001",
        "execution_status": "completed",
        "failure_kind": None,
        "provenance": {
            "schema_version": "octagon-attempt-provenance-v1",
            "env_dir_hash": "sha256:env",
            "task_hash": "sha256:task",
            "input_snapshot_ref": "sha256:input",
            "agent": "blade-agent",
            "agent_cli_version": "2612.0.0b41",
            "model_declared": "qianwen/qwen3.8-max",
            "model_verified": "qwen3.8-max",
            "model_integrity": "verified",
        },
        "evidence": {
            "atif_uri": "file:///app/data/attempts/att_20261218_001/trajectory.atif.json",
            "artifacts_dir": "file:///app/data/attempts/att_20261218_001/workspace_frozen",
            "artifacts_manifest_hash": "sha256:manifest",
            "wire_summary": {
                "coverage": "full",
                "claims_checked": 4,
                "unverified_claims": 0,
                "security_events": [],
            },
        },
        "cost": {
            "source": "upstream_usage",
            "status": "settled",
            "total_usd": 0.142,
            "prompt_tokens": 28400,
            "completion_tokens": 6120,
            "duration_seconds": 84.5,
        },
    }


def _verdict_sample() -> dict[str, Any]:
    return {
        "schema_version": "octagon-verdict-v1",
        "verdict_id": "vrd_20261218_001",
        "attempt_id": "att_20261218_001",
        "decision": "block",
        "decision_reason": "L2 hard gate failed: excel_reconciliation_balance",
        "provenance": {
            "env_dir_hash": "sha256:env",
            "task_hash": "sha256:task",
            "agent": "blade-agent",
            "model_verified": "qwen3.8-max",
            "eval_plan_hash": "sha256:plan",
            "scorer_version": "evals-v2.1",
        },
        "hard_gates": [
            {
                "id": "runtime_artifact_readable",
                "layer": "L1",
                "status": "passed",
                "probe_certified": True,
            },
            {
                "id": "excel_reconciliation_balance",
                "layer": "L2",
                "status": "failed",
                "probe_certified": True,
                "detail": "Sheet 'Summary' row 14 diff = +128.50 (expected 0.00)",
            },
        ],
        "soft_findings": [
            {
                "id": "report_clarity",
                "layer": "L3",
                "severity": "warn",
                "detail": "第 3 节缺少异常科目说明（证据：output.docx §3）",
                "score_hint": 78,
            }
        ],
        "requested_changes": [
            {
                "priority": "high",
                "area": "Summary Sheet 摊销汇总",
                "problem": "未剔除状态为 Cancelled 的合同导致总额多计 128.50",
                "request": "汇总前按 status != 'Cancelled' 过滤明细行",
                "acceptance_signal": "Summary 与 Detail 差额归零且无公式报错",
            }
        ],
        "diff_vs_baseline": {
            "baseline_verdict_id": "vrd_20261210_baseline",
            "gate_regressions": ["excel_reconciliation_balance"],
            "first_divergence_step": 14,
            "cost_delta_usd": 0.031,
            "duration_delta_seconds": 12.0,
        },
        "replay_cmd": "octagon replay --verdict vrd_20261218_001",
    }


# ---------- 合法样本 round-trip ---------------------------------------------


def test_run_spec_round_trip() -> None:
    sample = _run_spec_sample()
    model = RunSpec.model_validate(sample)
    assert model.schema_version == RUN_SPEC_SCHEMA_VERSION
    assert model.model_dump(mode="json") == sample
    assert RunSpec.model_validate_json(model.model_dump_json()) == model


def test_evidence_bundle_round_trip() -> None:
    sample = _evidence_bundle_sample()
    model = EvidenceBundle.model_validate(sample)
    assert model.schema_version == EVIDENCE_BUNDLE_SCHEMA_VERSION
    assert model.failure_kind is None
    dumped = model.model_dump(mode="json", exclude_none=True)
    assert dumped == {k: v for k, v in sample.items() if k != "failure_kind"}
    assert EvidenceBundle.model_validate_json(model.model_dump_json()) == model


def test_verdict_round_trip() -> None:
    sample = _verdict_sample()
    model = Verdict.model_validate(sample)
    assert model.schema_version == VERDICT_SCHEMA_VERSION
    # Verdict.provenance 在 design.md 示例中省略 schema_version，模型补齐默认值。
    dumped = model.model_dump(mode="json", exclude_none=True)
    expected = dict(sample)
    expected["provenance"] = {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        **sample["provenance"],
    }
    assert dumped == expected
    assert Verdict.model_validate_json(model.model_dump_json()) == model


def test_design_examples_with_minimal_defaults_validate() -> None:
    bundle = EvidenceBundle.model_validate(_evidence_bundle_sample())
    assert bundle.failure_kind is None
    verdict = Verdict.model_validate(_verdict_sample())
    assert verdict.provenance.task_hash == "sha256:task"
    assert verdict.provenance.schema_version == PROVENANCE_SCHEMA_VERSION


def test_defaults_for_optional_fields() -> None:
    spec = RunSpec.model_validate(
        {
            "run_id": "run_1",
            "target": {
                "agent": "fake",
                "model": "fake/model",
                "policy_mode": "prod_sandbox",
            },
            "env_ref": {"name": "example", "version": "v1"},
            "assets": [],
            "budget": {"timeout_seconds": 60, "max_cost_usd": 0},
        }
    )
    assert spec.schema_version == RUN_SPEC_SCHEMA_VERSION
    assert spec.env_ref.task_ids == []
    assert spec.budget.repeats == 1
    assert spec.baseline_verdict_id is None
    assert spec.metadata == {}

    bundle = EvidenceBundle(
        attempt_id="att_1",
        run_id="run_1",
        execution_status="failed",
        failure_kind="infra",
        provenance=ProvenanceSnapshot(),
        evidence=EvidencePayload(),
        cost=CostSummary(status="settling"),
    )
    assert bundle.evidence.wire_summary.coverage == "none"
    assert bundle.cost.total_usd is None


# ---------- 与既有模型/数据库字段对齐 ----------------------------------------


def test_requested_change_item_aligns_with_iteration_model() -> None:
    dataclass_fields = [
        field.name for field in dataclasses.fields(RequestedChange)
    ]
    assert list(RequestedChangeItem.model_fields) == dataclass_fields
    assert get_args(IterationFeedbackPriority) == get_args(
        RequestedChangeItem.model_fields["priority"].annotation
    )


def test_provenance_snapshot_aligns_with_provenance_table_columns() -> None:
    assert PROVENANCE_SCHEMA_VERSION == DB_PROVENANCE_SCHEMA_VERSION

    # 模拟从 attempt_provenance 表读出的归一化 dict（列名 => 值）。
    row = {
        "schema_version": DB_PROVENANCE_SCHEMA_VERSION,
        "env_dir_hash": "sha256:env",
        "task_id": "task_001",
        "task_content_hash": "sha256:task",
        "agent_name": "blade-agent",
        "agent_cli_version": "2612.0.0b41",
        "model_canonical": "qwen3.8-max",
        "judge_model": "judge-model",
        "judge_prompt_version": "v3",
        "rubric_hash": "sha256:rubric",
        "rubric_version": "v2",
        "input_snapshot_ref": "sha256:input",
        "manifest_ref": "sha256:manifest",
        "provenance_complete": 1,
    }
    snapshot = ProvenanceSnapshot.model_validate(row)
    assert snapshot.task_hash == "sha256:task"
    assert snapshot.task_content_hash == "sha256:task"
    assert snapshot.agent == "blade-agent"
    assert snapshot.agent_name == "blade-agent"
    assert snapshot.model_canonical == "qwen3.8-max"
    assert snapshot.judge_model == "judge-model"
    assert snapshot.judge_prompt_version == "v3"
    assert snapshot.rubric_hash == "sha256:rubric"
    assert snapshot.rubric_version == "v2"
    assert snapshot.manifest_ref == "sha256:manifest"
    assert snapshot.provenance_complete is True

    # design.md 字段名同样可构造。
    design_snapshot = ProvenanceSnapshot(
        task_hash="sha256:task",
        agent="blade-agent",
        model_integrity="verified",
    )
    assert design_snapshot.task_hash == "sha256:task"
    assert design_snapshot.agent == "blade-agent"


def test_failure_kind_distinguishes_infra() -> None:
    bundle = EvidenceBundle.model_validate(
        {**_evidence_bundle_sample(), "failure_kind": "infra"}
    )
    assert bundle.failure_kind == "infra"
    verdict = Verdict.model_validate(
        {**_verdict_sample(), "decision": "infra_error"}
    )
    assert verdict.decision == "infra_error"


# ---------- 非法枚举 / 缺必填字段拦截 ----------------------------------------


@pytest.mark.parametrize(
    ("model_cls", "payload"),
    [
        (RunSpec, {**_run_spec_sample(), "schema_version": "octagon-run-spec-v2"}),
        (
            RunSpec,
            {
                **_run_spec_sample(),
                "assets": [
                    {
                        "kind": "workflow",
                        "source": "blade-hub",
                        "asset_id": "x",
                        "snapshot_hash": "sha256:x",
                    }
                ],
            },
        ),
        (
            RunSpec,
            {
                **_run_spec_sample(),
                "target": {
                    "agent": "blade-agent",
                    "model": "m",
                    "policy_mode": "root",
                },
            },
        ),
        (EvidenceBundle, {**_evidence_bundle_sample(), "schema_version": "v0"}),
        (EvidenceBundle, {**_evidence_bundle_sample(), "failure_kind": "scoring"}),
        (
            EvidenceBundle,
            {
                **_evidence_bundle_sample(),
                "evidence": {
                    **_evidence_bundle_sample()["evidence"],
                    "wire_summary": {"coverage": "unknown"},
                },
            },
        ),
        (Verdict, {**_verdict_sample(), "schema_version": "octagon-verdict-v2"}),
        (Verdict, {**_verdict_sample(), "decision": "maybe"}),
        (
            Verdict,
            {
                **_verdict_sample(),
                "hard_gates": [
                    {
                        "id": "g",
                        "layer": "L3",
                        "status": "passed",
                        "probe_certified": True,
                    }
                ],
            },
        ),
        (
            Verdict,
            {
                **_verdict_sample(),
                "soft_findings": [
                    {
                        "id": "f",
                        "layer": "L2",
                        "severity": "warn",
                        "detail": "x",
                    }
                ],
            },
        ),
        (
            Verdict,
            {
                **_verdict_sample(),
                "requested_changes": [
                    {
                        "priority": "urgent",
                        "area": "a",
                        "problem": "p",
                        "request": "r",
                        "acceptance_signal": "s",
                    }
                ],
            },
        ),
    ],
)
def test_invalid_enums_rejected(
    model_cls: type[RunSpec] | type[EvidenceBundle] | type[Verdict],
    payload: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)


@pytest.mark.parametrize(
    ("model_cls", "payload"),
    [
        (RunSpec, {k: v for k, v in _run_spec_sample().items() if k != "run_id"}),
        (RunSpec, {k: v for k, v in _run_spec_sample().items() if k != "target"}),
        (RunSpec, {k: v for k, v in _run_spec_sample().items() if k != "assets"}),
        (
            EvidenceBundle,
            {k: v for k, v in _evidence_bundle_sample().items() if k != "attempt_id"},
        ),
        (
            EvidenceBundle,
            {k: v for k, v in _evidence_bundle_sample().items() if k != "provenance"},
        ),
        (
            EvidenceBundle,
            {k: v for k, v in _evidence_bundle_sample().items() if k != "cost"},
        ),
        (Verdict, {k: v for k, v in _verdict_sample().items() if k != "verdict_id"}),
        (Verdict, {k: v for k, v in _verdict_sample().items() if k != "decision"}),
        (Verdict, {k: v for k, v in _verdict_sample().items() if k != "replay_cmd"}),
        (WireSummary, {"claims_checked": 1}),
        (HardGateResult, {"id": "g", "layer": "L1", "status": "passed"}),
        (SoftFinding, {"id": "f", "layer": "L3", "severity": "warn"}),
        (
            RequestedChangeItem,
            {
                "priority": "high",
                "area": "a",
                "problem": "p",
                "request": "r",
            },
        ),
        (TargetSpec, {"agent": "a", "model": "m"}),
        (BudgetSpec, {"timeout_seconds": 0, "max_cost_usd": 1}),
        (BaselineDiff, {}),
    ],
)
def test_missing_or_invalid_required_fields_rejected(
    model_cls: type,
    payload: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)


@pytest.mark.parametrize(
    "model_cls,payload",
    [
        (RunSpec, {**_run_spec_sample(), "unexpected": True}),
        (EvidenceBundle, {**_evidence_bundle_sample(), "unexpected": True}),
        (Verdict, {**_verdict_sample(), "unexpected": True}),
    ],
)
def test_unknown_fields_rejected(model_cls: type, payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)


# ---------- JSON Schema 导出 -------------------------------------------------


def test_export_json_schemas() -> None:
    schemas = export_json_schemas()
    assert set(schemas) == {"RunSpec", "EvidenceBundle", "Verdict"}
    # 必须可直接 JSON 序列化（Go / CI 消费的落盘格式）。
    serialized = json.dumps(schemas, ensure_ascii=False, sort_keys=True)
    assert json.loads(serialized) == schemas

    for name, schema in schemas.items():
        assert isinstance(schema, dict)
        assert schema["title"] == name
        assert schema["type"] == "object"
        assert "properties" in schema

    run_props = schemas["RunSpec"]["properties"]
    assert run_props["schema_version"]["const"] == RUN_SPEC_SCHEMA_VERSION
    assert {
        "run_id",
        "target",
        "env_ref",
        "assets",
        "budget",
    }.issubset(schemas["RunSpec"]["required"])
    asset_props = schemas["RunSpec"]["$defs"]["AssetRef"]["properties"]
    assert asset_props["kind"]["enum"] == ["skill", "solution", "plugin", "miniapp"]

    evidence_props = schemas["EvidenceBundle"]["properties"]
    assert evidence_props["schema_version"]["const"] == EVIDENCE_BUNDLE_SCHEMA_VERSION
    assert {
        "attempt_id",
        "run_id",
        "execution_status",
        "provenance",
        "evidence",
        "cost",
    }.issubset(schemas["EvidenceBundle"]["required"])
    wire_props = schemas["EvidenceBundle"]["$defs"]["WireSummary"]["properties"]
    assert wire_props["coverage"]["enum"] == ["full", "partial", "none"]

    verdict_props = schemas["Verdict"]["properties"]
    assert verdict_props["schema_version"]["const"] == VERDICT_SCHEMA_VERSION
    assert verdict_props["decision"]["enum"] == [
        "pass",
        "warn",
        "block",
        "infra_error",
    ]
    verdict_defs = schemas["Verdict"]["$defs"]
    assert verdict_defs["HardGateResult"]["properties"]["layer"]["enum"] == [
        "L1",
        "L2",
    ]
    assert verdict_defs["SoftFinding"]["properties"]["layer"]["const"] == "L3"
    assert verdict_defs["RequestedChangeItem"]["properties"]["priority"]["enum"] == [
        "high",
        "medium",
        "low",
    ]
    assert list(verdict_defs["RequestedChangeItem"]["properties"]) == [
        "priority",
        "area",
        "problem",
        "request",
        "acceptance_signal",
    ]
