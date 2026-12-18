"""Tests for Decision Fork Diff engine & read-only FastAPI endpoint."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config import OctagonSection, Settings
from backend.db import _init_db_sync, _now_iso
from backend.decision_fork import (
    compute_decision_forks,
    load_attempt_attribution,
    load_attempt_steps,
    load_run_pairwise,
    register_routes,
)
from backend.display_only import install as install_display_only


def _setup_run_db(
    tmp_path: Path,
    *,
    run_id: str = "run_demo",
    attempts: list[dict] | None = None,
) -> tuple[Path, Path]:
    data_path = tmp_path
    db_path = data_path / "octagon.db"
    _init_db_sync(db_path)
    now = _now_iso()
    attempts = attempts or [
        {
            "id": "att_a",
            "agent_name": "claude-code",
            "model": "claude-sonnet-4",
            "status": "completed",
            "score_total": 75,
            "duration_ms": 12000,
            "cost_estimate": 0.08,
        },
        {
            "id": "att_b",
            "agent_name": "codex",
            "model": "gpt-5",
            "status": "completed",
            "score_total": 95,
            "duration_ms": 9500,
            "cost_estimate": 0.05,
        },
    ]
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks(id, env_name, prompt, created_at) VALUES(?,?,?,?)",
            ("task_1", "demo-env", "Fix the bug", now),
        )
        conn.execute(
            "INSERT INTO runs(id, task_id, env_name, status, created_at) VALUES(?,?,?,?,?)",
            (run_id, "task_1", "demo-env", "completed", now),
        )
        for att in attempts:
            conn.execute(
                "INSERT INTO attempts("
                "id, run_id, task_id, env_name, agent_name, model, status,"
                " env_session_id, env_token_hash, duration_ms, score_total,"
                " cost_estimate, created_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    att["id"],
                    run_id,
                    "task_1",
                    "demo-env",
                    att.get("agent_name", "claude-code"),
                    att.get("model"),
                    att.get("status", "completed"),
                    f"env_{att['id']}",
                    "tok",
                    att.get("duration_ms", 0),
                    att.get("score_total"),
                    att.get("cost_estimate"),
                    now,
                ),
            )
        conn.commit()
    return db_path, data_path


def _write_atif(data_path: Path, attempt_id: str, steps: list[dict], agent: str = "claude-code") -> Path:
    target = data_path / "attempts" / attempt_id / "atif" / "trajectory.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "ATIF-v1.7",
        "session_id": f"sess_{attempt_id}",
        "agent": {"name": agent, "version": "1.0.0"},
        "steps": steps,
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _write_attribution(data_path: Path, attempt_id: str, dimension: str, record: dict) -> Path:
    target = data_path / "attempts" / attempt_id / "attribution" / f"{dimension}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ---------- Step loading (ATIF & fallback) ----------


def test_load_attempt_steps_from_canonical_atif(tmp_path: Path) -> None:
    _write_atif(
        tmp_path,
        "att_a",
        [
            {"step_id": 1, "source": "user", "message": "Fix the test"},
            {
                "step_id": 2,
                "timestamp": "2026-11-30T08:00:00Z",
                "source": "agent",
                "message": "Inspecting module",
                "tool_calls": [
                    {
                        "tool_call_id": "tc1",
                        "function_name": "read_file",
                        "arguments": {"path": "src/app.py"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "tc1", "content": "def main(): pass"}]},
                "metrics": {"prompt_tokens": 200, "completion_tokens": 40, "cost_usd": 0.002},
            },
            {
                "step_id": 3,
                "timestamp": "2026-11-30T08:00:02Z",
                "source": "agent",
                "tool_calls": [
                    {
                        "tool_call_id": "tc2",
                        "function_name": "bash",
                        "arguments": {"command": "pytest -q"},
                    }
                ],
                "observation": {
                    "results": [
                        {"source_call_id": "tc2", "content": "1 failed", "extra": {"is_error": True}}
                    ]
                },
            },
        ],
    )

    steps = load_attempt_steps(tmp_path, "att_a")
    assert len(steps) == 2
    assert steps[0]["step_index"] == 1
    assert steps[0]["step_id"] == "step_2"
    assert steps[0]["action_kind"] == "tool_call"
    assert steps[0]["tool_name"] == "read_file"
    assert steps[0]["action_signature"] == "tool:read_file:path=src/app.py"
    assert steps[0]["status"] == "ok"
    assert steps[0]["input_tokens"] == 200
    assert steps[0]["output_tokens"] == 40
    assert steps[0]["cost_usd"] == pytest.approx(0.002)

    assert steps[1]["step_index"] == 2
    assert steps[1]["action_kind"] == "error"
    assert steps[1]["status"] == "error"
    assert steps[1]["duration_ms"] == 2000


def test_load_attempt_steps_falls_back_to_events_jsonl(tmp_path: Path) -> None:
    events_file = tmp_path / "attempts" / "att_ev" / "events.jsonl"
    events_file.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "README.md"}}
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu_1", "content": "# Hello", "is_error": False}
                ]
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "cmd_1", "type": "command_execution", "command": "pytest -q", "exit_code": 1},
        },
    ]
    events_file.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    steps = load_attempt_steps(tmp_path, "att_ev")
    assert len(steps) == 2
    assert steps[0]["tool_name"] == "read_file"
    assert steps[0]["status"] == "ok"
    assert steps[1]["tool_name"] == "bash"
    assert steps[1]["status"] == "error"
    assert steps[1]["action_signature"] == "tool:bash:command=pytest"


# ---------- Divergence detection & deltas ----------


def test_compute_decision_forks_divergence_and_deltas(tmp_path: Path) -> None:
    db_path, data_path = _setup_run_db(tmp_path)

    # Settled upstream cost for att_a should take precedence over cost_estimate
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO cost_key_ledgers("
            "id, run_id, scope, scope_id, agent_name, attribution_mode, status, cost_usd, started_at"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            ("ck_1", "run_demo", "attempt", "att_a", "claude-code", "exact", "final", 0.12, _now_iso()),
        )
        conn.commit()

    shared_step = {
        "step_id": 1,
        "source": "agent",
        "tool_calls": [{"tool_call_id": "c1", "function_name": "read_file", "arguments": {"path": "main.py"}}],
        "observation": {"results": [{"source_call_id": "c1", "content": "ok"}]},
    }
    _write_atif(
        data_path,
        "att_a",
        [
            shared_step,
            {
                "step_id": 2,
                "source": "agent",
                "tool_calls": [{"tool_call_id": "c2", "function_name": "edit_file", "arguments": {"path": "main.py"}}],
                "observation": {"results": [{"source_call_id": "c2", "content": "edited"}]},
            },
        ],
    )
    _write_atif(
        data_path,
        "att_b",
        [
            shared_step,
            {
                "step_id": 2,
                "source": "agent",
                "tool_calls": [{"tool_call_id": "c2", "function_name": "bash", "arguments": {"command": "pytest -q"}}],
                "observation": {"results": [{"source_call_id": "c2", "content": "passed"}]},
            },
        ],
        agent="codex",
    )

    result = compute_decision_forks(db_path, data_path, "run_demo")
    assert result is not None
    assert len(result["attempts"]) == 2
    assert len(result["pairs"]) == 1

    pair = result["pairs"][0]
    assert pair["shared_prefix_steps"] == 1
    assert pair["first_divergence_step"] == 2
    assert "edit_file vs bash" in pair["divergence_reason"]
    assert pair["score_delta"] == pytest.approx(20.0)
    assert pair["duration_delta_ms"] == -2500
    # att_b cost (0.05) - att_a settled cost (0.12) = -0.07
    assert pair["cost_delta_usd"] == pytest.approx(-0.07)
    assert [s["is_first_divergence"] for s in pair["aligned_steps"]] == [False, True]
    assert [s["is_divergent"] for s in pair["aligned_steps"]] == [False, True]


def test_identical_and_different_length_trajectories(tmp_path: Path) -> None:
    db_path, data_path = _setup_run_db(
        tmp_path,
        attempts=[
            {"id": "att_1", "agent_name": "claude-code", "score_total": 80, "duration_ms": 1000},
            {"id": "att_2", "agent_name": "codex", "score_total": 80, "duration_ms": 1000},
            {"id": "att_3", "agent_name": "kimi-code", "score_total": 90, "duration_ms": 1500},
        ],
    )
    step1 = {
        "step_id": 1,
        "source": "agent",
        "tool_calls": [{"tool_call_id": "c1", "function_name": "read_file", "arguments": {"path": "a.py"}}],
    }
    step2 = {
        "step_id": 2,
        "source": "agent",
        "tool_calls": [{"tool_call_id": "c2", "function_name": "bash", "arguments": {"command": "pytest"}}],
    }
    _write_atif(data_path, "att_1", [step1])
    _write_atif(data_path, "att_2", [step1])
    _write_atif(data_path, "att_3", [step1, step2])

    res = compute_decision_forks(db_path, data_path, "run_demo")
    assert res is not None
    by_pair = {(p["attempt_a_id"], p["attempt_b_id"]): p for p in res["pairs"]}

    same = by_pair[("att_1", "att_2")]
    assert same["shared_prefix_steps"] == 1
    assert same["first_divergence_step"] is None
    assert same["cost_delta_usd"] is None

    diff_len = by_pair[("att_1", "att_3")]
    assert diff_len["shared_prefix_steps"] == 1
    assert diff_len["first_divergence_step"] == 2
    assert "Trajectory length diverged" in diff_len["divergence_reason"]
    assert diff_len["aligned_steps"][1]["left"] is None
    assert diff_len["aligned_steps"][1]["right"] is not None


# ---------- Attribution & Pairwise ----------


def test_load_attempt_attribution_and_anchors(tmp_path: Path) -> None:
    _write_attribution(
        tmp_path,
        "att_a",
        "validation",
        {
            "schema_version": "octagon-attribution-client-v1",
            "attempt_id": "att_a",
            "dimension": "validation",
            "score_value": 25,
            "attribution": {
                "status": "candidate",
                "phenomenon": "Delivered without running tests",
                "root_causes": [
                    {
                        "category": "agent_behavior",
                        "description": "Skipped pytest verification after editing",
                        "confidence": "high",
                        "evidence": [
                            {
                                "step_index": 2,
                                "step_id": "step_2",
                                "quote": "edit_file(path=main.py)",
                                "reason": "Stopped immediately after edit",
                            }
                        ],
                    }
                ],
            },
        },
    )

    findings = load_attempt_attribution(tmp_path, "att_a")
    assert len(findings) == 1
    assert findings[0]["category"] == "agent_behavior"
    assert findings[0]["severity"] == "high"
    assert findings[0]["root_cause"] == "Skipped pytest verification after editing"
    assert len(findings[0]["evidence"]) == 1
    ev = findings[0]["evidence"][0]
    assert ev["step_index"] == 2
    assert ev["target_anchor"] == "fork-step-att_a-2"

    # Missing attribution returns empty list gracefully
    assert load_attempt_attribution(tmp_path, "att_missing") == []


def test_pairwise_verdict_from_run_comparison_jobs_and_comparisons_table(tmp_path: Path) -> None:
    db_path, data_path = _setup_run_db(tmp_path)
    now = _now_iso()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO run_comparison_jobs("
            "id, run_id, dimension, method, plan_hash, conversion, conversion_version,"
            " candidate_ids_json, status, result_json, created_at, ended_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cmp_1",
                "run_demo",
                "solution_elegance",
                "pairwise_judge_agentic",
                "ph1",
                "win_count",
                "1",
                json.dumps(["att_a", "att_b"]),
                "completed",
                json.dumps({"att_a": 0, "att_b": 100}),
                now,
                now,
            ),
        )
        conn.commit()

    pw = load_run_pairwise(db_path, "run_demo")
    assert pw["wins_by_attempt"]["att_b"] == 1
    assert pw["pair_verdicts"][("att_a", "att_b")]["winner_attempt_id"] == "att_b"

    forks = compute_decision_forks(db_path, data_path, "run_demo")
    assert forks is not None
    att_map = {a["attempt_id"]: a for a in forks["attempts"]}
    assert att_map["att_b"]["pairwise_wins"] == 1
    assert att_map["att_a"]["pairwise_wins"] == 0
    assert forks["pairs"][0]["pairwise_verdict"]["winner_attempt_id"] == "att_b"

    # Also verify optional explicit `comparisons` table compatibility
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE comparisons ("
            "run_id TEXT, attempt_a_id TEXT, attempt_b_id TEXT,"
            " winner_attempt_id TEXT, rationale TEXT, margin REAL)"
        )
        conn.execute(
            "INSERT INTO comparisons VALUES(?,?,?,?,?,?)",
            ("run_demo", "att_a", "att_b", "att_a", "Better error handling", 15.0),
        )
        conn.commit()
    pw2 = load_run_pairwise(db_path, "run_demo")
    assert pw2["pair_verdicts"][("att_a", "att_b")]["winner_attempt_id"] == "att_a"
    assert pw2["pair_verdicts"][("att_a", "att_b")]["summary"] == "Better error handling"


# ---------- FastAPI Endpoint (including display_only mode) ----------


def test_decision_forks_http_endpoint_and_display_only(tmp_path: Path) -> None:
    db_path, data_path = _setup_run_db(tmp_path)
    _write_atif(
        data_path,
        "att_a",
        [{"step_id": 1, "source": "agent", "tool_calls": [{"tool_call_id": "c1", "function_name": "read_file", "arguments": {"path": "x.py"}}]}],
    )
    _write_atif(
        data_path,
        "att_b",
        [{"step_id": 1, "source": "agent", "tool_calls": [{"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "ls"}}]}],
        agent="codex",
    )

    app = FastAPI()
    app.state.settings = Settings(octagon=OctagonSection(data_path=data_path, display_only=True))
    register_routes(app)
    install_display_only(app, enabled=True)

    client = TestClient(app)

    # 200 in display_only mode
    resp = client.get("/api/runs/run_demo/decision-forks")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == "run_demo"
    assert len(body["pairs"]) == 1
    assert body["pairs"][0]["first_divergence_step"] == 1

    # 404 for unknown run
    missing = client.get("/api/runs/run_does_not_exist/decision-forks")
    assert missing.status_code == 404


def test_create_app_registers_decision_fork_route(tmp_path: Path) -> None:
    from backend.main import create_app

    db_path, data_path = _setup_run_db(tmp_path)
    app = create_app(Settings(octagon=OctagonSection(data_path=data_path, display_only=True, legacy_api=True)))
    route_paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/runs/{run_id}/decision-forks" in route_paths
    assert db_path.is_file()
