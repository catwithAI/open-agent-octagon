"""T4：L1 确定性归因引擎 + 静态 SPA 托管测试。

覆盖：

- 稳定性分层：``weak_model_only`` / ``common_failure`` / ``healthy`` / ``inconclusive``；
- ``infra_error`` 从能力分母剔除（通过率、均分、成本均不污染）；
- 脚本审计与 ``prompt_overload``（SKILL.md token 估算）；
- 脚本 / 命令报错 → ``script_bug`` 与证据锚点；
- 版本纵向对比（``improved_models`` / ``regressed_models``，含强模型回归告警）；
- ``GET /v1/benchmarks/{id}/diagnosis``（409 / 200 / 自动解析上一轮）；
- 静态 SPA fallback 托管（``/assets/*`` 与前端路由回落 ``index.html``）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from skill_studio.app import StudioSettings, create_app
from skill_studio.db import StudioDB
from skill_studio.diagnosis import build_benchmark_diagnosis

# ============================================================================
# fixtures：观测 / 结果 / 资产 / 快照
# ============================================================================


ASSET = {
    "id": "ast_demo1234",
    "kind": "skill",
    "asset_id": "demo-skill",
    "name": "Demo Skill",
    "source": "blade-hub",
    "source_revision": "rev-1",
}

SNAPSHOT_HASH = "sha256:" + "a" * 64

SNAPSHOT = {
    "snapshot_hash": SNAPSHOT_HASH,
    "content": {
        "files": [
            {"path": "SKILL.md", "content": "# Demo Skill\n"},
            {"path": "scripts/run.py", "content": "print('ok')\n"},
            {"path": "notes.txt", "content": "not a script\n"},
        ]
    },
}

STRONG = ("claude-code", "claude-opus-4.6")
WEAK = ("dsh", "deepseek-v4.1-flash")


def _gates(
    decision: str,
    *,
    failed_id: str = "excel_reconciliation_balance",
    layer: str = "L2",
    detail: str = "Summary diff = +128.50 (expected 0.00)",
) -> list[dict[str, Any]]:
    healthy = [
        {
            "id": "runtime_artifact_readable",
            "layer": "L1",
            "status": "passed",
            "probe_certified": True,
        },
        {
            "id": failed_id,
            "layer": layer,
            "status": "passed",
            "probe_certified": True,
        },
    ]
    if decision in ("pass", "warn"):
        return healthy
    if decision == "infra_error":
        return [
            {
                "id": "execution_completed",
                "layer": "L1",
                "status": "failed",
                "probe_certified": True,
                "detail": "Infrastructure failure: upstream_502",
            }
        ]
    return [
        healthy[0],
        {
            "id": failed_id,
            "layer": layer,
            "status": "failed",
            "probe_certified": True,
            "detail": detail,
        },
    ]


def _observation(
    agent: str,
    model: str,
    repeat: int,
    decision: str,
    *,
    cost_usd: float = 0.12,
    duration_seconds: float = 12.0,
    gates: list[dict[str, Any]] | None = None,
    decision_reason: str | None = None,
    soft_findings: list[dict[str, Any]] | None = None,
    requested_changes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    is_infra = decision == "infra_error"
    attempt_id = f"att_{agent}_{model}_{repeat}".replace(".", "_")
    run_id = f"run_{agent}_{model}".replace(".", "_")
    evidence = {
        "schema_version": "octagon-evidence-bundle-v1",
        "attempt_id": attempt_id,
        "run_id": run_id,
        "execution_status": "failed" if is_infra else "completed",
        "failure_kind": "infra" if is_infra else None,
        "provenance": {
            "schema_version": "octagon-attempt-provenance-v1",
            "agent": agent,
            "model_declared": model,
            "model_verified": None if is_infra else model,
            "provenance_complete": not is_infra,
        },
        "evidence": {
            "atif_uri": f"file:///tmp/{attempt_id}/trajectory.atif.json",
            "wire_summary": {"coverage": "full", "claims_checked": 1},
        },
        "cost": {
            "source": "unknown" if is_infra else "upstream_usage",
            "status": "settling" if is_infra else "settled",
            "total_usd": None if is_infra else cost_usd,
            "prompt_tokens": None if is_infra else 1000,
            "completion_tokens": None if is_infra else 200,
            "duration_seconds": None if is_infra else duration_seconds,
        },
    }
    reason = decision_reason or {
        "pass": "All hard gates passed",
        "warn": "L3 soft finding warning",
        "block": "L2 hard gate failed: excel_reconciliation_balance",
        "infra_error": "Infrastructure failure: upstream_502",
    }[decision]
    verdict = {
        "schema_version": "octagon-verdict-v1",
        "verdict_id": f"vrd_{attempt_id}",
        "attempt_id": attempt_id,
        "decision": decision,
        "decision_reason": reason,
        "provenance": {},
        "hard_gates": gates if gates is not None else _gates(decision),
        "soft_findings": soft_findings or [],
        "requested_changes": requested_changes or [],
        "diff_vs_baseline": None,
        "replay_cmd": f"octagon replay --verdict vrd_{attempt_id}",
    }
    return {
        "index": 0,
        "repeat": repeat,
        "agent": agent,
        "model": model,
        "policy_mode": "eval_unrestricted",
        "mode": "stability",
        "control": None,
        "treatment": {
            "run_id": run_id,
            "attempt_id": attempt_id,
            "baseline_attempt_id": None,
            "evidence": evidence,
            "verdict": verdict,
        },
    }


def _benchmark_result(
    benchmark_id: str,
    observations: list[dict[str, Any]],
    *,
    snapshot_hash: str = SNAPSHOT_HASH,
    parent_benchmark_id: str | None = None,
    mode: str = "stability",
    env_name: str = "example-coding",
) -> dict[str, Any]:
    return {
        "benchmark_id": benchmark_id,
        "status": "completed",
        "mode": mode,
        "parent_benchmark_id": parent_benchmark_id,
        "asset": {
            "studio_asset_id": ASSET["id"],
            "kind": ASSET["kind"],
            "asset_id": ASSET["asset_id"],
            "name": ASSET["name"],
        },
        "snapshot_hash": snapshot_hash,
        "env_ref": {"name": env_name, "version": "v1", "task_ids": ["sum_of_squares"]},
        "budget": {"timeout_seconds": 300, "max_cost_usd": 1.5, "repeats": 3},
        "targets": [],
        "metadata": {},
        "observations": observations,
    }


def _diagnose(
    observations: list[dict[str, Any]],
    *,
    snapshot: dict[str, Any] | None = None,
    previous: dict[str, Any] | None = None,
    kernel_web_base_url: str = "http://kernel.test:8100/",
) -> dict[str, Any]:
    return build_benchmark_diagnosis(
        benchmark=_benchmark_result("bch_current", observations),
        asset=ASSET,
        snapshot=snapshot or SNAPSHOT,
        previous_benchmark=previous,
        kernel_web_base_url=kernel_web_base_url,
    )


# ============================================================================
# 1. 稳定性分层矩阵
# ============================================================================


def test_weak_model_only_matrix_and_instruction_drift_attribution() -> None:
    observations = [
        _observation(*STRONG, 0, "pass", cost_usd=0.30, duration_seconds=20.0),
        _observation(*STRONG, 1, "pass", cost_usd=0.30, duration_seconds=20.0),
        _observation(*STRONG, 2, "pass", cost_usd=0.30, duration_seconds=20.0),
        _observation(*WEAK, 0, "pass", cost_usd=0.05, duration_seconds=6.0),
        _observation(*WEAK, 1, "pass", cost_usd=0.05, duration_seconds=6.0),
        _observation(*WEAK, 2, "block", cost_usd=0.05, duration_seconds=6.0),
    ]
    diagnosis = _diagnose(observations)

    # ----- 身份 / 结构 -----
    assert diagnosis["benchmark_id"] == "bch_current"
    assert diagnosis["status"] == "completed"
    assert diagnosis["mode"] == "stability"
    assert diagnosis["asset"] == {
        "studio_asset_id": ASSET["id"],
        "kind": "skill",
        "asset_id": "demo-skill",
        "name": "Demo Skill",
    }
    assert diagnosis["snapshot_hash"] == SNAPSHOT_HASH
    assert diagnosis["parent_benchmark_id"] is None
    assert diagnosis["kernel_web_base_url"] == "http://kernel.test:8100/"
    assert set(diagnosis) == {
        "benchmark_id",
        "status",
        "mode",
        "asset",
        "snapshot_hash",
        "parent_benchmark_id",
        "kernel_web_base_url",
        "summary",
        "models",
        "script_audit",
        "attributions",
        "version_comparison",
    }

    # ----- 总体摘要 -----
    summary = diagnosis["summary"]
    assert summary["total_runs"] == 6
    assert summary["capability_runs"] == 6
    assert summary["passed_runs"] == 5
    assert summary["failed_runs"] == 1
    assert summary["infra_error_runs"] == 0
    assert summary["pass_rate"] == pytest.approx(5 / 6)
    assert summary["failure_tier"] == "weak_model_only"
    assert summary["stable_models"] == ["claude-opus-4.6"]
    assert summary["partial_models"] == ["deepseek-v4.1-flash"]
    assert summary["failing_models"] == []
    assert summary["unknown_models"] == []
    # 均分 / 耗时 / 成本：能力观测平均
    assert summary["avg_decision_score"] == pytest.approx(5 / 6)
    assert summary["avg_duration_seconds"] == pytest.approx(13.0)
    assert summary["avg_cost_usd"] == pytest.approx(0.175)

    # ----- 逐模型矩阵 -----
    models = {(entry["agent"], entry["model"]): entry for entry in diagnosis["models"]}
    strong = models[STRONG]
    weak = models[WEAK]
    assert strong["compatibility"] == "full"
    assert strong["pass_rate"] == 1.0
    assert strong["failed_gates"] == []
    assert weak["compatibility"] == "partial"
    assert weak["total_runs"] == 3
    assert weak["capability_runs"] == 3
    assert weak["passed_runs"] == 2
    assert weak["failed_runs"] == 1
    assert weak["pass_rate"] == pytest.approx(2 / 3)
    assert weak["failed_gates"] == [
        {
            "id": "excel_reconciliation_balance",
            "count": 1,
            "layer": "L2",
            "sample_detail": "Summary diff = +128.50 (expected 0.00)",
        }
    ]
    assert len(weak["runs"]) == 3
    failed_run = weak["runs"][2]
    assert failed_run["decision"] == "block"
    assert failed_run["verdict_id"].startswith("vrd_")
    # 基地址末尾斜杠不会产生双斜杠
    assert failed_run["kernel_run_url"] == (
        f"http://kernel.test:8100/runs/{failed_run['run_id']}"
    )
    assert weak["delta_vs_previous"] is None

    # ----- 脚本审计 -----
    audit = diagnosis["script_audit"]
    assert audit["declared_scripts"] == ["scripts/run.py"]
    assert audit["skill_md_chars"] == len("# Demo Skill\n")
    assert audit["estimated_skill_tokens"] == (len("# Demo Skill\n") + 3) // 4
    assert diagnosis["version_comparison"] is None

    # ----- 归因：weak_model_only → instruction_drift -----
    assert diagnosis["attributions"]
    first = diagnosis["attributions"][0]
    assert first["category"] == "instruction_drift"
    assert first["severity"] == "high"
    assert first["affected_models"] == ["deepseek-v4.1-flash"]
    assert first["gate_ids"] == ["excel_reconciliation_balance"]
    assert first["evidence_anchors"] == [
        {
            "agent": WEAK[0],
            "model": WEAK[1],
            "run_id": failed_run["run_id"],
            "attempt_id": failed_run["attempt_id"],
            "kernel_run_url": failed_run["kernel_run_url"],
        }
    ]
    assert first["suggestion"]
    assert first["acceptance_signal"]
    # 归因按严重度 / 分类优先级排序
    severities = [item["severity"] for item in diagnosis["attributions"]]
    assert severities == sorted(
        severities, key=lambda value: {"high": 0, "medium": 1, "low": 2}[value]
    )


def test_common_failure_when_no_model_fully_passes() -> None:
    observations = [
        _observation(*STRONG, 0, "pass"),
        _observation(*STRONG, 1, "block"),
        _observation(*WEAK, 0, "pass"),
        _observation(*WEAK, 1, "block"),
    ]
    diagnosis = _diagnose(observations)
    summary = diagnosis["summary"]
    assert summary["failed_runs"] == 2
    assert summary["stable_models"] == []
    assert summary["failure_tier"] == "common_failure"
    # 没有 weak_model_only 归因，也没有脚本 / 过载证据
    assert diagnosis["attributions"] == []


def test_healthy_matrix() -> None:
    observations = [
        _observation(*STRONG, 0, "pass"),
        _observation(*STRONG, 1, "pass"),
        _observation(*WEAK, 0, "pass"),
        _observation(*WEAK, 1, "pass"),
    ]
    diagnosis = _diagnose(observations)
    summary = diagnosis["summary"]
    assert summary["failure_tier"] == "healthy"
    assert summary["failed_runs"] == 0
    assert summary["pass_rate"] == 1.0
    assert summary["stable_models"] == ["claude-opus-4.6", "deepseek-v4.1-flash"]
    assert summary["partial_models"] == []
    assert diagnosis["attributions"] == []
    assert all(entry["compatibility"] == "full" for entry in diagnosis["models"])


def test_inconclusive_when_all_runs_are_infra_error() -> None:
    observations = [
        _observation(*STRONG, 0, "infra_error"),
        _observation(*STRONG, 1, "infra_error"),
        _observation(*WEAK, 0, "infra_error"),
        _observation(*WEAK, 1, "infra_error"),
    ]
    diagnosis = _diagnose(observations)
    summary = diagnosis["summary"]
    assert summary["total_runs"] == 4
    assert summary["capability_runs"] == 0
    assert summary["infra_error_runs"] == 4
    assert summary["passed_runs"] == 0
    assert summary["failed_runs"] == 0
    assert summary["pass_rate"] is None
    assert summary["avg_decision_score"] is None
    assert summary["avg_cost_usd"] is None
    assert summary["avg_duration_seconds"] is None
    assert summary["failure_tier"] == "inconclusive"
    assert summary["stable_models"] == []
    assert summary["partial_models"] == []
    assert summary["failing_models"] == []
    assert summary["unknown_models"] == ["claude-opus-4.6", "deepseek-v4.1-flash"]
    for entry in diagnosis["models"]:
        assert entry["compatibility"] == "unknown"
        assert entry["capability_runs"] == 0
        assert entry["failed_gates"] == []
        assert all(run["decision"] == "infra_error" for run in entry["runs"])
    assert diagnosis["attributions"] == []


def test_partial_infra_error_is_excluded_from_capability_denominator() -> None:
    observations = [
        _observation(*STRONG, 0, "pass"),
        _observation(*STRONG, 1, "pass"),
        _observation(*WEAK, 0, "block"),
        _observation(*WEAK, 1, "infra_error"),
    ]
    diagnosis = _diagnose(observations)
    weak = next(
        entry for entry in diagnosis["models"] if entry["model"] == WEAK[1]
    )
    assert weak["total_runs"] == 2
    assert weak["capability_runs"] == 1
    assert weak["infra_error_runs"] == 1
    assert weak["failed_runs"] == 1
    assert weak["pass_rate"] == 0.0
    assert weak["compatibility"] == "none"
    assert diagnosis["summary"]["infra_error_runs"] == 1
    assert diagnosis["summary"]["capability_runs"] == 3
    # 唯一可观测弱模型失败 + 强模型全过 → 弱模型专属
    assert diagnosis["summary"]["failure_tier"] == "weak_model_only"


# ============================================================================
# 2. 脚本审计 / prompt_overload / script_bug
# ============================================================================


def test_script_audit_and_prompt_overload() -> None:
    long_skill_md = "x" * 13_000  # ≈ 3250 tokens > 3000 阈值
    snapshot = {
        "snapshot_hash": SNAPSHOT_HASH,
        "content": {
            "files": [
                {"path": "SKILL.md", "content": long_skill_md},
                {"path": "scripts/bench.py", "content": "print(1)\n"},
                {"path": "run.sh", "content": "echo hi\n"},
                {"path": "helpers/util.ts", "content": "export {};\n"},
                {"path": "references/guide.md", "content": "# guide\n"},
                {"path": "notes.txt", "content": "plain\n"},
            ]
        },
    }
    observations = [
        _observation(*STRONG, 0, "block"),
        _observation(*WEAK, 0, "block"),
    ]
    diagnosis = _diagnose(observations, snapshot=snapshot)

    audit = diagnosis["script_audit"]
    assert audit["declared_scripts"] == [
        "helpers/util.ts",
        "run.sh",
        "scripts/bench.py",
    ]
    assert audit["skill_md_chars"] == 13_000
    assert audit["estimated_skill_tokens"] == 3_250

    overload = [
        item
        for item in diagnosis["attributions"]
        if item["category"] == "prompt_overload"
    ]
    assert len(overload) == 1
    item = overload[0]
    assert item["severity"] == "medium"
    assert "3250" in item["title"]
    assert item["affected_models"] == ["claude-opus-4.6", "deepseek-v4.1-flash"]
    assert "references/" in item["suggestion"]
    assert item["evidence_anchors"]
    # 指令过载归因应排在 instruction_drift 类（此处无）之后、且可被前端直接渲染
    assert item["acceptance_signal"]


def test_no_prompt_overload_below_threshold_even_with_failures() -> None:
    observations = [_observation(*WEAK, 0, "block")]
    diagnosis = _diagnose(observations)
    assert diagnosis["script_audit"]["estimated_skill_tokens"] <= 3000
    assert all(
        item["category"] != "prompt_overload" for item in diagnosis["attributions"]
    )


def test_script_bug_detected_from_gate_traceback() -> None:
    gates = [
        {
            "id": "runtime_artifact_readable",
            "layer": "L1",
            "status": "passed",
            "probe_certified": True,
        },
        {
            "id": "script_exit_zero",
            "layer": "L1",
            "status": "failed",
            "probe_certified": True,
            "detail": (
                "Traceback (most recent call last): File \"scripts/check.py\", "
                "line 12 -- exit code 1"
            ),
        },
    ]
    observations = [
        _observation(*WEAK, 0, "pass"),
        _observation(
            *WEAK,
            1,
            "block",
            gates=gates,
            decision_reason="L1 hard gate failed: script_exit_zero",
        ),
    ]
    diagnosis = _diagnose(observations)

    script_bug_items = [
        item for item in diagnosis["attributions"] if item["category"] == "script_bug"
    ]
    assert len(script_bug_items) == 1
    item = script_bug_items[0]
    assert item["severity"] == "high"
    assert item["affected_models"] == ["deepseek-v4.1-flash"]
    assert item["gate_ids"] == ["script_exit_zero"]
    assert "Traceback" in item["detail"]
    assert item["evidence_anchors"][0]["attempt_id"].startswith("att_")


def test_requested_changes_and_soft_findings_are_deduplicated() -> None:
    change = {
        "priority": "high",
        "area": "Summary Sheet 摊销汇总",
        "problem": "未剔除 Cancelled 合同导致多计 128.50",
        "request": "汇总前按 status != 'Cancelled' 过滤明细行",
        "acceptance_signal": "Summary 与 Detail 差额归零",
    }
    finding = {
        "id": "report_clarity",
        "layer": "L3",
        "severity": "warn",
        "detail": "第 3 节缺少异常科目说明",
        "score_hint": 78,
    }
    observations = [
        _observation(
            *STRONG, 0, "warn", soft_findings=[finding], requested_changes=[change]
        ),
        _observation(
            *WEAK, 0, "block", soft_findings=[finding], requested_changes=[change]
        ),
        _observation(
            *WEAK, 1, "block", soft_findings=[finding], requested_changes=[change]
        ),
    ]
    diagnosis = _diagnose(observations)
    titles = [item["title"] for item in diagnosis["attributions"]]
    # 相同 area/problem 与 soft finding id 只产出一条
    assert titles.count("Summary Sheet 摊销汇总") == 1
    assert titles.count("L3 软发现：report_clarity") == 1

    change_item = next(
        item
        for item in diagnosis["attributions"]
        if item["title"] == "Summary Sheet 摊销汇总"
    )
    assert change_item["category"] == "instruction_drift"
    assert change_item["severity"] == "high"
    assert change_item["affected_models"] == [
        "claude-opus-4.6",
        "deepseek-v4.1-flash",
    ]
    assert change_item["gate_ids"] == ["excel_reconciliation_balance"]
    assert len(change_item["evidence_anchors"]) == 3
    assert change_item["suggestion"] == change["request"]
    assert change_item["acceptance_signal"] == change["acceptance_signal"]

    finding_item = next(
        item
        for item in diagnosis["attributions"]
        if item["title"] == "L3 软发现：report_clarity"
    )
    assert finding_item["severity"] == "medium"
    assert finding_item["detail"] == finding["detail"]


# ============================================================================
# 3. 版本纵向对比
# ============================================================================


def test_version_comparison_flags_strong_model_regression() -> None:
    previous = _benchmark_result(
        "bch_prev",
        [
            _observation(*STRONG, 0, "pass"),
            _observation(*STRONG, 1, "pass"),
            _observation(*WEAK, 0, "block"),
            _observation(*WEAK, 1, "pass"),
        ],
        snapshot_hash=SNAPSHOT_HASH,
    )
    diagnosis = build_benchmark_diagnosis(
        benchmark=_benchmark_result(
            "bch_current",
            [
                _observation(*STRONG, 0, "block"),
                _observation(*STRONG, 1, "pass"),
                _observation(*WEAK, 0, "pass"),
                _observation(*WEAK, 1, "pass"),
            ],
        ),
        asset=ASSET,
        snapshot=SNAPSHOT,
        previous_benchmark=previous,
        kernel_web_base_url="http://kernel.test:8100",
    )

    comparison = diagnosis["version_comparison"]
    assert comparison is not None
    assert comparison["previous_benchmark_id"] == "bch_prev"
    assert comparison["previous_snapshot_hash"] == SNAPSHOT_HASH
    assert comparison["pass_rate_delta"] == pytest.approx(0.0)
    assert comparison["improved_models"] == ["deepseek-v4.1-flash"]
    # 强模型回归告警必须命中
    assert comparison["regressed_models"] == ["claude-opus-4.6"]

    models = {(entry["agent"], entry["model"]): entry for entry in diagnosis["models"]}
    strong_delta = models[STRONG]["delta_vs_previous"]
    assert strong_delta == {
        "previous_passed_runs": 2,
        "previous_total_runs": 2,
        "previous_pass_rate": 1.0,
        "pass_rate_delta": -0.5,
        "regressed": True,
    }
    weak_delta = models[WEAK]["delta_vs_previous"]
    assert weak_delta is not None
    assert weak_delta["pass_rate_delta"] == pytest.approx(0.5)
    assert weak_delta["regressed"] is False


def test_version_comparison_ignores_models_absent_from_previous() -> None:
    previous = _benchmark_result(
        "bch_prev", [_observation(*STRONG, 0, "pass")]
    )
    diagnosis = _diagnose(
        [
            _observation(*STRONG, 0, "pass"),
            _observation(*WEAK, 0, "block"),
        ],
        previous=previous,
    )
    comparison = diagnosis["version_comparison"]
    assert comparison is not None
    assert comparison["improved_models"] == []
    assert comparison["regressed_models"] == []
    weak = next(
        entry for entry in diagnosis["models"] if entry["model"] == WEAK[1]
    )
    assert weak["delta_vs_previous"] is None


# ============================================================================
# 4. HTTP 诊断接口
# ============================================================================


def _make_app(
    tmp_path: Path, *, web_dist_dir: str | None = None
) -> tuple[TestClient, StudioDB]:
    db_path = tmp_path / "skill_studio.db"
    db = StudioDB(db_path)
    settings = StudioSettings(
        db_path=str(db_path),
        kernel_web_base_url="http://kernel.test:8100",
        web_dist_dir=web_dist_dir,
    )
    app = create_app(db=db, settings=settings)
    return TestClient(app), db


def _seed_asset(db: StudioDB, *, asset_id: str = "demo-skill") -> tuple[dict[str, Any], dict[str, Any]]:
    asset = db.register_asset(
        kind="skill", asset_id=asset_id, name=f"{asset_id} skill", source_revision="rev-1"
    )
    snapshot = db.create_snapshot(asset["id"], content=SNAPSHOT["content"])
    return asset, snapshot


def _seed_benchmark(
    db: StudioDB,
    asset: dict[str, Any],
    snapshot: dict[str, Any],
    observations: list[dict[str, Any]],
    *,
    parent_benchmark_id: str | None = None,
) -> str:
    created = db.create_benchmark(
        asset_pk=asset["id"],
        snapshot_hash=snapshot["snapshot_hash"],
        request={
            "asset_id": asset["id"],
            "snapshot_hash": snapshot["snapshot_hash"],
            "targets": [],
            "env_ref": {"name": "example-coding", "version": "v1", "task_ids": []},
            "budget": {"timeout_seconds": 300, "max_cost_usd": 1.5, "repeats": 3},
            "metadata": {},
            "mode": "stability",
            "async_mode": False,
        },
        mode="stability",
        parent_benchmark_id=parent_benchmark_id,
    )
    benchmark_id = created["benchmark_id"]
    result = _benchmark_result(
        benchmark_id,
        observations,
        snapshot_hash=snapshot["snapshot_hash"],
        parent_benchmark_id=parent_benchmark_id,
    )
    db.complete_benchmark(benchmark_id, result)
    return benchmark_id


def test_diagnosis_endpoint_409_when_benchmark_running(tmp_path: Path) -> None:
    http, db = _make_app(tmp_path)
    asset, snapshot = _seed_asset(db)
    record = db.create_benchmark(
        asset_pk=asset["id"],
        snapshot_hash=snapshot["snapshot_hash"],
        request={"targets": []},
        mode="stability",
    )
    response = http.get(f"/v1/benchmarks/{record['benchmark_id']}/diagnosis")
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "benchmark_not_completed"
    assert record["benchmark_id"] in error["message"]


def test_diagnosis_endpoint_404_for_unknown_benchmark(tmp_path: Path) -> None:
    http, _db = _make_app(tmp_path)
    response = http.get("/v1/benchmarks/bch_missing/diagnosis")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "benchmark_not_found"


def test_diagnosis_endpoint_200_and_resolves_parent_benchmark_id(
    tmp_path: Path,
) -> None:
    http, db = _make_app(tmp_path)
    asset, v1 = _seed_asset(db)
    v1_benchmark = _seed_benchmark(
        db,
        asset,
        v1,
        [
            _observation(*STRONG, 0, "pass"),
            _observation(*WEAK, 0, "block"),
        ],
    )
    v2 = db.create_snapshot(
        asset["id"],
        content={
            "files": [
                {"path": "SKILL.md", "content": "# Demo Skill v2\n"},
                {"path": "scripts/run.py", "content": "print('v2')\n"},
            ]
        },
        parent_snapshot_hash=v1["snapshot_hash"],
        note="v2 修复弱模型漏步骤",
    )
    v2_benchmark = _seed_benchmark(
        db,
        asset,
        v2,
        [
            _observation(*STRONG, 0, "pass"),
            _observation(*WEAK, 0, "pass"),
        ],
        parent_benchmark_id=v1_benchmark,
    )

    response = http.get(f"/v1/benchmarks/{v2_benchmark}/diagnosis")
    assert response.status_code == 200, response.text
    diagnosis = response.json()
    assert diagnosis["benchmark_id"] == v2_benchmark
    assert diagnosis["parent_benchmark_id"] == v1_benchmark
    assert diagnosis["summary"]["failure_tier"] == "healthy"
    assert diagnosis["kernel_web_base_url"] == "http://kernel.test:8100"
    comparison = diagnosis["version_comparison"]
    assert comparison is not None
    assert comparison["previous_benchmark_id"] == v1_benchmark
    assert comparison["previous_snapshot_hash"] == v1["snapshot_hash"]
    assert comparison["improved_models"] == ["deepseek-v4.1-flash"]
    assert comparison["regressed_models"] == []
    weak = next(
        entry for entry in diagnosis["models"] if entry["model"] == WEAK[1]
    )
    assert weak["delta_vs_previous"]["previous_pass_rate"] == 0.0
    assert weak["delta_vs_previous"]["pass_rate_delta"] == 1.0


def test_diagnosis_endpoint_resolves_previous_by_parent_snapshot_hash(
    tmp_path: Path,
) -> None:
    http, db = _make_app(tmp_path)
    asset, v1 = _seed_asset(db)
    v1_benchmark = _seed_benchmark(
        db, asset, v1, [_observation(*WEAK, 0, "block")]
    )
    v2 = db.create_snapshot(
        asset["id"],
        content={
            "files": [
                {"path": "SKILL.md", "content": "# Demo Skill v2\n"},
                {"path": "scripts/run.py", "content": "print('v2')\n"},
            ]
        },
        parent_snapshot_hash=v1["snapshot_hash"],
    )
    v2_benchmark = _seed_benchmark(
        db, asset, v2, [_observation(*WEAK, 0, "pass")]
    )

    diagnosis = http.get(f"/v1/benchmarks/{v2_benchmark}/diagnosis").json()
    assert diagnosis["parent_benchmark_id"] is None
    assert diagnosis["version_comparison"] is not None
    assert diagnosis["version_comparison"]["previous_benchmark_id"] == v1_benchmark
    assert diagnosis["version_comparison"]["improved_models"] == [
        "deepseek-v4.1-flash"
    ]


# ============================================================================
# 5. 静态 SPA 托管
# ============================================================================


def test_static_spa_fallback_serving(tmp_path: Path) -> None:
    dist = tmp_path / "web_dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><body><div id=root>SPA-INDEX</div></body></html>",
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text("console.log('spa');\n", encoding="utf-8")

    http, _db = _make_app(tmp_path, web_dist_dir=str(dist))

    # 1) 根路径回落到 index.html
    response = http.get("/")
    assert response.status_code == 200
    assert "SPA-INDEX" in response.text
    assert response.headers["content-type"].startswith("text/html")

    # 2) 静态资源按文件真实返回
    asset_response = http.get("/assets/app.js")
    assert asset_response.status_code == 200
    assert "console.log('spa')" in asset_response.text

    # 3) 前端深层路由（/benchmarks/:id）回落到 index.html
    deep = http.get("/benchmarks/bch_any")
    assert deep.status_code == 200
    assert "SPA-INDEX" in deep.text

    # 4) API / 健康检查 / OpenAPI 永远优先，绝不回落到 index.html
    health = http.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    missing_api = http.get("/v1/does-not-exist")
    assert missing_api.status_code == 404
    assert "SPA-INDEX" not in missing_api.text
    assert missing_api.json()["error"]["code"] == "not_found"

    docs = http.get("/openapi.json")
    assert docs.status_code == 200
    assert "/v1/benchmarks/{benchmark_id}/diagnosis" in docs.json()["paths"]

    # 5) 静态托管不应污染 API 路由（诊断接口仍可用）
    asset_record, snapshot = _seed_asset(_db)
    benchmark_id = _seed_benchmark(
        _db,
        asset_record,
        snapshot,
        [_observation(*WEAK, 0, "pass")],
    )
    api = http.get(f"/v1/benchmarks/{benchmark_id}/diagnosis")
    assert api.status_code == 200
    assert api.json()["benchmark_id"] == benchmark_id


def test_no_spa_mount_without_index_html(tmp_path: Path) -> None:
    empty_dist = tmp_path / "empty_dist"
    empty_dist.mkdir()
    http, _db = _make_app(tmp_path, web_dist_dir=str(empty_dist))
    # 未配置有效 index.html 时不注册 catch-all，未知路径保持原生 404
    assert http.get("/benchmarks/bch_any").status_code == 404
    assert http.get("/healthz").status_code == 200