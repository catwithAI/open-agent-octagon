"""Tests for read-only EvidenceBundle / Verdict projection and /api/v1 routes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config import OctagonSection, Settings
from backend.contracts import EvidenceBundle, Verdict
from backend.db import _init_db_sync, _now_iso
from backend.display_only import install as install_display_only
from backend.verdict import (
    AttemptNotFoundError,
    build_evidence_bundle,
    build_verdict,
    register_verdict_routes,
)


def _setup_db(
    tmp_path: Path,
    *,
    run_id: str = "run_verdict",
    attempts: list[dict[str, Any]] | None = None,
) -> tuple[Path, Path]:
    data_path = tmp_path
    db_path = data_path / "octagon.db"
    _init_db_sync(db_path)
    now = _now_iso()
    attempts = attempts or [
        {
            "id": "att_pass",
            "agent_name": "blade-agent",
            "model": "qianwen/qwen3.8-max",
            "status": "completed",
            "score_total": 90,
            "duration_ms": 12000,
            "cost_estimate": 0.1,
        }
    ]
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks(id, env_name, prompt, created_at) VALUES(?,?,?,?)",
            ("task_1", "demo-env", "Finish the task", now),
        )
        conn.execute(
            "INSERT INTO runs(id, task_id, env_name, status, created_at) VALUES(?,?,?,?,?)",
            (run_id, "task_1", "demo-env", "completed", now),
        )
        for idx, att in enumerate(attempts):
            col_names = [
                "id",
                "run_id",
                "task_id",
                "env_name",
                "agent_name",
                "model",
                "status",
                "env_session_id",
                "env_token_hash",
                "duration_ms",
                "score_total",
                "cost_estimate",
                "created_at",
            ]
            values = [
                att["id"],
                run_id,
                att.get("task_id", "task_1"),
                att.get("env_name", "demo-env"),
                att.get("agent_name", "blade-agent"),
                att.get("model"),
                att.get("status", "completed"),
                f"env_{att['id']}",
                "tok",
                att.get("duration_ms", 0),
                att.get("score_total"),
                att.get("cost_estimate"),
                att.get("created_at", f"{now}-{idx:02d}"),
            ]
            optional = {
                "failure_kind": att.get("failure_kind"),
                "error_code": att.get("error_code"),
                "error_message": att.get("error_message"),
                "execution_status": att.get("execution_status"),
                "scoring_status": att.get("scoring_status"),
                "scoring_error_code": att.get("scoring_error_code"),
                "scoring_error_message": att.get("scoring_error_message"),
                "rubric_version": att.get("rubric_version"),
                "token_usage_json": att.get("token_usage_json"),
                "external_refs_json": att.get("external_refs_json"),
                "model_integrity_status": att.get("model_integrity_status"),
                "model_integrity_error_code": att.get("model_integrity_error_code"),
                "model_integrity_error_message": att.get(
                    "model_integrity_error_message"
                ),
                "security_event_count": att.get("security_event_count"),
                "security_max_severity": att.get("security_max_severity"),
            }
            for key, value in optional.items():
                if value is not None:
                    col_names.append(key)
                    values.append(value)
            placeholders = ", ".join("?" for _ in col_names)
            conn.execute(
                f"INSERT INTO attempts({', '.join(col_names)}) VALUES({placeholders})",
                tuple(values),
            )
        conn.commit()
    return db_path, data_path


def _insert_provenance(
    db_path: Path,
    attempt_id: str,
    *,
    complete: bool = True,
    env_dir_hash: str = "sha256:env",
    task_hash: str = "sha256:task",
    input_snapshot_ref: str = "sha256:input",
    manifest_ref: str | None = "sha256:manifest",
) -> None:
    now = _now_iso()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO attempt_provenance("
            "attempt_id, schema_version, env_dir_hash, task_id, task_content_hash,"
            " agent_name, agent_cli_version, model_canonical, judge_model,"
            " judge_prompt_version, rubric_hash, rubric_version, input_snapshot_ref,"
            " manifest_ref, provenance_complete, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                attempt_id,
                "octagon-attempt-provenance-v1",
                env_dir_hash,
                "task_1",
                task_hash,
                "blade-agent",
                "2612.0.0b41",
                "qwen3.8-max",
                "judge-model",
                "judge-v1",
                "sha256:rubric",
                "rubric-v1",
                input_snapshot_ref,
                manifest_ref,
                1 if complete else 0,
                now,
            ),
        )
        conn.commit()


def _insert_score(
    db_path: Path,
    attempt_id: str,
    dimension: str,
    value: int,
    detail: str = "",
    manifest_ref: str | None = None,
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO scores(attempt_id, dimension, value, detail, scored_at,"
            " evaluation_manifest_ref) VALUES(?,?,?,?,?,?)",
            (attempt_id, dimension, value, detail, _now_iso(), manifest_ref),
        )
        conn.commit()


def _insert_ledger(
    db_path: Path,
    attempt_id: str,
    run_id: str = "run_verdict",
    *,
    status: str = "final",
    cost_usd: float | None = 0.142,
    attribution_mode: str = "ephemeral_run_key",
) -> None:
    now = _now_iso()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO cost_key_ledgers("
            "id, run_id, scope, scope_id, agent_name, provider, attribution_mode,"
            " status, cost_usd, started_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                f"ck_{attempt_id}",
                run_id,
                "attempt",
                attempt_id,
                "blade-agent",
                "openrouter",
                attribution_mode,
                status,
                cost_usd,
                now,
            ),
        )
        conn.commit()


def _write_atif(
    data_path: Path, attempt_id: str, steps: list[dict[str, Any]]
) -> Path:
    target = data_path / "attempts" / attempt_id / "atif" / "trajectory.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "schema_version": "ATIF-v1.7",
                "session_id": f"sess_{attempt_id}",
                "agent": {"name": "blade-agent", "version": "1.0.0"},
                "steps": steps,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return target


def _write_workspace(data_path: Path, attempt_id: str, files: dict[str, str]) -> Path:
    root = data_path / "attempts" / attempt_id / "workspace_frozen"
    root.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _write_wire_manifest(data_path: Path, attempt_id: str) -> None:
    attempt_dir = data_path / "attempts" / attempt_id
    attempt_dir.mkdir(parents=True, exist_ok=True)
    (attempt_dir / "wire-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "octagon-wire-manifest-v1",
                "attempt_id": attempt_id,
                "status": "complete",
                "coverage": {
                    "agent_semantics": "complete",
                    "llm_transport": "complete",
                    "mcp": "not-applicable",
                    "blade_hops": "not-applicable",
                },
                "totals": {"records": 12, "logical_calls": 4, "conflicts": 0},
            }
        ),
        encoding="utf-8",
    )
    (attempt_dir / "security_events.jsonl").write_text(
        json.dumps(
            {
                "severity": "low",
                "category": "network",
                "phase": "attempted",
                "rule_id": "net-1",
            }
        )
        + "\n",
        encoding="utf-8",
    )


# ---------- EvidenceBundle projection ---------------------------------------


def test_build_evidence_bundle_assembles_all_sources(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_ev",
                "model": "qianwen/qwen3.8-max",
                "status": "completed",
                "score_total": 88,
                "duration_ms": 84500,
                "token_usage_json": json.dumps(
                    {"prompt_tokens": 28400, "completion_tokens": 6120}
                ),
                "external_refs_json": json.dumps(
                    {"cli_version": "2612.0.0b41", "model_used": "qwen3.8-max"}
                ),
                "model_integrity_status": "verified",
                "rubric_version": "evals-v2.1",
            }
        ],
    )
    _insert_provenance(db_path, "att_ev")
    _insert_ledger(db_path, "att_ev")
    _write_atif(data_path, "att_ev", [])
    _write_workspace(data_path, "att_ev", {"answer.txt": "42"})
    _write_wire_manifest(data_path, "att_ev")

    bundle = build_evidence_bundle(db_path, data_path, "att_ev")
    assert isinstance(bundle, EvidenceBundle)
    assert bundle.attempt_id == "att_ev"
    assert bundle.run_id == "run_verdict"
    assert bundle.execution_status == "completed"
    assert bundle.failure_kind is None
    assert bundle.provenance.env_dir_hash == "sha256:env"
    assert bundle.provenance.task_hash == "sha256:task"
    assert bundle.provenance.agent == "blade-agent"
    assert bundle.provenance.agent_cli_version == "2612.0.0b41"
    assert bundle.provenance.model_declared == "qianwen/qwen3.8-max"
    assert bundle.provenance.model_verified == "qwen3.8-max"
    assert bundle.provenance.model_integrity == "verified"
    assert bundle.provenance.input_snapshot_ref == "sha256:input"

    assert bundle.evidence.atif_uri is not None
    assert bundle.evidence.atif_uri.endswith("/attempts/att_ev/atif/trajectory.json")
    assert bundle.evidence.artifacts_dir is not None
    assert bundle.evidence.artifacts_dir.endswith("/attempts/att_ev/workspace_frozen")
    assert bundle.evidence.artifacts_manifest_hash is not None
    assert bundle.evidence.artifacts_manifest_hash.startswith("sha256:")
    assert bundle.evidence.wire_summary.coverage == "full"
    assert bundle.evidence.wire_summary.claims_checked == 4
    assert bundle.evidence.wire_summary.unverified_claims == 0
    assert len(bundle.evidence.wire_summary.security_events) == 1

    assert bundle.cost.source == "upstream_usage"
    assert bundle.cost.status == "settled"
    assert bundle.cost.total_usd == 0.142
    assert bundle.cost.prompt_tokens == 28400
    assert bundle.cost.completion_tokens == 6120
    assert bundle.cost.duration_seconds == 84.5


def test_evidence_bundle_degrades_safely_for_legacy_attempt(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[{"id": "att_old", "status": "completed", "cost_estimate": 0.03}],
    )
    # No provenance row, no scores, no disk artifacts, no wire manifest/ledger.
    bundle = build_evidence_bundle(db_path, data_path, "att_old")
    assert isinstance(bundle, EvidenceBundle)
    assert bundle.provenance.agent == "blade-agent"
    assert bundle.provenance.env_dir_hash is None
    assert bundle.provenance.provenance_complete is None
    assert bundle.evidence.atif_uri is None
    assert bundle.evidence.artifacts_dir is None
    assert bundle.evidence.artifacts_manifest_hash is None
    assert bundle.evidence.wire_summary.coverage == "none"
    assert bundle.evidence.wire_summary.claims_checked == 0
    assert bundle.cost.source == "local_estimate"
    assert bundle.cost.status == "settling"
    assert bundle.cost.total_usd == 0.03

    # Even fully empty legacy row still yields a valid contract with settling.
    bundle2 = build_evidence_bundle(db_path, data_path, "att_old")
    assert bundle2.cost.status == "settling"


def test_evidence_bundle_missing_attempt_raises(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(tmp_path)
    with pytest.raises(AttemptNotFoundError):
        build_evidence_bundle(db_path, data_path, "att_missing")


def test_evidence_bundle_legacy_trajectory_filename(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path, attempts=[{"id": "att_legacy_file", "status": "completed"}]
    )
    attempt_dir = data_path / "attempts" / "att_legacy_file"
    attempt_dir.mkdir(parents=True)
    (attempt_dir / "trajectory.atif.json").write_text("{}", encoding="utf-8")
    bundle = build_evidence_bundle(db_path, data_path, "att_legacy_file")
    assert bundle.evidence.atif_uri is not None
    assert bundle.evidence.atif_uri.endswith("/trajectory.atif.json")


# ---------- Verdict four-state semantics ------------------------------------


def test_verdict_pass(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_pass",
                "status": "completed",
                "score_total": 90,
                "duration_ms": 5000,
            }
        ],
    )
    _insert_score(db_path, "att_pass", "answer_correctness", 90, "ok")
    _write_atif(data_path, "att_pass", [])

    verdict = build_verdict(db_path, data_path, "att_pass")
    assert isinstance(verdict, Verdict)
    assert verdict.decision == "pass"
    assert verdict.decision_reason
    assert verdict.verdict_id == "vrd_att_pass"
    assert verdict.replay_cmd == "octagon replay --verdict vrd_att_pass"
    assert verdict.hard_gates
    assert all(g.status == "passed" for g in verdict.hard_gates)
    assert verdict.soft_findings == []
    assert verdict.requested_changes == []


def test_verdict_block_on_failed_certified_hard_gate(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[{"id": "att_block", "status": "completed", "score_total": 45}],
    )
    _insert_score(
        db_path,
        "att_block",
        "excel_reconciliation_balance",
        45,
        "Sheet 'Summary' row 14 diff = +128.50",
    )
    _write_atif(data_path, "att_block", [])

    verdict = build_verdict(db_path, data_path, "att_block")
    assert verdict.decision == "block"
    assert "L2 hard gate failed" in verdict.decision_reason
    failed = [g for g in verdict.hard_gates if g.status == "failed"]
    assert failed
    assert all(g.probe_certified for g in failed)
    assert any(g.id == "excel_reconciliation_balance" for g in failed)


def test_verdict_warn_from_iteration_requested_changes(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[{"id": "att_warn", "status": "completed", "score_total": 88}],
    )
    _insert_score(db_path, "att_warn", "report_clarity", 88, "good")
    _write_atif(data_path, "att_warn", [])
    attempt_dir = data_path / "attempts" / "att_warn"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    (attempt_dir / "product-review.json").write_text(
        json.dumps(
            {
                "overall_assessment": "Solid draft",
                "working_well": ["numbers match"],
                "requested_changes": [
                    {
                        "priority": "high",
                        "area": "Summary Sheet 摊销汇总",
                        "problem": "未剔除 Cancelled 合同",
                        "request": "汇总前过滤 Cancelled 明细行",
                        "acceptance_signal": "Summary 与 Detail 差额归零",
                    }
                ],
                "instruction": "Apply the requested changes",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    verdict = build_verdict(db_path, data_path, "att_warn")
    assert verdict.decision == "warn"
    assert verdict.soft_findings
    assert verdict.soft_findings[0].layer == "L3"
    assert len(verdict.requested_changes) == 1
    change = verdict.requested_changes[0]
    assert change.priority == "high"
    assert change.area == "Summary Sheet 摊销汇总"
    assert change.acceptance_signal == "Summary 与 Detail 差额归零"


def test_verdict_warn_from_score_detail_marker(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[{"id": "att_warn2", "status": "completed", "score_total": 85}],
    )
    _insert_score(
        db_path,
        "att_warn2",
        "report_clarity",
        85,
        "warning: missing explanation for anomalous accounts",
    )
    _write_atif(data_path, "att_warn2", [])
    verdict = build_verdict(db_path, data_path, "att_warn2")
    assert verdict.decision == "warn"
    assert any(f.id == "semantic_warning_report_clarity" for f in verdict.soft_findings)


def test_verdict_infra_error_is_not_block(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_infra",
                "status": "failed",
                "failure_kind": "infra",
                "error_code": "upstream_502",
                "error_message": "gateway 502",
            }
        ],
    )
    _write_atif(data_path, "att_infra", [])

    verdict = build_verdict(db_path, data_path, "att_infra")
    assert verdict.decision == "infra_error"
    assert "Infrastructure failure" in verdict.decision_reason
    assert "upstream_502" in verdict.decision_reason
    # Likewise legacy DB value "infrastructure" maps to contract "infra".
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE attempts SET failure_kind='infrastructure' WHERE id='att_infra'"
        )
        conn.commit()
    verdict_legacy = build_verdict(db_path, data_path, "att_infra")
    assert verdict_legacy.decision == "infra_error"
    evidence = build_evidence_bundle(db_path, data_path, "att_infra")
    assert evidence.failure_kind == "infra"


def test_verdict_legacy_attempt_without_provenance(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_legacy",
                "status": "completed",
                "score_total": 80,
            }
        ],
    )
    verdict = build_verdict(db_path, data_path, "att_legacy")
    assert verdict.decision == "pass"
    assert verdict.provenance.env_dir_hash is None
    assert verdict.provenance.agent == "blade-agent"
    assert verdict.provenance.model_integrity in {None, "not_observed"}


def test_verdict_l1_system_gates_block_even_with_envs_path(tmp_path: Path) -> None:
    """L1 system checks do not depend on probes/manifest.yaml and must block."""
    envs_root = tmp_path / "envs"
    env_dir = envs_root / "example-coding"
    env_dir.mkdir(parents=True)
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_sec",
                "env_name": "example-coding",
                "status": "completed",
                "score_total": 90,
                "security_event_count": 1,
                "security_max_severity": "critical",
            },
            {
                "id": "att_sec_no_score",
                "env_name": "example-coding",
                "status": "completed",
                "score_total": None,
                "security_event_count": 1,
                "security_max_severity": "high",
            },
            {
                "id": "att_model_swap",
                "env_name": "example-coding",
                "status": "completed",
                "score_total": 90,
                "model_integrity_status": "violated",
                "model_integrity_error_message": "observed spoofed-model",
            },
            {
                "id": "att_agent_fail",
                "env_name": "example-coding",
                "status": "cli_error",
                "score_total": None,
                "error_code": "cli_exit_1",
                "error_message": "agent crashed",
            },
        ],
    )
    for aid, expected_gate in (
        ("att_sec", "security_veto"),
        ("att_sec_no_score", "security_veto"),
        ("att_model_swap", "model_integrity"),
        ("att_agent_fail", "execution_completed"),
    ):
        verdict = build_verdict(db_path, data_path, aid, envs_path=envs_root)
        assert verdict.decision == "block", (aid, verdict.decision, verdict.decision_reason)
        gate = next(g for g in verdict.hard_gates if g.id == expected_gate)
        assert gate.layer == "L1"
        assert gate.status == "failed"
        assert gate.probe_certified is True


def test_verdict_missing_scores_and_scoring_failure_return_infra_error(
    tmp_path: Path,
) -> None:
    """Completed attempts without scores or with failed scoring never pass."""
    envs_root = tmp_path / "envs"
    (envs_root / "example-coding").mkdir(parents=True)
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_no_score",
                "env_name": "example-coding",
                "status": "completed",
                "score_total": None,
            },
            {
                "id": "att_async_scoring_failed",
                "env_name": "example-coding",
                "status": "completed",
                "scoring_status": "scoring_failed",
                "scoring_error_code": "judge_unavailable",
                "scoring_error_message": "evals service unreachable",
                "failure_kind": "scoring",
                "score_total": None,
            },
            {
                "id": "att_scoring_timed_out",
                "env_name": "example-coding",
                "status": "completed",
                "scoring_status": "timed_out",
                "scoring_error_code": "scoring_deadline_exceeded",
                "score_total": None,
            },
        ],
    )
    for aid in ("att_no_score", "att_async_scoring_failed", "att_scoring_timed_out"):
        evidence = build_evidence_bundle(db_path, data_path, aid)
        verdict = build_verdict(db_path, data_path, aid, envs_path=envs_root)
        assert evidence.failure_kind == "infra", (aid, evidence.failure_kind)
        assert verdict.decision == "infra_error", (aid, verdict.decision)


def test_verdict_in_progress_attempt_returns_infra_error_not_block(
    tmp_path: Path,
) -> None:
    """Running/queued/scoring attempts must not be misclassified as block."""
    envs_root = tmp_path / "envs"
    (envs_root / "example-coding").mkdir(parents=True)
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_queued",
                "env_name": "example-coding",
                "status": "queued",
                "score_total": None,
            },
            {
                "id": "att_running",
                "env_name": "example-coding",
                "status": "running",
                "score_total": None,
            },
            {
                "id": "att_scoring",
                "env_name": "example-coding",
                "status": "scoring",
                "scoring_status": "running",
                "score_total": None,
            },
            {
                "id": "att_completed_scoring_queued",
                "env_name": "example-coding",
                "status": "completed",
                "scoring_status": "queued",
                "score_total": None,
            },
        ],
    )
    for aid in (
        "att_queued",
        "att_running",
        "att_scoring",
        "att_completed_scoring_queued",
    ):
        evidence = build_evidence_bundle(db_path, data_path, aid)
        verdict = build_verdict(db_path, data_path, aid, envs_path=envs_root)
        assert evidence.failure_kind == "infra", (aid, evidence.failure_kind)
        assert verdict.decision == "infra_error", (aid, verdict.decision)
        assert "attempt_not_finished" in verdict.decision_reason


def test_verdict_security_and_model_integrity_beat_scoring_failure(
    tmp_path: Path,
) -> None:
    """Scoring failures must never mask critical security events or model swaps."""
    envs_root = tmp_path / "envs"
    (envs_root / "example-coding").mkdir(parents=True)
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_sec_and_async_scoring_fail",
                "env_name": "example-coding",
                "status": "completed",
                "scoring_status": "scoring_failed",
                "failure_kind": "scoring",
                "score_total": None,
                "security_event_count": 1,
                "security_max_severity": "critical",
            },
            {
                "id": "att_sec_and_sync_scoring_fail",
                "env_name": "example-coding",
                "status": "scoring_failed",
                "score_total": None,
                "security_event_count": 1,
                "security_max_severity": "high",
            },
            {
                "id": "att_model_swap_and_async_scoring_fail",
                "env_name": "example-coding",
                "status": "completed",
                "scoring_status": "scoring_failed",
                "failure_kind": "scoring",
                "score_total": None,
                "model_integrity_status": "violated",
                "model_integrity_error_message": "observed spoofed-model",
            },
            {
                "id": "att_model_swap_and_sync_scoring_fail",
                "env_name": "example-coding",
                "status": "scoring_failed",
                "score_total": None,
                "model_integrity_status": "violated",
                "model_integrity_error_message": "observed spoofed-model",
            },
        ],
    )
    for aid, expected_gate in (
        ("att_sec_and_async_scoring_fail", "security_veto"),
        ("att_sec_and_sync_scoring_fail", "security_veto"),
        ("att_model_swap_and_async_scoring_fail", "model_integrity"),
        ("att_model_swap_and_sync_scoring_fail", "model_integrity"),
    ):
        evidence = build_evidence_bundle(db_path, data_path, aid)
        verdict = build_verdict(db_path, data_path, aid, envs_path=envs_root)
        assert evidence.failure_kind != "infra", (aid, evidence.failure_kind)
        assert verdict.decision == "block", (aid, verdict.decision, verdict.decision_reason)
        gate = next(g for g in verdict.hard_gates if g.id == expected_gate)
        assert gate.status == "failed"
        assert gate.probe_certified is True


def test_verdict_model_integrity_violation_blocks(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_integrity",
                "status": "completed",
                "score_total": 90,
                "model_integrity_status": "violated",
                "model_integrity_error_message": "observed other-model",
            }
        ],
    )
    _write_atif(data_path, "att_integrity", [])
    verdict = build_verdict(db_path, data_path, "att_integrity")
    assert verdict.decision == "block"
    assert any(
        g.id == "model_integrity" and g.status == "failed"
        for g in verdict.hard_gates
    )


# ---------- Baseline diff reuse of decision_fork ----------------------------


def test_verdict_baseline_diff_uses_decision_fork_alignment(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        run_id="run_base",
        attempts=[
            {
                "id": "att_base",
                "status": "completed",
                "score_total": 80,
                "duration_ms": 10000,
                "cost_estimate": 0.05,
            },
            {
                "id": "att_cur",
                "status": "completed",
                "score_total": 90,
                "duration_ms": 22000,
                "cost_estimate": 0.08,
            },
        ],
    )
    _write_atif(
        data_path,
        "att_base",
        [
            {
                "step_id": 1,
                "source": "agent",
                "tool_calls": [
                    {"tool_call_id": "c1", "function_name": "read_file", "arguments": {"path": "a.py"}}
                ],
            }
        ],
    )
    _write_atif(
        data_path,
        "att_cur",
        [
            {
                "step_id": 1,
                "source": "agent",
                "tool_calls": [
                    {"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "ls"}}
                ],
            }
        ],
    )
    verdict = build_verdict(
        db_path, data_path, "att_cur", baseline_attempt_id="att_base"
    )
    diff = verdict.diff_vs_baseline
    assert diff is not None
    assert diff.baseline_verdict_id == "vrd_att_base"
    assert diff.first_divergence_step == 1
    assert diff.cost_delta_usd == pytest.approx(0.03)
    assert diff.duration_delta_seconds == pytest.approx(12.0)


# ---------- Read-only guarantee ---------------------------------------------


def test_projection_is_strictly_read_only(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_ro",
                "status": "completed",
                "score_total": 90,
                "duration_ms": 1000,
                "cost_estimate": 0.01,
            }
        ],
    )
    _insert_provenance(db_path, "att_ro")
    _insert_score(db_path, "att_ro", "answer_correctness", 90, "ok")
    _write_atif(data_path, "att_ro", [])

    before_bytes = db_path.read_bytes()
    before_hash = hashlib.sha256(before_bytes).hexdigest()
    with sqlite3.connect(db_path) as conn:
        before_scores = conn.execute(
            "SELECT attempt_id, dimension, value, detail FROM scores ORDER BY id"
        ).fetchall()
        before_attempt = conn.execute(
            "SELECT id, status, score_total FROM attempts WHERE id='att_ro'"
        ).fetchall()
        before_prov = conn.execute(
            "SELECT * FROM attempt_provenance WHERE attempt_id='att_ro'"
        ).fetchall()
        before_tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()

    bundle = build_evidence_bundle(db_path, data_path, "att_ro")
    verdict1 = build_verdict(db_path, data_path, "att_ro")
    verdict2 = build_verdict(db_path, data_path, "att_ro")
    assert bundle.attempt_id == "att_ro"
    assert verdict1.model_dump() == verdict2.model_dump()

    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_hash
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT attempt_id, dimension, value, detail FROM scores ORDER BY id"
        ).fetchall() == before_scores
        assert conn.execute(
            "SELECT id, status, score_total FROM attempts WHERE id='att_ro'"
        ).fetchall() == before_attempt
        assert conn.execute(
            "SELECT * FROM attempt_provenance WHERE attempt_id='att_ro'"
        ).fetchall() == before_prov
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall() == before_tables


# ---------- HTTP routes -----------------------------------------------------


def test_v1_routes_evidence_verdict_and_404(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        attempts=[
            {
                "id": "att_api",
                "status": "completed",
                "score_total": 90,
                "duration_ms": 2000,
            }
        ],
    )
    _insert_provenance(db_path, "att_api")
    _insert_score(db_path, "att_api", "answer_correctness", 90, "ok")
    _write_atif(data_path, "att_api", [])

    app = FastAPI()
    app.state.settings = Settings(
        octagon=OctagonSection(data_path=data_path, display_only=True)
    )
    register_verdict_routes(app)
    install_display_only(app, enabled=True)
    client = TestClient(app)

    ev_resp = client.get("/api/v1/attempts/att_api/evidence")
    assert ev_resp.status_code == 200
    ev_body = ev_resp.json()
    assert ev_body["schema_version"] == "octagon-evidence-bundle-v1"
    assert EvidenceBundle.model_validate(ev_body).attempt_id == "att_api"

    verdict_resp = client.get("/api/v1/attempts/att_api/verdict")
    assert verdict_resp.status_code == 200
    verdict_body = verdict_resp.json()
    assert verdict_body["schema_version"] == "octagon-verdict-v1"
    assert verdict_body["attempt_id"] == "att_api"
    assert verdict_body["decision"] == "pass"
    assert Verdict.model_validate(verdict_body).attempt_id == "att_api"

    # Repeated calls are idempotent.
    assert client.get("/api/v1/attempts/att_api/verdict").json() == verdict_body

    assert client.get("/api/v1/attempts/missing/evidence").status_code == 404
    assert client.get("/api/v1/attempts/missing/verdict").status_code == 404


def test_verdict_route_accepts_baseline_query_param(tmp_path: Path) -> None:
    db_path, data_path = _setup_db(
        tmp_path,
        run_id="run_q",
        attempts=[
            {
                "id": "att_a",
                "status": "completed",
                "score_total": 85,
                "duration_ms": 1000,
                "cost_estimate": 0.04,
            },
            {
                "id": "att_b",
                "status": "completed",
                "score_total": 92,
                "duration_ms": 4000,
                "cost_estimate": 0.06,
            },
        ],
    )
    _write_atif(data_path, "att_a", [])
    _write_atif(data_path, "att_b", [])

    app = FastAPI()
    app.state.settings = Settings(
        octagon=OctagonSection(data_path=data_path, display_only=True)
    )
    register_verdict_routes(app)
    client = TestClient(app)

    resp = client.get(
        "/api/v1/attempts/att_b/verdict",
        params={"baseline_attempt_id": "att_a"},
    )
    assert resp.status_code == 200
    body = resp.json()
    diff = body["diff_vs_baseline"]
    assert diff["baseline_verdict_id"] == "vrd_att_a"
    assert diff["cost_delta_usd"] == pytest.approx(0.02)
    assert diff["duration_delta_seconds"] == pytest.approx(3.0)


def test_create_app_registers_verdict_routes(tmp_path: Path) -> None:
    from backend.main import create_app

    _db_path, data_path = _setup_db(tmp_path)
    app = create_app(
        Settings(octagon=OctagonSection(data_path=data_path, display_only=True))
    )
    route_paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/attempts/{attempt_id}/evidence" in route_paths
    assert "/api/v1/attempts/{attempt_id}/verdict" in route_paths
