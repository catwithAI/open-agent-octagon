"""Tests for T5.3:
1. Pre-dispatch read-only preflight endpoint (POST /api/runs/preflight)
2. Estimated vs settled cost drift reconciliation (build_run_cost_view)
3. Per-turn X-Octagon-Turn-Id / X-Octagon-Turn-Index injection in CLI adapters
"""

from __future__ import annotations

import asyncio
import json
import sys
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import runtime_state
from backend.adapters.base import AdapterRunInput, ConversationTurn
from backend.adapters.claude_code import ClaudeCodeAdapter
from backend.adapters.kimi_code import KimiCodeAdapter
from backend.adapters.opencode_family import OpencodeFamilyAdapter
from backend.config import CostSection, OctagonSection, SandboxSection, Settings
from backend.cost import ledger as cost_ledger
from backend.cost import repo as cost_repo
from backend.cost.api_view import build_run_cost_view
from backend.cost.ledger import CostKeyLedger
from backend.cost.models import RunCostAudit
from backend.db import _open_sync, init_db, resolve_db_path
from backend.disk_guard import DiskStatus
from backend.env_loader import EnvLoadError, LoadedEnv, Task
from backend.main import create_app
from backend.model_providers import ModelProviderSection
from backend.process.launcher import AttemptSpec, ExecSpec, HostAttemptSandbox
from backend.process.sandbox_preflight import SandboxImageInfo, SandboxStatus
from backend.wire.injection import WireInjection
from backend.wire.turn_correlation import HEADER_TURN_ID, HEADER_TURN_INDEX


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(
    name: str = "demo-env",
    *,
    tasks: list[Task] | None = None,
    meta: dict[str, Any] | None = None,
    load_error: EnvLoadError | None = None,
    prerequisite_warnings: list[str] | None = None,
) -> LoadedEnv:
    task_list = tasks if tasks is not None else [
        Task(id="task-1", env_name=name, prompt="Solve it")
    ]
    return LoadedEnv(
        name=name,
        skill_id=f"octagon/{name}",
        meta=meta or {"name": name},
        tools={},
        tasks=task_list,
        tasks_by_id={t.id: t for t in task_list},
        load_error=load_error,
        prerequisite_warnings=prerequisite_warnings or [],
    )


def _check_by_name(payload: dict[str, Any], name: str) -> dict[str, Any]:
    for item in payload["checks"]:
        if item["name"] == name:
            return item
    raise AssertionError(f"check {name!r} not found in {payload['checks']}")


def _build_test_client(
    tmp_path: Path,
    *,
    envs: dict[str, LoadedEnv],
    settings: Settings | None = None,
    sandbox_status: SandboxStatus | None = None,
) -> TestClient:
    data_path = tmp_path / "data"
    envs_path = tmp_path / "empty_envs"
    envs_path.mkdir(parents=True, exist_ok=True)
    cfg = settings or Settings(
        octagon=OctagonSection(
            data_path=data_path,
            envs_path=envs_path,
            deadline_sweep_interval_seconds=0,
            min_free_disk_gb=0.0,
        ),
    )
    app = create_app(cfg)
    client = TestClient(app)
    client.__enter__()
    state = runtime_state.get()
    state.envs = dict(envs)
    app.state.envs = dict(envs)
    if sandbox_status is not None:
        state.sandbox_status = sandbox_status
    return client


# ---------------------------------------------------------------------------
# 1. Pre-dispatch Preflight Endpoint Tests
# ---------------------------------------------------------------------------


def test_preflight_all_green_is_read_only(tmp_path: Path) -> None:
    env = _make_env("demo-env")
    client = _build_test_client(tmp_path, envs={"demo-env": env})
    try:
        uploads_dir = runtime_state.get().data_path / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        valid_upload = uploads_dir / "sample.txt"
        valid_upload.write_text("hello", encoding="utf-8")

        resp = client.post(
            "/api/runs/preflight",
            json={
                "env_name": "demo-env",
                "task_id": "task-1",
                "agents": ["fake"],
                "context": {"uploaded_files": [{"name": "sample.txt", "path": str(valid_upload)}]},
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["blocking_count"] == 0
        assert body["warning_count"] == 0
        assert body["estimated_budget_cap_usd"] is None
        assert len(body["checks"]) == 6
        assert all(c["status"] == "ok" for c in body["checks"])

        # Pure read-only guarantee: no rows created in runs/attempts
        with _open_sync(runtime_state.get().db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    finally:
        client.__exit__(None, None, None)


def test_preflight_blocking_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _make_env("demo-env")
    broken_env = _make_env(
        "broken-env",
        load_error=EnvLoadError("broken-env", "core", "missing dep"),
    )
    client = _build_test_client(
        tmp_path,
        envs={"demo-env": env, "broken-env": broken_env},
    )
    try:
        # 1) Missing env
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "no-such-env", "agents": ["fake"]},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is False
        assert body["blocking_count"] == 1
        c = _check_by_name(body, "env_available")
        assert c["status"] == "blocking"
        assert c["code"] == "env_not_found"

        # 1b) Env with load_error
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "broken-env", "agents": ["fake"]},
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "env_available")
        assert c["status"] == "blocking"
        assert c["code"] == "env_load_error"

        # 2) Bad task_id
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "nonexistent", "agents": ["fake"]},
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "task_valid")
        assert c["status"] == "blocking"
        assert c["code"] == "task_not_found"

        # 3) Empty agents
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "task-1", "agents": []},
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "agents_and_sandbox")
        assert c["status"] == "blocking"
        assert c["code"] == "agents_empty"

        # 4) /etc/passwd in uploaded_files -> upload_path_forbidden
        r = client.post(
            "/api/runs/preflight",
            json={
                "env_name": "demo-env",
                "task_id": "task-1",
                "agents": ["fake"],
                "context": {"uploaded_files": [{"name": "passwd", "path": "/etc/passwd"}]},
            },
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "uploads_allowlist")
        assert c["status"] == "blocking"
        assert c["code"] == "upload_path_forbidden"

        # 4b) Missing file inside uploads dir -> upload_file_missing
        missing_inside = runtime_state.get().data_path / "uploads" / "ghost.txt"
        r = client.post(
            "/api/runs/preflight",
            json={
                "env_name": "demo-env",
                "task_id": "task-1",
                "agents": ["fake"],
                "context": {"uploaded_files": [{"name": "ghost.txt", "path": str(missing_inside)}]},
            },
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "uploads_allowlist")
        assert c["status"] == "blocking"
        assert c["code"] == "upload_file_missing"

        # 5) Insufficient disk space
        monkeypatch.setattr(
            "backend.preflight.check_free_disk",
            lambda path, *, min_free_gb: DiskStatus(
                free_bytes=2 * 1024**3,
                total_bytes=100 * 1024**3,
                threshold_bytes=15 * 1024**3,
            ),
        )
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "task-1", "agents": ["fake"]},
        )
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "disk_guard")
        assert c["status"] == "blocking"
        assert c["code"] == "disk_exhausted"
    finally:
        client.__exit__(None, None, None)


def test_preflight_sandbox_unavailable_and_agent_missing(tmp_path: Path) -> None:
    env = _make_env("demo-env")
    settings = Settings(
        octagon=OctagonSection(
            data_path=tmp_path / "data",
            envs_path=tmp_path / "empty_envs",
            deadline_sweep_interval_seconds=0,
            min_free_disk_gb=0.0,
        ),
        sandbox=SandboxSection(enabled=True, image="octagon/runtime:test"),
    )
    unavailable = SandboxStatus(
        enabled=True,
        ok=False,
        error_code="sandbox_unavailable",
        error_message="docker daemon unreachable",
    )
    client = _build_test_client(
        tmp_path,
        envs={"demo-env": env},
        settings=settings,
        sandbox_status=unavailable,
    )
    try:
        r = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "task-1", "agents": ["claude-code"]},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is False
        c = _check_by_name(body, "agents_and_sandbox")
        assert c["status"] == "blocking"
        assert c["code"] == "sandbox_unavailable"

        # Sandbox OK, but image only contains claude-code (not kimi-code)
        runtime_state.get().sandbox_status = SandboxStatus(
            enabled=True,
            ok=True,
            image=SandboxImageInfo(
                reference="octagon/runtime:test",
                image_id="sha256:abc",
                digest="sha256:abc",
                agents=("claude-code",),
            ),
        )
        r2 = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "task-1", "agents": ["kimi-code"]},
        )
        body2 = r2.json()
        assert body2["ok"] is False
        c2 = _check_by_name(body2, "agents_and_sandbox")
        assert c2["status"] == "blocking"
        assert c2["code"] == "sandbox_agent_missing"

        # Sandbox OK and agent present -> ok!
        r3 = client.post(
            "/api/runs/preflight",
            json={"env_name": "demo-env", "task_id": "task-1", "agents": ["claude-code"]},
        )
        body3 = r3.json()
        assert body3["ok"] is True
        c3 = _check_by_name(body3, "agents_and_sandbox")
        assert c3["status"] == "ok"
    finally:
        client.__exit__(None, None, None)


def test_preflight_modality_and_budget_warnings_do_not_block(tmp_path: Path) -> None:
    env = _make_env(
        "vision-env",
        meta={
            "name": "vision-env",
            "prerequisites": {"agent_modalities": ["text", "image"]},
        },
        prerequisite_warnings=["soffice missing"],
    )
    settings = Settings(
        octagon=OctagonSection(
            data_path=tmp_path / "data",
            envs_path=tmp_path / "empty_envs",
            deadline_sweep_interval_seconds=0,
            min_free_disk_gb=0.0,
        ),
        cost=CostSection(
            enabled=True,
            attempt_key_limit_usd=1.5,
            judge_key_limit_usd=1.0,
        ),
    )
    client = _build_test_client(
        tmp_path,
        envs={"vision-env": env},
        settings=settings,
    )
    try:
        # 2 agents * $1.5 + $1.0 judge = $4.0 cap > $2.5 limit -> warning, NOT blocking
        r = client.post(
            "/api/runs/preflight",
            json={
                "env_name": "vision-env",
                "task_id": "task-1",
                "agents": ["fake", "fake"],
                "budget_limit_usd": 2.5,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["blocking_count"] == 0
        assert body["warning_count"] == 2
        assert body["estimated_budget_cap_usd"] == pytest.approx(4.0)

        env_check = _check_by_name(body, "env_available")
        assert env_check["status"] == "warning"
        assert env_check["code"] == "env_prerequisite_warnings"

        mb_check = _check_by_name(body, "modality_and_budget")
        assert mb_check["status"] == "warning"
        assert mb_check["code"] == "budget_cap_exceeded"
        assert mb_check["details"]["non_text_modalities"] == ["image"]
        assert "modality_verification_required" in mb_check["details"]["codes"]
        assert "budget_cap_exceeded" in mb_check["details"]["codes"]
    finally:
        client.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# 2. Estimated vs Settled Cost Drift Reconciliation Tests
# ---------------------------------------------------------------------------


def _seed_run_and_attempts(
    db_path: Path,
    run_id: str,
    attempts: list[tuple[str, str, str, float | None, int | None]],
) -> None:
    now = "2026-11-30T00:00:00Z"
    with _open_sync(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tasks(id, env_name, prompt, created_at)"
            " VALUES('t1', 'env1', 'p', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO runs(id, task_id, env_name, status, created_at)"
            " VALUES(?, 't1', 'env1', 'completed', ?)",
            (run_id, now),
        )
        for aid, agent_name, model, cost_usd, cost_priced in attempts:
            conn.execute(
                "INSERT INTO attempts("
                "id, run_id, task_id, env_name, agent_name, model, status,"
                " env_session_id, env_token_hash, created_at, cost_usd, cost_priced"
                ") VALUES(?, ?, 't1', 'env1', ?, ?, 'completed', ?, 'tok', ?, ?, ?)",
                (aid, run_id, agent_name, model, f"sess-{aid}", now, cost_usd, cost_priced),
            )
        conn.commit()


def test_reconciliation_per_attempt_drift_statuses_and_rows(tmp_path: Path) -> None:
    db_path = resolve_db_path(tmp_path)
    asyncio.run(init_db(db_path))

    # Case A: aligned (<= 10% drift): settled=1.00, est=0.95 -> drift=+0.05 (+5%)
    _seed_run_and_attempts(
        db_path,
        "run-aligned",
        [
            ("att-a1", "claude-code", "anthropic/claude-sonnet-5", 0.55, 1),
            ("att-a2", "codex", "openai/gpt-5.4", 0.40, 1),
        ],
    )
    for aid, agent, settled in (("att-a1", "claude-code", 0.60), ("att-a2", "codex", 0.40)):
        ledger = CostKeyLedger(
            run_id="run-aligned",
            scope="attempt",
            scope_id=aid,
            agent_name=agent,
            attribution_mode="ephemeral_run_key",
            status="pending",
            started_at="2026-11-30T00:00:00Z",
        )
        cost_ledger.insert_ledger(db_path, ledger)
        cost_ledger.transition(
            db_path, ledger.id, target="settling", expected="pending"
        )
        cost_ledger.transition(
            db_path, ledger.id, target="final", expected="settling", cost_usd=settled
        )

    view_aligned = build_run_cost_view(db_path, "run-aligned")
    assert view_aligned is not None
    assert view_aligned["granularity"] == "per_attempt"
    rec = view_aligned["reconciliation"]
    assert rec["settled_cost_usd"] == pytest.approx(1.00)
    assert rec["estimated_cost_usd"] == pytest.approx(0.95)
    assert rec["drift_usd"] == pytest.approx(0.05)
    assert rec["drift_ratio"] == pytest.approx(0.05)
    assert rec["abs_divergence_ratio"] == pytest.approx(0.05)
    assert rec["status"] == "aligned"
    assert len(rec["by_attempt"]) == 2
    by_id = {row["attempt_id"]: row for row in rec["by_attempt"]}
    assert by_id["att-a1"]["agent_name"] == "claude-code"
    assert by_id["att-a1"]["settled_cost_usd"] == pytest.approx(0.60)
    assert by_id["att-a1"]["estimated_cost_usd"] == pytest.approx(0.55)
    assert by_id["att-a1"]["drift_usd"] == pytest.approx(0.05)
    assert by_id["att-a1"]["drift_ratio"] == pytest.approx(0.05 / 0.60)
    assert by_id["att-a1"]["cost_priced"] is True
    assert by_id["att-a2"]["drift_usd"] == pytest.approx(0.0)

    # Case B: moderate_drift (10% < |ratio| <= 25%) with negative signed drift
    _seed_run_and_attempts(
        db_path,
        "run-moderate",
        [("att-m1", "kimi-code", "moonshot/kimi", 1.20, 1)],
    )
    m_ledger = CostKeyLedger(
        run_id="run-moderate",
        scope="attempt",
        scope_id="att-m1",
        agent_name="kimi-code",
        attribution_mode="ephemeral_run_key",
        status="pending",
        started_at="2026-11-30T00:00:00Z",
    )
    cost_ledger.insert_ledger(db_path, m_ledger)
    cost_ledger.transition(
        db_path, m_ledger.id, target="settling", expected="pending"
    )
    cost_ledger.transition(
        db_path, m_ledger.id, target="final", expected="settling", cost_usd=1.00
    )
    view_mod = build_run_cost_view(db_path, "run-moderate")
    assert view_mod is not None
    rec_mod = view_mod["reconciliation"]
    assert rec_mod["drift_usd"] == pytest.approx(-0.20)
    assert rec_mod["drift_ratio"] == pytest.approx(-0.20)
    assert rec_mod["abs_divergence_ratio"] == pytest.approx(0.20)
    assert rec_mod["status"] == "moderate_drift"

    # Case C: high_drift (> 25%)
    _seed_run_and_attempts(
        db_path,
        "run-high",
        [("att-h1", "opencode", "openai/gpt-5.4", 0.50, 0)],
    )
    h_ledger = CostKeyLedger(
        run_id="run-high",
        scope="attempt",
        scope_id="att-h1",
        agent_name="opencode",
        attribution_mode="ephemeral_run_key",
        status="pending",
        started_at="2026-11-30T00:00:00Z",
    )
    cost_ledger.insert_ledger(db_path, h_ledger)
    cost_ledger.transition(
        db_path, h_ledger.id, target="settling", expected="pending"
    )
    cost_ledger.transition(
        db_path, h_ledger.id, target="final", expected="settling", cost_usd=1.00
    )
    view_high = build_run_cost_view(db_path, "run-high")
    assert view_high is not None
    rec_high = view_high["reconciliation"]
    assert rec_high["drift_usd"] == pytest.approx(0.50)
    assert rec_high["drift_ratio"] == pytest.approx(0.50)
    assert rec_high["status"] == "high_drift"
    assert rec_high["by_attempt"][0]["cost_priced"] is False


def test_reconciliation_unavailable_and_legacy_and_zero_settled(tmp_path: Path) -> None:
    db_path = resolve_db_path(tmp_path)
    asyncio.run(init_db(db_path))

    # Unavailable path (no ledger and no legacy audit)
    _seed_run_and_attempts(
        db_path,
        "run-unavail",
        [("att-u1", "fake", None, 0.25, 1)],
    )
    view_unavail = build_run_cost_view(db_path, "run-unavail")
    assert view_unavail is not None
    assert view_unavail["status"] == "unavailable"
    rec_u = view_unavail["reconciliation"]
    assert rec_u["settled_cost_usd"] is None
    assert rec_u["estimated_cost_usd"] == pytest.approx(0.25)
    assert rec_u["drift_usd"] is None
    assert rec_u["drift_ratio"] is None
    assert rec_u["abs_divergence_ratio"] is None
    assert rec_u["status"] == "unavailable"
    assert len(rec_u["by_attempt"]) == 1
    assert rec_u["by_attempt"][0]["settled_cost_usd"] is None
    assert rec_u["by_attempt"][0]["estimated_cost_usd"] == pytest.approx(0.25)

    # Legacy audit path with settled_total == 0.0 -> handles div-by-zero cleanly
    _seed_run_and_attempts(
        db_path,
        "run-legacy-zero",
        [("att-lz1", "claude-code", "anthropic/claude-sonnet-5", 0.10, 1)],
    )
    audit = RunCostAudit(
        run_id="run-legacy-zero",
        provider="openrouter",
        attribution_mode="ephemeral_run_key",
        status="pending",
        usage_start=0.0,
        started_at="2026-11-30T00:00:00Z",
    )
    cost_repo.insert_audit(db_path, audit)
    cost_repo.transition(
        db_path,
        "run-legacy-zero",
        target="settling",
        expected="pending",
    )
    cost_repo.transition(
        db_path,
        "run-legacy-zero",
        target="final",
        expected="settling",
        execution_cost_usd=0.0,
        scoring_cost_usd=0.0,
        total_cost_usd=0.0,
    )
    view_lz = build_run_cost_view(db_path, "run-legacy-zero")
    assert view_lz is not None
    rec_lz = view_lz["reconciliation"]
    assert rec_lz["settled_cost_usd"] == 0.0
    assert rec_lz["estimated_cost_usd"] == pytest.approx(0.10)
    assert rec_lz["drift_usd"] == pytest.approx(-0.10)
    assert rec_lz["drift_ratio"] is None
    assert rec_lz["abs_divergence_ratio"] is None
    assert rec_lz["status"] == "unavailable"


# ---------------------------------------------------------------------------
# 3. Per-Turn X-Octagon-Turn-Id / X-Octagon-Turn-Index Injection Tests
# ---------------------------------------------------------------------------


class _FakeTurnProcess:
    """Minimal asyncio.subprocess.Process stub returning canned stdout lines."""

    def __init__(self, lines: list[str], returncode: int = 0) -> None:
        self.stdout = asyncio.StreamReader()
        for line in lines:
            self.stdout.feed_data((line + "\n").encode("utf-8"))
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode = returncode

    async def wait(self) -> int:
        return self.returncode


class _CapturingLauncher:
    """Captures ExecSpec and optional on-disk config snapshots for every turn."""

    locus = "host"

    def __init__(
        self,
        outputs_per_turn: list[list[str]],
        *,
        snapshot_path_fn: Any = None,
    ) -> None:
        self._outputs = list(outputs_per_turn)
        self._snapshot_path_fn = snapshot_path_fn
        self.captured_specs: list[ExecSpec] = []
        self.captured_configs: list[str | None] = []

    @asynccontextmanager
    async def attempt(self, spec: AttemptSpec):
        outer = self

        class _Sandbox(HostAttemptSandbox):
            def resolve_cli(self, name: str) -> str | None:
                return f"/fake/bin/{name}"

            @asynccontextmanager
            async def exec(self, exec_spec: ExecSpec):
                idx = len(outer.captured_specs)
                outer.captured_specs.append(exec_spec)
                snap: str | None = None
                if outer._snapshot_path_fn is not None:
                    p = outer._snapshot_path_fn(spec)
                    if p is not None and p.is_file():
                        snap = p.read_text(encoding="utf-8")
                outer.captured_configs.append(snap)
                lines = outer._outputs[idx] if idx < len(outer._outputs) else []
                yield _FakeTurnProcess(lines)

        yield _Sandbox(spec)


def _parse_header_lines(raw: str | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not raw:
        return parsed
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        parsed[k.strip().lower()] = v.strip()
    return parsed


def _multi_turn_task(
    *,
    attempt_id: str,
    turns: tuple[ConversationTurn, ...],
    capture_token: str = "cap-tok-123",
    extra_llm_headers: dict[str, str] | None = None,
) -> AdapterRunInput:
    return AdapterRunInput(
        attempt_id=attempt_id,
        task_id="task-multi",
        task_prompt="turn 0 prompt",
        task_context={},
        timeout_seconds=60,
        env_name="demo",
        env_skill_id="octagon/demo",
        env_token="env-tok",
        env_base_url="http://127.0.0.1:8100",
        run_id="run-multi",
        wire_injection=WireInjection(
            enabled=True,
            llm_base_url="http://127.0.0.1:8100/internal/wire-proxy/att/or",
            llm_headers=dict(extra_llm_headers or {"X-Eval-Trace": "trace-abc"}),
            capture_token=capture_token,
        ),
        conversation_turns=turns,
    )


@pytest.mark.asyncio
async def test_claude_code_emits_per_turn_headers_without_cross_turn_leak(
    tmp_path: Path,
) -> None:
    providers = {
        "or-cc": ModelProviderSection(
            kind="anthropic",
            base_url="https://openrouter.ai/api",
            api_key="sk-test",
            custom_headers="X-Static-Tag: static-v1",
        )
    }
    turns = (
        ConversationTurn(turn_id="turn-alpha\r\n", turn_index=0, purpose="task", prompt="first"),
        ConversationTurn(turn_id="turn-beta", turn_index=1, purpose="task", prompt="second"),
    )
    launcher = _CapturingLauncher(
        [
            [json.dumps({"type": "result", "subtype": "success", "is_error": False})],
            [json.dumps({"type": "result", "subtype": "success", "is_error": False})],
        ]
    )
    adapter = ClaudeCodeAdapter(
        model="or-cc/anthropic/claude-sonnet-5",
        providers=providers,
        launcher=launcher,
    )
    task = _multi_turn_task(attempt_id="att-cc-1", turns=turns)

    res = await adapter.run(task, None, tmp_path)
    assert res.status == "completed"
    assert len(launcher.captured_specs) == 2

    h0 = _parse_header_lines(launcher.captured_specs[0].env.get("ANTHROPIC_CUSTOM_HEADERS"))
    h1 = _parse_header_lines(launcher.captured_specs[1].env.get("ANTHROPIC_CUSTOM_HEADERS"))

    assert h0[HEADER_TURN_ID] == "turn-alpha"
    assert h0[HEADER_TURN_INDEX] == "0"
    assert h0["x-octagon-capture-token"] == "cap-tok-123"
    assert h0["x-static-tag"] == "static-v1"
    assert h0["x-eval-trace"] == "trace-abc"
    assert "ANTHROPIC_CUSTOM_HEADERS" in launcher.captured_specs[0].env_keep

    assert h1[HEADER_TURN_ID] == "turn-beta"
    assert h1[HEADER_TURN_INDEX] == "1"
    assert h1["x-octagon-capture-token"] == "cap-tok-123"
    assert h1["x-static-tag"] == "static-v1"
    assert "turn-alpha" not in (launcher.captured_specs[1].env.get("ANTHROPIC_CUSTOM_HEADERS") or "")
    assert "ANTHROPIC_CUSTOM_HEADERS" in launcher.captured_specs[1].env_keep


@pytest.mark.asyncio
async def test_kimi_code_emits_per_turn_headers_in_env_and_config_toml(
    tmp_path: Path,
) -> None:
    providers = {
        "or-kimi": ModelProviderSection(
            kind="openai-chat",
            base_url="https://openrouter.ai/api/v1",
            api_key="sk-kimi",
        )
    }
    turns = (
        ConversationTurn(turn_id="kimi-t0\n", turn_index=0, purpose="task", prompt="step 0"),
        ConversationTurn(turn_id="kimi-t1", turn_index=1, purpose="task", prompt="step 1"),
    )
    launcher = _CapturingLauncher(
        [
            [
                json.dumps({"role": "assistant", "content": "ok0"}),
                json.dumps({"role": "meta", "type": "session.resume_hint", "session_id": "ksess-1"}),
            ],
            [
                json.dumps({"role": "assistant", "content": "ok1"}),
                json.dumps({"role": "meta", "type": "session.resume_hint", "session_id": "ksess-1"}),
            ],
        ],
        snapshot_path_fn=lambda spec: (
            Path(spec.data_path) / "attempts" / spec.attempt_id / ".kimi-iso-home" / "config.toml"
        ),
    )
    adapter = KimiCodeAdapter(
        model="or-kimi/moonshot/kimi-k2",
        providers=providers,
        launcher=launcher,
    )
    task = _multi_turn_task(attempt_id="att-kimi-1", turns=turns)

    res = await adapter.run(task, None, tmp_path)
    assert res.status == "completed"
    assert len(launcher.captured_specs) == 2

    # Check KIMI_CODE_CUSTOM_HEADERS env var per turn
    e0 = _parse_header_lines(launcher.captured_specs[0].env.get("KIMI_CODE_CUSTOM_HEADERS"))
    e1 = _parse_header_lines(launcher.captured_specs[1].env.get("KIMI_CODE_CUSTOM_HEADERS"))
    assert e0[HEADER_TURN_ID] == "kimi-t0"
    assert e0[HEADER_TURN_INDEX] == "0"
    assert e0["x-octagon-capture-token"] == "cap-tok-123"
    assert e1[HEADER_TURN_ID] == "kimi-t1"
    assert e1[HEADER_TURN_INDEX] == "1"
    assert e1["x-octagon-capture-token"] == "cap-tok-123"
    assert "KIMI_CODE_CUSTOM_HEADERS" in launcher.captured_specs[0].env_keep

    # Check config.toml [providers.octagon.custom_headers] per turn
    cfg0 = tomllib.loads(launcher.captured_configs[0] or "")
    cfg1 = tomllib.loads(launcher.captured_configs[1] or "")
    ch0 = {k.lower(): v for k, v in cfg0["providers"]["octagon"]["custom_headers"].items()}
    ch1 = {k.lower(): v for k, v in cfg1["providers"]["octagon"]["custom_headers"].items()}
    assert ch0[HEADER_TURN_ID] == "kimi-t0"
    assert ch0[HEADER_TURN_INDEX] == "0"
    assert ch0["x-octagon-capture-token"] == "cap-tok-123"
    assert ch0["x-eval-trace"] == "trace-abc"
    assert ch1[HEADER_TURN_ID] == "kimi-t1"
    assert ch1[HEADER_TURN_INDEX] == "1"
    assert ch1["x-octagon-capture-token"] == "cap-tok-123"
    assert ch1["x-eval-trace"] == "trace-abc"


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_name,cfg_name", [
    ("opencode", "opencode_config.json"),
    ("mimo-code", "mimo_config.json"),
])
async def test_opencode_family_emits_per_turn_headers_in_config_json(
    tmp_path: Path,
    agent_name: str,
    cfg_name: str,
) -> None:
    providers = {
        "or-oc": ModelProviderSection(
            kind="openai-chat",
            base_url="https://openrouter.ai/api/v1",
            api_key="sk-oc",
        )
    }
    turns = (
        ConversationTurn(turn_id="oc-t0\r\n", turn_index=0, purpose="task", prompt="first"),
        ConversationTurn(turn_id="oc-t1", turn_index=1, purpose="task", prompt="second"),
    )
    launcher = _CapturingLauncher(
        [
            [json.dumps({"type": "text", "sessionID": "ses-1", "part": {"type": "text", "text": "r0"}})],
            [json.dumps({"type": "text", "sessionID": "ses-1", "part": {"type": "text", "text": "r1"}})],
        ],
        snapshot_path_fn=lambda spec: (
            Path(spec.data_path) / "attempts" / spec.attempt_id / cfg_name
        ),
    )
    adapter = OpencodeFamilyAdapter(
        agent_name=agent_name,
        model="or-oc/openai/gpt-5.4",
        providers=providers,
        launcher=launcher,
    )
    task = _multi_turn_task(attempt_id=f"att-{agent_name}-1", turns=turns)

    res = await adapter.run(task, None, tmp_path)
    assert res.status == "completed"
    assert len(launcher.captured_specs) == 2

    cfg0 = json.loads(launcher.captured_configs[0] or "{}")
    cfg1 = json.loads(launcher.captured_configs[1] or "{}")
    h0 = {k.lower(): v for k, v in cfg0["provider"]["octagon"]["options"]["headers"].items()}
    h1 = {k.lower(): v for k, v in cfg1["provider"]["octagon"]["options"]["headers"].items()}

    assert h0[HEADER_TURN_ID] == "oc-t0"
    assert h0[HEADER_TURN_INDEX] == "0"
    assert h0["x-octagon-capture-token"] == "cap-tok-123"
    assert h0["x-eval-trace"] == "trace-abc"

    assert h1[HEADER_TURN_ID] == "oc-t1"
    assert h1[HEADER_TURN_INDEX] == "1"
    assert h1["x-octagon-capture-token"] == "cap-tok-123"
    assert h1["x-eval-trace"] == "trace-abc"
