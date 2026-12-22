"""Tests for POST /api/v1/runs (RunSpec intake) and probe-aware verdicts."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config import OctagonSection, Settings
from backend.contracts import (
    RUN_SPEC_SCHEMA_VERSION,
    BudgetSpec,
    EnvRef,
    EvidenceBundle,
    RunSpec,
    TargetSpec,
    Verdict,
)
from backend.db import _init_db_sync, _now_iso
from backend.verdict import (
    _PROBE_CERT_CACHE,
    _PROBE_CERT_LOCK,
    build_verdict,
    register_verdict_routes,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
ENVS_DIR = REPO_ROOT / "envs"


def _run_spec_payload(
    *,
    run_id: str = "run_v1_test",
    agent: str = "fake",
    env_name: str = "example-coding",
    task_ids: list[str] | None = None,
    repeats: int = 1,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = RunSpec(
        schema_version=RUN_SPEC_SCHEMA_VERSION,
        run_id=run_id,
        target=TargetSpec(
            agent=agent,
            model="fake/model",
            policy_mode="eval_unrestricted",
        ),
        env_ref=EnvRef(
            name=env_name,
            version="v1",
            task_ids=task_ids if task_ids is not None else ["sum_of_squares"],
        ),
        assets=[],
        budget=BudgetSpec(
            timeout_seconds=120,
            max_cost_usd=1.0,
            repeats=repeats,
        ),
        metadata={"caller": "tests/test_v1_runs.py"},
    )
    payload = spec.model_dump(mode="json")
    if extra:
        payload.update(extra)
    return payload


def _make_app(
    tmp_path: Path,
    *,
    envs_path: Path | None = ENVS_DIR,
) -> tuple[TestClient, FastAPI]:
    app = FastAPI()
    kwargs: dict[str, Any] = {"data_path": tmp_path}
    if envs_path is not None:
        kwargs["envs_path"] = envs_path
    app.state.settings = Settings(octagon=OctagonSection(**kwargs))
    register_verdict_routes(app)
    return TestClient(app), app


def _seed_attempt(
    tmp_path: Path,
    *,
    env_name: str,
    attempt_id: str = "att_probe",
    dimension: str = "custom_dim",
    value: int = 90,
) -> tuple[Path, Path]:
    data_path = tmp_path
    db_path = data_path / "octagon.db"
    _init_db_sync(db_path)
    now = _now_iso()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tasks(id, env_name, prompt, created_at) VALUES(?,?,?,?)",
            ("task_probe", env_name, "probe task", now),
        )
        conn.execute(
            "INSERT INTO runs(id, task_id, env_name, status, created_at)"
            " VALUES(?,?,?,?,?)",
            ("run_probe", "task_probe", env_name, "completed", now),
        )
        conn.execute(
            "INSERT INTO attempts("
            " id, run_id, task_id, env_name, agent_name, model, status,"
            " env_session_id, env_token_hash, duration_ms, score_total,"
            " cost_estimate, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                attempt_id,
                "run_probe",
                "task_probe",
                env_name,
                "fake",
                "fake/model",
                "completed",
                f"env_{attempt_id}",
                "tok",
                1000,
                value,
                0.0,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO scores("
            " attempt_id, dimension, value, detail, scored_at"
            ") VALUES(?,?,?,?,?)",
            (attempt_id, dimension, value, "ok", now),
        )
        conn.commit()
    atif = data_path / "attempts" / attempt_id / "atif" / "trajectory.json"
    atif.parent.mkdir(parents=True, exist_ok=True)
    atif.write_text(
        json.dumps(
            {
                "schema_version": "ATIF-v1.7",
                "session_id": f"sess_{attempt_id}",
                "agent": {"name": "fake", "version": "1.0.0"},
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    return db_path, data_path


# ---------- POST /api/v1/runs ------------------------------------------------


def test_create_fake_run_persists_evidence_and_score(tmp_path: Path) -> None:
    client, _app = _make_app(tmp_path)
    payload = _run_spec_payload(run_id="run_fake_ok")

    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["run_id"] == "run_fake_ok"
    assert body["status"] == "completed"
    assert isinstance(body["attempt_ids"], list)
    assert len(body["attempt_ids"]) == 1
    attempt_id = body["attempt_ids"][0]
    assert attempt_id.startswith("att_")

    evidence_resp = client.get(f"/api/v1/attempts/{attempt_id}/evidence")
    assert evidence_resp.status_code == 200, evidence_resp.text
    evidence_body = evidence_resp.json()
    evidence = EvidenceBundle.model_validate(evidence_body)
    assert evidence.attempt_id == attempt_id
    assert evidence.run_id == "run_fake_ok"
    assert evidence.execution_status == "completed"
    assert evidence.failure_kind is None
    assert evidence.provenance.agent == "fake"
    assert evidence.provenance.model_declared == "fake/model"
    assert evidence.provenance.model_integrity == "verified"
    assert evidence.provenance.provenance_complete is True
    assert evidence.evidence.atif_uri is not None
    assert evidence.evidence.artifacts_dir is not None
    assert evidence.evidence.artifacts_manifest_hash is not None
    assert evidence.cost.status == "settled"

    verdict_resp = client.get(f"/api/v1/attempts/{attempt_id}/verdict")
    assert verdict_resp.status_code == 200, verdict_resp.text
    verdict_body = verdict_resp.json()
    verdict = Verdict.model_validate(verdict_body)
    assert verdict.attempt_id == attempt_id
    assert verdict.decision == "pass"
    assert all(g.status == "passed" for g in verdict.hard_gates)
    answer_gate = next(
        g for g in verdict.hard_gates if g.id == "answer_correctness"
    )
    assert answer_gate.probe_certified is True

    with sqlite3.connect(tmp_path / "octagon.db") as conn:
        run_row = conn.execute(
            "SELECT status FROM runs WHERE id='run_fake_ok'"
        ).fetchone()
        attempt_row = conn.execute(
            "SELECT agent_name, status, score_total FROM attempts WHERE id=?",
            (attempt_id,),
        ).fetchone()
        score_rows = conn.execute(
            "SELECT dimension, value FROM scores WHERE attempt_id=?",
            (attempt_id,),
        ).fetchall()
    assert run_row == ("completed",)
    assert attempt_row == ("fake", "completed", 100)
    assert ("answer_correctness", 100) in score_rows

    # Workspace artifact carries the task's declared fake output.
    workspace_answer = (
        tmp_path / "attempts" / attempt_id / "workspace_frozen" / "answer.txt"
    )
    assert workspace_answer.read_text(encoding="utf-8").strip() == "385"


def test_create_run_respects_task_ids_and_repeats(tmp_path: Path) -> None:
    client, _app = _make_app(tmp_path)
    payload = _run_spec_payload(
        run_id="run_repeats",
        task_ids=["sum_of_squares"],
        repeats=2,
    )
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 201
    attempt_ids = response.json()["attempt_ids"]
    assert len(attempt_ids) == 2
    assert len(set(attempt_ids)) == 2
    for attempt_id in attempt_ids:
        verdict_resp = client.get(f"/api/v1/attempts/{attempt_id}/verdict")
        assert verdict_resp.status_code == 200
        assert Verdict.model_validate(verdict_resp.json()).decision == "pass"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update({"schema_version": "octagon-run-spec-v2"}),
        lambda p: p.update({"unexpected": True}),
        lambda p: p.pop("target"),
        lambda p: p["target"].update({"policy_mode": "wild"}),
        lambda p: p["target"].update({"agent": 123}),
        lambda p: p["budget"].update({"timeout_seconds": 0}),
        lambda p: p["env_ref"].update({"task_ids": "not-a-list"}),
    ],
)
def test_run_spec_is_strictly_validated(tmp_path: Path, mutate) -> None:
    client, _app = _make_app(tmp_path)
    payload = _run_spec_payload(run_id=f"run_invalid_{abs(hash(str(mutate))) % 10**6}")
    mutate(payload)
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 422, response.text
    db_path = tmp_path / "octagon.db"
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute("SELECT id FROM runs").fetchall()
        assert rows == []


def test_non_fake_and_unknown_agents_return_clear_error_codes(tmp_path: Path) -> None:
    client, _app = _make_app(tmp_path)

    real_resp = client.post(
        "/api/v1/runs",
        json=_run_spec_payload(run_id="run_real", agent="claude-code"),
    )
    assert real_resp.status_code == 501
    assert real_resp.json()["detail"]["code"] == "agent_not_supported"

    unknown_resp = client.post(
        "/api/v1/runs",
        json=_run_spec_payload(run_id="run_unknown", agent="not-an-agent"),
    )
    assert unknown_resp.status_code == 400
    assert unknown_resp.json()["detail"]["code"] == "unknown_agent"


def test_missing_env_task_and_duplicate_run_id(tmp_path: Path) -> None:
    client, _app = _make_app(tmp_path)

    missing_env = client.post(
        "/api/v1/runs",
        json=_run_spec_payload(run_id="run_no_env", env_name="no-such-env"),
    )
    assert missing_env.status_code == 404
    assert missing_env.json()["detail"]["code"] == "env_not_found"

    missing_task = client.post(
        "/api/v1/runs",
        json=_run_spec_payload(
            run_id="run_no_task",
            task_ids=["no_such_task"],
        ),
    )
    assert missing_task.status_code == 404
    assert missing_task.json()["detail"]["code"] == "task_not_found"

    payload = _run_spec_payload(run_id="run_duplicate")
    first = client.post("/api/v1/runs", json=payload)
    assert first.status_code == 201
    second = client.post("/api/v1/runs", json=payload)
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "run_id_conflict"


# ---------- Probe certification integration ---------------------------------


def test_verdict_probe_certification_true_for_certified_dimension(
    tmp_path: Path,
) -> None:
    db_path, data_path = _seed_attempt(
        tmp_path,
        env_name="example-coding",
        attempt_id="att_certified",
        dimension="answer_correctness",
        value=100,
    )
    verdict = build_verdict(
        db_path,
        data_path,
        "att_certified",
        envs_path=ENVS_DIR,
    )
    gate = next(g for g in verdict.hard_gates if g.id == "answer_correctness")
    assert gate.probe_certified is True
    assert verdict.decision == "pass"


def test_verdict_probe_certification_falls_back_false_without_probes_dir(
    tmp_path: Path,
) -> None:
    env_name = "no-probe-env"
    envs_root = tmp_path / "envs"
    env_dir = envs_root / env_name
    (env_dir / "tasks").mkdir(parents=True)
    (env_dir / "meta.yaml").write_text(
        yaml.safe_dump(
            {
                "name": env_name,
                "pass_threshold": 60,
                "dimensions": [{"name": "custom_dim", "weight": 100}],
            }
        ),
        encoding="utf-8",
    )
    (env_dir / "tasks" / "task_probe.json").write_text(
        json.dumps({"id": "task_probe", "prompt": "probe task"}),
        encoding="utf-8",
    )
    data_path = tmp_path / "data"
    data_path.mkdir()
    db_path, _ = _seed_attempt(
        data_path,
        env_name=env_name,
        attempt_id="att_uncertified",
        dimension="custom_dim",
        value=90,
    )
    verdict = build_verdict(
        db_path,
        data_path,
        "att_uncertified",
        envs_path=envs_root,
    )
    gate = next(g for g in verdict.hard_gates if g.id == "custom_dim")
    assert gate.probe_certified is False
    assert all(
        g.probe_certified is False for g in verdict.hard_gates if g.layer == "L2"
    )
    assert all(
        g.probe_certified is True for g in verdict.hard_gates if g.layer == "L1"
    )


def test_verdict_probe_certification_is_cached_by_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envs_root = tmp_path / "envs"
    shutil.copytree(ENVS_DIR / "example-coding", envs_root / "example-coding")
    data_path = tmp_path / "data"
    data_path.mkdir()
    db_path, _ = _seed_attempt(
        data_path,
        env_name="example-coding",
        attempt_id="att_cache",
        dimension="answer_correctness",
        value=100,
    )
    with _PROBE_CERT_LOCK:
        _PROBE_CERT_CACHE.clear()

    import backend.probes as probes_module

    calls = {"count": 0}
    original = probes_module.verify_env_probes

    def counted_verify(env_dir):
        calls["count"] += 1
        return original(env_dir)

    monkeypatch.setattr(probes_module, "verify_env_probes", counted_verify)

    first = build_verdict(db_path, data_path, "att_cache", envs_path=envs_root)
    second = build_verdict(db_path, data_path, "att_cache", envs_path=envs_root)
    assert first.model_dump() == second.model_dump()
    assert calls["count"] == 1
    gate = next(g for g in second.hard_gates if g.id == "answer_correctness")
    assert gate.probe_certified is True


def test_verdict_route_passes_settings_envs_path_for_probe_status(
    tmp_path: Path,
) -> None:
    env_name = "route-no-probe-env"
    envs_root = tmp_path / "envs"
    env_dir = envs_root / env_name
    env_dir.mkdir(parents=True)
    (env_dir / "meta.yaml").write_text(
        yaml.safe_dump(
            {
                "name": env_name,
                "pass_threshold": 60,
                "dimensions": [{"name": "custom_dim", "weight": 100}],
            }
        ),
        encoding="utf-8",
    )
    data_path = tmp_path / "data"
    data_path.mkdir()
    _seed_attempt(
        data_path,
        env_name=env_name,
        attempt_id="att_route_probe",
        dimension="custom_dim",
        value=90,
    )
    client, _app = _make_app(data_path, envs_path=envs_root)
    resp = client.get("/api/v1/attempts/att_route_probe/verdict")
    assert resp.status_code == 200
    body = resp.json()
    gate = next(g for g in body["hard_gates"] if g["id"] == "custom_dim")
    assert gate["probe_certified"] is False


def test_create_app_registers_v1_runs_route(tmp_path: Path) -> None:
    from backend.main import create_app

    _seed_attempt(tmp_path, env_name="example-coding", attempt_id="att_routes")
    app = create_app(
        Settings(
            octagon=OctagonSection(
                data_path=tmp_path,
                envs_path=ENVS_DIR,
                display_only=True,
            )
        )
    )
    route_paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/runs" in route_paths
    assert "/api/v1/runs/{run_id}" in route_paths
    assert "/api/v1/runs/{run_id}/stop" in route_paths
    assert "/api/v1/attempts/{attempt_id}/evidence" in route_paths
    assert "/api/v1/attempts/{attempt_id}/verdict" in route_paths
    # Kernel routes remain mounted
    assert "/api/healthz" in route_paths
    assert "/api/envs" in route_paths
    assert "/api/runs" in route_paths
    assert "/api/runs/{run_id}/attempts/{attempt_id}/wire" in route_paths


def test_create_app_mounts_only_lean_kernel_routes(tmp_path: Path) -> None:
    """The mounted app must expose only the execution & collection kernel.

    Non-kernel legacy surfaces (research_api, decision_fork, compare/attribute,
    skill-eval, rubric-evolution) were removed from the default app, so their
    routes must not leak back in via an unconditional mount.
    """
    from backend.main import create_app

    app = create_app(
        Settings(
            octagon=OctagonSection(
                data_path=tmp_path,
                envs_path=ENVS_DIR,
                display_only=True,
            )
        )
    )
    route_paths = [getattr(route, "path", "") for route in app.routes]

    # Removed legacy route families must be absent.
    assert not any(p.startswith("/api/research") for p in route_paths)
    assert not any("decision-fork" in p for p in route_paths)
    assert "/api/compare" not in route_paths
    assert "/api/comparisons" not in route_paths
    assert not any(p.endswith("/compare") for p in route_paths)
    assert not any(p.endswith("/comparisons") for p in route_paths)
    assert not any(p.endswith("/attribute") for p in route_paths)
    assert not any("skill-eval" in p or "skill_eval" in p for p in route_paths)
    assert not any("rubric-evolution" in p or "rubric_evolution" in p for p in route_paths)
    # research_api was mounted at bare /api/* — its surfaces must be gone too.
    assert not any(
        p.startswith(
            (
                "/api/capabilities",
                "/api/profiles",
                "/api/experiments",
                "/api/research-feedback",
                "/api/attempts/",
            )
        )
        for p in route_paths
    )

    # Lean kernel route budget (FastAPI default /docs,/openapi,… included).
    assert len(app.routes) == 51


def test_v1_runs_list_get_and_stop(tmp_path: Path) -> None:
    client, _app = _make_app(tmp_path)

    empty = client.get("/api/v1/runs")
    assert empty.status_code == 200
    assert empty.json() == {"items": [], "total": 0}

    create_resp = client.post(
        "/api/v1/runs",
        json=_run_spec_payload(run_id="run_list_1"),
    )
    assert create_resp.status_code == 201

    listed = client.get("/api/v1/runs")
    assert listed.status_code == 200
    data = listed.json()
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["id"] == "run_list_1"
    assert len(data["items"][0]["attempts"]) == 1

    detail = client.get("/api/v1/runs/run_list_1")
    assert detail.status_code == 200
    assert detail.json()["id"] == "run_list_1"
    assert len(detail.json()["attempts"]) == 1

    missing = client.get("/api/v1/runs/run_missing")
    assert missing.status_code == 404

    stop_missing = client.post("/api/v1/runs/run_missing/stop")
    assert stop_missing.status_code == 404

    stop_ok = client.post("/api/v1/runs/run_list_1/stop")
    assert stop_ok.status_code == 200
    assert stop_ok.json()["run_id"] == "run_list_1"


def test_v1_runs_real_agent_dispatch_when_runtime_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.main import create_app
    import backend.run_service as run_service

    dispatched: list[tuple[str, list[dict[str, Any]]]] = []

    async def _fake_dispatch_all(run_id: str, jobs: list[dict[str, Any]], *, legacy: bool = True) -> None:
        dispatched.append((run_id, jobs))

    monkeypatch.setattr(run_service, "_dispatch_all", _fake_dispatch_all)
    monkeypatch.setattr(run_service, "_dispatch_serial", _fake_dispatch_all)

    app = create_app(
        Settings(
            octagon=OctagonSection(
                data_path=tmp_path,
                envs_path=ENVS_DIR,
                display_only=False,
                min_free_disk_gb=0,
            )
        )
    )
    with TestClient(app) as client:
        payload = _run_spec_payload(
            run_id="run_real_dispatch_1",
            agent="claude-code",
            env_name="example-coding",
            task_ids=["sum_of_squares"],
        )
        resp = client.post("/api/v1/runs", json=payload)
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["run_id"] == "run_real_dispatch_1"
        assert body["status"] == "running"
        assert len(body["attempt_ids"]) == 1
        assert len(dispatched) == 1
        assert dispatched[0][0] == "run_real_dispatch_1"

        fetched = client.get("/api/v1/runs/run_real_dispatch_1")
        assert fetched.status_code == 200
        assert fetched.json()["id"] == "run_real_dispatch_1"
