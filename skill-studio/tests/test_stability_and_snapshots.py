"""T2/T3 验收测试：快照演进链、ZIP 导入、Diff、异步多模型稳定性压测、复测与 Passport。

覆盖范围：
- 兼容迁移：旧库自动补齐 ``parent_snapshot_hash`` / ``note`` / ``mode`` 等列，触发器不被破坏；
- 快照血缘 + 备注 + 逐文件 Unified Diff + 版本演进摘要；
- ZIP 导入三种传输形态（raw / JSON base64 / multipart）与安全校验（穿越、绝对路径、炸弹、缺 SKILL.md）；
- OctagonClient 终态轮询（running → running → completed）与 ``list_envs`` / ``list_models``；
- ``stability`` 模式只提交实验组、``async_mode`` 实时进度、两段式复测；
- Kernel 目录代理；
- ``stability`` 模式 Passport（control=None）含 ``minimum_stable_model`` 与 ``infra_error`` 剔除。
"""

from __future__ import annotations

import base64
import copy
import io
import json
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from skill_studio.app import StudioSettings, create_app
from skill_studio.db import StudioDB
from skill_studio.octagon_client import (
    NON_TERMINAL_EXECUTION_STATUSES,
    SUPPORTED_AGENTS,
    TERMINAL_EXECUTION_STATUSES,
    EvidenceBundle,
    OctagonClient,
    RunSpec,
    Verdict,
)
from skill_studio.passport import (
    build_passport,
    verify_passport_hash,
    verify_passport_signature,
)


# ============================================================================
# Mock Octagon Kernel（终态轮询、目录代理、并发安全、可阻塞闸门）
# ============================================================================


class MockKernel:
    """内存态 Octagon 兼容内核，模拟 runs / evidence / verdict / envs / models。"""

    def __init__(
        self,
        plans: dict[tuple[str, str, str], dict[str, Any]] | None = None,
        *,
        running_polls: int = 0,
        envs: list[dict[str, Any]] | None = None,
        models: list[dict[str, Any]] | None = None,
        models_shape: str = "items",
        fail_envs: bool = False,
    ) -> None:
        self.plans = plans or {}
        self.running_polls = running_polls
        self.envs = envs if envs is not None else [
            {
                "name": "example-coding",
                "version": "v1",
                "task_ids": ["sum_of_squares"],
            }
        ]
        self.models = models if models is not None else [
            {"id": "qwen/qwen3.8-max", "provider": "qianwen"},
            {"id": "deepseek-v4.1-flash", "provider": "deepseek"},
        ]
        self.models_shape = models_shape
        self.fail_envs = fail_envs

        self.attempts: dict[str, dict[str, Any]] = {}
        self.run_ids: set[str] = set()
        self.created_runs: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.events: list[tuple[str, str]] = []
        self.poll_counts: dict[str, int] = {}

        self.gate: threading.Event | None = None
        self.gate_reached = threading.Event()
        self._lock = threading.RLock()

    # ---------- plans / attempt construction ----------

    def _plan(self, agent: str, model: str, role: str) -> dict[str, Any]:
        plan = self.plans.get((agent, model, role))
        if plan is None:
            plan = {
                "decision": "pass",
                "cost_usd": 0.10 if role == "control" else 0.12,
                "duration_seconds": 10.0 if role == "control" else 12.0,
            }
        return plan

    @staticmethod
    def _gates_for(decision: str) -> list[dict[str, Any]]:
        if decision in ("pass", "warn"):
            return [
                {
                    "id": "runtime_artifact_readable",
                    "layer": "L1",
                    "status": "passed",
                    "probe_certified": True,
                },
                {
                    "id": "excel_reconciliation_balance",
                    "layer": "L2",
                    "status": "passed",
                    "probe_certified": True,
                },
            ]
        if decision == "block":
            return [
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
                    "detail": "Summary diff = +128.50",
                },
            ]
        return [
            {
                "id": "execution_completed",
                "layer": "L1",
                "status": "failed",
                "probe_certified": True,
                "detail": "Infrastructure failure: upstream_502",
            }
        ]

    def _build_attempt(
        self,
        spec: RunSpec,
        *,
        attempt_id: str,
        task_id: str,
        role: str,
        repeat: int,
    ) -> dict[str, Any]:
        plan = self._plan(spec.target.agent, spec.target.model, role)
        if role == "treatment" and isinstance(plan.get("decisions"), list):
            decisions = plan["decisions"]
            decision = str(decisions[repeat % len(decisions)])
        else:
            decision = str(plan.get("decision", "pass"))
        failure_kind = plan.get("failure_kind")
        is_infra = decision == "infra_error" or failure_kind == "infra"
        if not is_infra:
            failure_kind = None

        provenance = {
            "schema_version": "octagon-attempt-provenance-v1",
            "env_dir_hash": f"sha256:env-{spec.env_ref.name}",
            "task_hash": f"sha256:task-{task_id}",
            "input_snapshot_ref": f"sha256:input-{attempt_id}",
            "agent": spec.target.agent,
            "agent_cli_version": "mock-kernel/1.0.0",
            "model_declared": spec.target.model,
            "model_verified": None if is_infra else spec.target.model,
            "model_integrity": "not_observed" if is_infra else "verified",
            "task_id": task_id,
            "manifest_ref": f"sha256:manifest-{spec.env_ref.name}",
            "provenance_complete": not is_infra,
        }
        if is_infra:
            cost = {
                "source": "unknown",
                "status": "settling",
                "total_usd": None,
                "prompt_tokens": None,
                "completion_tokens": None,
                "duration_seconds": None,
            }
        else:
            cost = {
                "source": "upstream_usage",
                "status": "settled",
                "total_usd": float(
                    plan.get("cost_usd", 0.10 if role == "control" else 0.12)
                ),
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "duration_seconds": float(
                    plan.get("duration_seconds", 10.0 if role == "control" else 12.0)
                ),
            }
        evidence = {
            "schema_version": "octagon-evidence-bundle-v1",
            "attempt_id": attempt_id,
            "run_id": spec.run_id,
            "execution_status": "failed" if is_infra else "completed",
            "failure_kind": failure_kind,
            "provenance": provenance,
            "evidence": {
                "atif_uri": f"file:///tmp/octagon/attempts/{attempt_id}/trajectory.atif.json",
                "artifacts_dir": f"file:///tmp/octagon/attempts/{attempt_id}/workspace_frozen",
                "artifacts_manifest_hash": f"sha256:artifacts-{attempt_id}",
                "wire_summary": {
                    "coverage": "full",
                    "claims_checked": 4,
                    "unverified_claims": 0,
                    "security_events": [],
                },
            },
            "cost": cost,
        }
        if decision == "warn":
            reason = "L3 soft finding warning"
        elif decision == "block":
            reason = "L2 hard gate failed: excel_reconciliation_balance"
        elif decision == "infra_error":
            reason = "Infrastructure failure: upstream_502"
        else:
            reason = "All hard gates passed"
        verdict = {
            "schema_version": "octagon-verdict-v1",
            "verdict_id": f"vrd_{attempt_id}",
            "attempt_id": attempt_id,
            "decision": decision,
            "decision_reason": reason,
            "provenance": {
                **provenance,
                "eval_plan_hash": f"sha256:plan-{spec.env_ref.name}",
                "scorer_version": "evals-v2.1",
            },
            "hard_gates": self._gates_for(decision),
            "soft_findings": [],
            "requested_changes": [],
            "diff_vs_baseline": None,
            "replay_cmd": f"octagon replay --verdict vrd_{attempt_id}",
        }
        return {
            "spec": spec,
            "role": role,
            "task_id": task_id,
            "evidence": evidence,
            "verdict": verdict,
        }

    # ---------- HTTP handler ----------

    def handle(self, request: httpx.Request) -> httpx.Response:
        body: Any = None
        if request.content:
            try:
                body = json.loads(request.content.decode("utf-8"))
            except ValueError:
                body = None
        with self._lock:
            self.requests.append(
                {
                    "method": request.method,
                    "path": request.url.path,
                    "body": body,
                    "params": dict(request.url.params),
                }
            )
        path = request.url.path

        if request.method == "POST" and path == "/api/v1/runs":
            return self._create_run(body)

        evidence_match = re.fullmatch(r"/api/v1/attempts/([^/]+)/evidence", path)
        if request.method == "GET" and evidence_match:
            return self._get_evidence(unquote(evidence_match.group(1)))

        verdict_match = re.fullmatch(r"/api/v1/attempts/([^/]+)/verdict", path)
        if request.method == "GET" and verdict_match:
            return self._get_verdict(unquote(verdict_match.group(1)))

        if request.method == "GET" and path == "/api/envs":
            if self.fail_envs:
                return httpx.Response(
                    500, json={"error_code": "kernel_broken", "message": "boom"}
                )
            return httpx.Response(200, json={"items": list(self.envs)})

        if request.method == "GET" and path == "/api/models":
            if self.models_shape == "raw":
                return httpx.Response(200, json=list(self.models))
            if self.models_shape == "models":
                return httpx.Response(200, json={"models": list(self.models)})
            return httpx.Response(200, json={"items": list(self.models)})

        return httpx.Response(
            404, json={"error_code": "not_found", "message": f"no route {path}"}
        )

    def _create_run(self, body: Any) -> httpx.Response:
        try:
            spec = RunSpec.model_validate(body)
        except ValidationError as exc:
            return httpx.Response(
                400, json={"error_code": "invalid_run_spec", "message": str(exc)}
            )
        if spec.target.agent not in SUPPORTED_AGENTS:
            return httpx.Response(
                400,
                json={
                    "error_code": "invalid_run_spec",
                    "message": f"unsupported agent {spec.target.agent!r}",
                },
            )
        role = spec.metadata.get("role")
        if role not in ("control", "treatment"):
            role = "treatment" if spec.assets else "control"
        if role == "control" and spec.assets:
            return httpx.Response(
                400,
                json={
                    "error_code": "invalid_run_spec",
                    "message": "control run must not carry assets",
                },
            )
        if role == "treatment" and not spec.assets:
            return httpx.Response(
                400,
                json={
                    "error_code": "invalid_run_spec",
                    "message": "treatment run must carry at least one asset",
                },
            )

        with self._lock:
            if spec.run_id in self.run_ids:
                return httpx.Response(
                    409,
                    json={
                        "error_code": "run_already_exists",
                        "message": "run_id already exists",
                    },
                )
            self.run_ids.add(spec.run_id)
            self.created_runs.append(spec.model_dump(mode="json"))

            task_ids = list(spec.env_ref.task_ids) or [f"{spec.run_id}_task"]
            safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", spec.run_id)
            attempt_ids: list[str] = []
            counter = 0
            for task_id in task_ids:
                for repeat_index in range(max(1, spec.budget.repeats)):
                    counter += 1
                    attempt_id = f"att_{safe_run_id}_{counter:02d}"
                    self.attempts[attempt_id] = self._build_attempt(
                        spec,
                        attempt_id=attempt_id,
                        task_id=task_id,
                        role=role,
                        repeat=repeat_index,
                    )
                    attempt_ids.append(attempt_id)
        return httpx.Response(
            201,
            json={
                "run_id": spec.run_id,
                "attempt_ids": attempt_ids,
                "status": "completed",
            },
        )

    def _get_evidence(self, attempt_id: str) -> httpx.Response:
        if self.gate is not None:
            self.gate_reached.set()
            self.gate.wait(timeout=10)

        with self._lock:
            record = self.attempts.get(attempt_id)
            if record is None:
                return httpx.Response(
                    404,
                    json={
                        "error_code": "attempt_not_found",
                        "message": "attempt not found",
                    },
                )
            polls = self.poll_counts.get(attempt_id, 0)
            if polls < self.running_polls:
                self.poll_counts[attempt_id] = polls + 1
                evidence = copy.deepcopy(record["evidence"])
                evidence["execution_status"] = "running"
                self.events.append(("evidence", "running"))
                return httpx.Response(200, json=evidence)
            self.events.append(("evidence", "terminal"))
            return httpx.Response(200, json=record["evidence"])

    def _get_verdict(self, attempt_id: str) -> httpx.Response:
        with self._lock:
            record = self.attempts.get(attempt_id)
            if record is None:
                return httpx.Response(
                    404,
                    json={
                        "error_code": "attempt_not_found",
                        "message": "attempt not found",
                    },
                )
            self.events.append(("verdict", attempt_id))
            return httpx.Response(200, json=record["verdict"])


# ============================================================================
# helpers / fixtures
# ============================================================================


ENV_REF = {"name": "example-coding", "version": "v1", "task_ids": ["sum_of_squares"]}
BUDGET = {"timeout_seconds": 300, "max_cost_usd": 1.5, "repeats": 1}

V1_CONTENT = {
    "files": [
        {"path": "SKILL.md", "content": "# Skill v1\nstep one\n"},
        {"path": "scripts/run.py", "content": "print('v1')\n"},
    ],
    "entrypoint": "scripts/run.py",
}

V2_CONTENT = {
    "files": [
        {"path": "SKILL.md", "content": "# Skill v2\nstep one\nstep two\n"},
        {"path": "references/guide.md", "content": "# Guide\n"},
    ],
    "entrypoint": "scripts/run.py",
}


def _make_app(
    tmp_path: Path,
    kernel: MockKernel,
    *,
    wait_timeout: float = 5.0,
    poll_interval: float = 0.002,
    kernel_web_base_url: str | None = None,
    secret: str | None = "unit-test-secret",
):
    db_path = tmp_path / "skill_studio.db"
    db = StudioDB(db_path)
    client = OctagonClient(
        "http://octagon.test",
        wait_timeout=wait_timeout,
        poll_interval=poll_interval,
        transport=httpx.MockTransport(kernel.handle),
    )
    settings_kwargs: dict[str, Any] = {
        "db_path": str(db_path),
        "passport_secret": secret,
        "passport_ttl_days": 30,
        "octagon_wait_timeout_seconds": wait_timeout,
        "octagon_poll_interval_seconds": poll_interval,
    }
    if kernel_web_base_url is not None:
        settings_kwargs["kernel_web_base_url"] = kernel_web_base_url
    settings = StudioSettings(**settings_kwargs)
    app = create_app(db=db, octagon_client=client, settings=settings)
    return TestClient(app), db, client, settings


def _register_asset(
    http: TestClient,
    *,
    asset_id: str = "finance-amortization",
    kind: str = "skill",
    content: dict[str, Any] | None = None,
    note: str | None = None,
    parent_snapshot_hash: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    response = http.post(
        "/v1/assets",
        json={
            "kind": kind,
            "asset_id": asset_id,
            "name": f"{asset_id} skill",
            "source": "blade-hub",
            "source_revision": "rev-1",
            "metadata": {"team": "finance"},
        },
    )
    assert response.status_code == 201, response.text
    asset = response.json()
    payload: dict[str, Any] = {"content": content or V1_CONTENT}
    if note is not None:
        payload["note"] = note
    if parent_snapshot_hash is not None:
        payload["parent_snapshot_hash"] = parent_snapshot_hash
    snapshot_response = http.post(
        f"/v1/assets/{asset['id']}/snapshots", json=payload
    )
    assert snapshot_response.status_code == 201, snapshot_response.text
    return asset, snapshot_response.json()


def _benchmark_payload(
    asset_pk: str,
    snapshot_hash: str,
    targets: list[dict[str, str]],
    *,
    repeats: int = 1,
    mode: str | None = None,
    async_mode: bool | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "asset_id": asset_pk,
        "snapshot_hash": snapshot_hash,
        "targets": targets,
        "env_ref": ENV_REF,
        "budget": {**BUDGET, "repeats": repeats},
        "metadata": {"trigger": "pr#142"},
    }
    if mode is not None:
        payload["mode"] = mode
    if async_mode is not None:
        payload["async_mode"] = async_mode
    return payload


def _poll_benchmark(
    http: TestClient, benchmark_id: str, *, timeout: float = 10.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = http.get(f"/v1/benchmarks/{benchmark_id}").json()
        if last.get("status") in ("completed", "failed"):
            return last
        time.sleep(0.005)
    raise AssertionError(f"benchmark {benchmark_id} 未在 {timeout}s 内完成：{last}")


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return buffer.getvalue()


# ============================================================================
# 1. 兼容迁移：旧库自动补列且不破坏不可变触发器
# ============================================================================


LEGACY_SCHEMA = """
CREATE TABLE assets (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    blade_hub_asset_id TEXT NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'blade-hub',
    source_revision TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE snapshots (
    snapshot_hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    blade_hub_asset_id TEXT NOT NULL,
    source TEXT NOT NULL,
    source_revision TEXT,
    canonical_json TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE asset_snapshots (
    asset_pk TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    source_revision TEXT,
    registered_at TEXT NOT NULL,
    PRIMARY KEY (asset_pk, snapshot_hash)
);
CREATE TABLE benchmarks (
    id TEXT PRIMARY KEY,
    asset_pk TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    run_spec_hash TEXT,
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TRIGGER snapshots_immutable_update
BEFORE UPDATE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'snapshot_immutable');
END;
CREATE TRIGGER snapshots_immutable_delete
BEFORE DELETE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'snapshot_immutable');
END;
"""


def test_legacy_schema_migrates_columns_without_breaking_triggers(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.db"
    legacy_hash = "sha256:" + "1" * 64
    with sqlite3.connect(db_path) as conn:
        conn.executescript(LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO assets(id, kind, blade_hub_asset_id, name, source,"
            " source_revision, metadata_json, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "ast_legacy",
                "skill",
                "legacy-skill",
                "Legacy Skill",
                "blade-hub",
                "rev-0",
                "{}",
                "2026-12-01T00:00:00.000Z",
                "2026-12-01T00:00:00.000Z",
            ),
        )
        conn.execute(
            "INSERT INTO snapshots(snapshot_hash, kind, blade_hub_asset_id,"
            " source, source_revision, canonical_json, size_bytes, created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                legacy_hash,
                "skill",
                "legacy-skill",
                "blade-hub",
                "rev-0",
                json.dumps({"content": {"files": []}}),
                2,
                "2026-12-01T00:00:00.000Z",
            ),
        )
        conn.execute(
            "INSERT INTO asset_snapshots(asset_pk, snapshot_hash, source_revision,"
            " registered_at) VALUES(?,?,?,?)",
            ("ast_legacy", legacy_hash, "rev-0", "2026-12-01T00:00:00.000Z"),
        )
        conn.execute(
            "INSERT INTO benchmarks(id, asset_pk, snapshot_hash, status,"
            " request_json, created_at) VALUES(?,?,?,?,?,?)",
            (
                "bch_legacy",
                "ast_legacy",
                legacy_hash,
                "completed",
                "{}",
                "2026-12-01T00:00:00.000Z",
            ),
        )

    db = StudioDB(db_path)  # 触发 initialize() 中的幂等迁移

    with db.connection() as conn:
        snapshot_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(asset_snapshots)")
        }
        benchmark_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(benchmarks)")
        }
    assert {"parent_snapshot_hash", "note"} <= snapshot_columns
    assert {"mode", "parent_benchmark_id", "progress_json"} <= benchmark_columns

    # 旧数据仍可读取，新列缺省为 None
    legacy_snapshot = db.get_snapshot(legacy_hash)
    assert legacy_snapshot["note"] is None
    assert legacy_snapshot["parent_snapshot_hash"] is None
    legacy_benchmark = db.get_benchmark("bch_legacy")
    assert legacy_benchmark["mode"] is None
    assert legacy_benchmark["parent_benchmark_id"] is None

    # 迁移后仍可创建带血缘的新快照
    child = db.create_snapshot(
        "ast_legacy",
        content={"files": [{"path": "SKILL.md", "content": "# v2"}]},
        parent_snapshot_hash=legacy_hash,
        note="legacy migration child",
    )
    assert child["parent_snapshot_hash"] == legacy_hash
    assert child["note"] == "legacy migration child"

    # 不可变触发器依然生效
    with db.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="snapshot_immutable"):
            conn.execute(
                "UPDATE snapshots SET size_bytes = 0 WHERE snapshot_hash = ?",
                (legacy_hash,),
            )

    # 幂等：重复初始化不应报错
    StudioDB(db_path)
    assert len(db.list_asset_snapshots("ast_legacy")) == 2


# ============================================================================
# 2. 快照演进链 + 备注 + Unified Diff + 版本演进摘要
# ============================================================================


def test_snapshot_parent_note_diff_and_version_summary(tmp_path: Path) -> None:
    kernel = MockKernel()
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, v1 = _register_asset(http, note="v1 初始版本")
        assert v1["note"] == "v1 初始版本"
        assert v1["parent_snapshot_hash"] is None

        v2_response = http.post(
            f"/v1/assets/{asset['id']}/snapshots",
            json={
                "content": V2_CONTENT,
                "parent_snapshot_hash": v1["snapshot_hash"],
                "note": "v2 补 step two 并拆出 references",
            },
        )
        assert v2_response.status_code == 201, v2_response.text
        v2 = v2_response.json()
        assert v2["parent_snapshot_hash"] == v1["snapshot_hash"]
        assert v2["note"] == "v2 补 step two 并拆出 references"
        assert v2["snapshot_hash"] != v1["snapshot_hash"]

        # 未注册的父快照 → 404
        bad_parent = http.post(
            f"/v1/assets/{asset['id']}/snapshots",
            json={
                "content": {"files": [{"path": "SKILL.md", "content": "# x"}]},
                "parent_snapshot_hash": "sha256:" + "9" * 64,
            },
        )
        assert bad_parent.status_code == 404
        assert bad_parent.json()["error"]["code"] == "parent_snapshot_not_found"

        # 列表与详情均返回血缘/备注
        listed = http.get(f"/v1/assets/{asset['id']}/snapshots").json()
        by_hash = {item["snapshot_hash"]: item for item in listed["items"]}
        assert by_hash[v2["snapshot_hash"]]["parent_snapshot_hash"] == v1["snapshot_hash"]
        assert by_hash[v2["snapshot_hash"]]["note"].startswith("v2")
        fetched = http.get(f"/v1/snapshots/{v2['snapshot_hash']}").json()
        assert fetched["note"].startswith("v2")

        # 逐文件 Unified Diff
        diff_response = http.get(
            "/v1/snapshots/diff",
            params={"left": v1["snapshot_hash"], "right": v2["snapshot_hash"]},
        )
        assert diff_response.status_code == 200, diff_response.text
        diff = diff_response.json()
        assert diff["summary"]["added"] == 1
        assert diff["summary"]["removed"] == 1
        assert diff["summary"]["modified"] == 1
        assert diff["summary"]["unchanged"] == 0
        assert diff["added"] == ["references/guide.md"]
        assert diff["removed"] == ["scripts/run.py"]
        assert diff["modified"] == ["SKILL.md"]
        assert "--- left/SKILL.md" in diff["unified_diff"]
        assert "+++ right/SKILL.md" in diff["unified_diff"]
        assert "-step one" not in diff["unified_diff"].splitlines()
        assert "+step two" in diff["unified_diff"]
        assert "--- /dev/null" in diff["unified_diff"]
        statuses = {entry["path"]: entry["status"] for entry in diff["files"]}
        assert statuses == {
            "references/guide.md": "added",
            "scripts/run.py": "removed",
            "SKILL.md": "modified",
        }

        # 同一快照 diff → 全零
        same = http.get(
            "/v1/snapshots/diff",
            params={"left": v1["snapshot_hash"], "right": v1["snapshot_hash"]},
        ).json()
        assert same["summary"] == {
            "added": 0,
            "removed": 0,
            "modified": 0,
            "unchanged": 2,
            "changed": 0,
            "left_files": 2,
            "right_files": 2,
        }

        # 未知快照 → 404
        unknown = http.get(
            "/v1/snapshots/diff",
            params={"left": v1["snapshot_hash"], "right": "sha256:" + "f" * 64},
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "snapshot_not_found"

        # 跑一次 stability 压测后，版本演进摘要应挂到对应快照
        kernel.plans[("dsh", "deepseek-v4.1", "treatment")] = {"decision": "block"}
        targets = [
            {"agent": "codex", "model": "gpt-5.2-codex"},
            {"agent": "dsh", "model": "deepseek-v4.1"},
        ]
        benchmark = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                v2["snapshot_hash"],
                targets,
                repeats=2,
                mode="stability",
            ),
        )
        assert benchmark.status_code == 201, benchmark.text
        versions = http.get(f"/v1/assets/{asset['id']}/versions").json()
        by_hash = {item["snapshot_hash"]: item for item in versions["items"]}
        assert by_hash[v1["snapshot_hash"]]["latest_benchmark"] is None
        summary = by_hash[v2["snapshot_hash"]]["latest_benchmark"]
        assert summary["mode"] == "stability"
        assert summary["total_runs"] == 4
        assert summary["passed_runs"] == 2
        assert summary["capability_runs"] == 4
        assert summary["infra_runs"] == 0
        assert summary["pass_rate"] == pytest.approx(0.5)
        assert summary["avg_decision_score"] == pytest.approx(0.5)
        per_model = {entry["agent"]: entry for entry in summary["per_model"]}
        assert per_model["codex"]["runs"] == 2
        assert per_model["codex"]["passed_runs"] == 2
        assert per_model["codex"]["pass_rate"] == pytest.approx(1.0)
        assert per_model["codex"]["avg_decision_score"] == pytest.approx(1.0)
        assert per_model["dsh"]["pass_rate"] == pytest.approx(0.0)
        assert per_model["dsh"]["avg_decision_score"] == pytest.approx(0.0)

        detail = http.get(f"/v1/assets/{asset['id']}").json()
        detail_by_hash = {
            item["snapshot_hash"]: item for item in detail["snapshots"]
        }
        assert (
            detail_by_hash[v2["snapshot_hash"]]["latest_benchmark"]["total_runs"] == 4
        )
        assert detail_by_hash[v1["snapshot_hash"]]["note"] == "v1 初始版本"
    finally:
        client.close()


# ============================================================================
# 3. ZIP 导入：raw / JSON base64 / multipart + 安全校验
# ============================================================================


def test_import_zip_raw_json_multipart_and_safety(tmp_path: Path) -> None:
    kernel = MockKernel()
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset_response = http.post(
            "/v1/assets",
            json={
                "kind": "skill",
                "asset_id": "zip-skill",
                "name": "Zip Skill",
                "source_revision": "rev-1",
            },
        )
        assert asset_response.status_code == 201
        asset_pk = asset_response.json()["id"]
        url = f"/v1/assets/{asset_pk}/import-zip"

        zip_payload = _zip_bytes(
            {
                "SKILL.md": b"# Zip Skill\n",
                "scripts/run.py": b"print('zip')\n",
                "assets/logo.png": b"\x89PNG\r\n\x1a\n\x00\x01",
            }
        )

        # 1) raw application/zip
        raw = http.post(
            url, content=zip_payload, headers={"content-type": "application/zip"}
        )
        assert raw.status_code == 201, raw.text
        raw_snapshot = raw.json()
        assert raw_snapshot["file_count"] == 3
        assert raw_snapshot["file_paths"] == [
            "SKILL.md",
            "assets/logo.png",
            "scripts/run.py",
        ]
        files = {item["path"]: item for item in raw_snapshot["content"]["files"]}
        assert files["SKILL.md"]["content"] == "# Zip Skill\n"
        assert files["scripts/run.py"]["content"] == "print('zip')\n"
        assert files["assets/logo.png"]["encoding"] == "base64"
        assert base64.b64decode(files["assets/logo.png"]["content"]).startswith(
            b"\x89PNG"
        )

        # 2) JSON + zip_base64（同内容 → 幂等快照），并带 note / 血缘
        json_response = http.post(
            url,
            json={
                "zip_base64": base64.b64encode(zip_payload).decode("ascii"),
                "filename": "zip-skill.zip",
                "note": "imported via json",
            },
        )
        assert json_response.status_code == 201, json_response.text
        json_snapshot = json_response.json()
        assert json_snapshot["snapshot_hash"] == raw_snapshot["snapshot_hash"]
        assert json_snapshot["note"] == "imported via json"

        # 3) multipart（无需 python-multipart 也能解析）
        multipart = http.post(
            url,
            files={"file": ("zip-skill.zip", zip_payload, "application/zip")},
            data={"note": "multipart note"},
        )
        assert multipart.status_code == 201, multipart.text
        assert multipart.json()["snapshot_hash"] == raw_snapshot["snapshot_hash"]
        assert multipart.json()["note"] == "multipart note"

        # 4) 顶层目录自动剥离
        nested = _zip_bytes(
            {
                "my-skill/SKILL.md": b"# Nested\n",
                "my-skill/scripts/run.py": b"print(1)\n",
            }
        )
        nested_response = http.post(
            url, content=nested, headers={"content-type": "application/zip"}
        )
        assert nested_response.status_code == 201, nested_response.text
        assert nested_response.json()["file_paths"] == [
            "SKILL.md",
            "scripts/run.py",
        ]

        # 5) 路径穿越 / 绝对路径 / 缺 SKILL.md / 重复路径
        traversal = http.post(
            url,
            content=_zip_bytes({"../evil.md": b"x", "SKILL.md": b"#"}),
            headers={"content-type": "application/zip"},
        )
        assert traversal.status_code == 422
        assert traversal.json()["error"]["code"] == "zip_path_traversal"

        absolute = http.post(
            url,
            content=_zip_bytes({"/etc/passwd": b"x", "SKILL.md": b"#"}),
            headers={"content-type": "application/zip"},
        )
        assert absolute.status_code == 422
        assert absolute.json()["error"]["code"] == "zip_absolute_path"

        missing_skill = http.post(
            url,
            content=_zip_bytes({"README.md": b"x"}),
            headers={"content-type": "application/zip"},
        )
        assert missing_skill.status_code == 422
        assert missing_skill.json()["error"]["code"] == "skill_md_missing"

        too_many = http.post(
            url,
            content=_zip_bytes(
                {
                    "SKILL.md": b"#",
                    **{f"files/f{index}.txt": b"x" for index in range(200)},
                }
            ),
            headers={"content-type": "application/zip"},
        )
        assert too_many.status_code == 413
        assert too_many.json()["error"]["code"] == "zip_too_many_files"

        bomb = http.post(
            url,
            content=_zip_bytes(
                {"SKILL.md": b"#", "big.bin": b"\x00" * (21 * 1024 * 1024)}
            ),
            headers={"content-type": "application/zip"},
        )
        assert bomb.status_code == 413
        assert bomb.json()["error"]["code"] == "zip_too_large"

        # 非法 JSON / 缺载荷 / 未知资产
        bad_json = http.post(
            url, content=b"{not json", headers={"content-type": "application/json"}
        )
        assert bad_json.status_code == 422
        assert bad_json.json()["error"]["code"] == "invalid_json"

        empty = http.post(
            url, content=b"", headers={"content-type": "application/zip"}
        )
        assert empty.status_code == 422
        assert empty.json()["error"]["code"] == "zip_payload_missing"

        unknown_asset = http.post(
            "/v1/assets/ast_missing/import-zip",
            content=zip_payload,
            headers={"content-type": "application/zip"},
        )
        assert unknown_asset.status_code == 404
        assert unknown_asset.json()["error"]["code"] == "asset_not_found"
    finally:
        client.close()


# ============================================================================
# 4. OctagonClient：终态轮询 + 目录发现
# ============================================================================


def _treatment_spec(run_id: str = "run-t") -> RunSpec:
    return RunSpec.model_validate(
        {
            "run_id": run_id,
            "target": {
                "agent": "codex",
                "model": "gpt-5.2-codex",
                "policy_mode": "eval_unrestricted",
            },
            "env_ref": ENV_REF,
            "assets": [
                {
                    "kind": "skill",
                    "source": "blade-hub",
                    "asset_id": "finance-amortization",
                    "snapshot_hash": "sha256:" + "a" * 64,
                }
            ],
            "budget": BUDGET,
            "metadata": {"role": "treatment"},
        }
    )


def test_terminal_status_polling_waits_for_terminal_before_verdict() -> None:
    assert "scored" in TERMINAL_EXECUTION_STATUSES
    assert "completed" in TERMINAL_EXECUTION_STATUSES
    assert "running" in NON_TERMINAL_EXECUTION_STATUSES
    assert "queued" in NON_TERMINAL_EXECUTION_STATUSES
    assert TERMINAL_EXECUTION_STATUSES.isdisjoint(NON_TERMINAL_EXECUTION_STATUSES)

    kernel = MockKernel(running_polls=3)
    client = OctagonClient(
        "http://octagon.test",
        wait_timeout=5.0,
        poll_interval=0.001,
        transport=httpx.MockTransport(kernel.handle),
    )
    try:
        created = client.create_run(_treatment_spec())
        evidence, verdict = client.collect_attempt(created.attempt_ids[0])
        assert isinstance(evidence, EvidenceBundle)
        assert isinstance(verdict, Verdict)
        assert evidence.execution_status == "completed"
        assert verdict.decision == "pass"

        # running → running → running → completed，随后才拉取一次 verdict
        assert kernel.events == (
            [("evidence", "running")] * 3
            + [("evidence", "terminal")]
            + [("verdict", created.attempt_ids[0])]
        )
        assert kernel.poll_counts[created.attempt_ids[0]] == 3

        # 超时兜底：不断言终态时也不会挂死（deadline 已到则直接取 verdict）
        stuck = MockKernel(running_polls=999)
        stuck_client = OctagonClient(
            "http://octagon.test",
            wait_timeout=0.0,
            poll_interval=0.001,
            transport=httpx.MockTransport(stuck.handle),
        )
        try:
            created_stuck = stuck_client.create_run(_treatment_spec("run-stuck"))
            stuck_evidence, stuck_verdict = stuck_client.collect_attempt(
                created_stuck.attempt_ids[0], timeout=0.0
            )
            assert stuck_evidence.execution_status == "running"
            assert stuck_verdict.decision == "pass"
            assert len(stuck.events) == 2
        finally:
            stuck_client.close()
    finally:
        client.close()


def test_octagon_client_list_envs_and_models() -> None:
    kernel = MockKernel(models_shape="models")
    client = OctagonClient(
        "http://octagon.test", transport=httpx.MockTransport(kernel.handle)
    )
    try:
        envs = client.list_envs()
        assert envs == kernel.envs
        assert client.envs_url == "http://octagon.test/api/envs"

        models = client.list_models()
        assert models == kernel.models
        assert client.models_url == "http://octagon.test/api/models"

        paths = {request["path"] for request in kernel.requests}
        assert {"/api/envs", "/api/models"} <= paths

        # 裸 JSON 数组形态同样兼容
        raw_kernel = MockKernel(models_shape="raw")
        raw_client = OctagonClient(
            "http://octagon.test", transport=httpx.MockTransport(raw_kernel.handle)
        )
        try:
            assert raw_client.list_models() == raw_kernel.models
        finally:
            raw_client.close()

        # base_url 自带 /api 前缀时不重复拼接
        api_client = OctagonClient(
            "http://octagon.test/api", transport=httpx.MockTransport(kernel.handle)
        )
        try:
            assert api_client.envs_url == "http://octagon.test/api/envs"
            assert api_client.list_envs() == kernel.envs
        finally:
            api_client.close()
    finally:
        client.close()


# ============================================================================
# 5. stability 模式：只提交实验组 + 异步实时进度
# ============================================================================


def test_stability_mode_async_progress_and_no_control_runs(tmp_path: Path) -> None:
    plans: dict[tuple[str, str, str], dict[str, Any]] = {
        ("codex", "gpt-5.2-codex", "treatment"): {
            "decisions": ["pass", "block"]
        },
        ("claude-code", "claude-opus-4.6", "treatment"): {"decision": "pass"},
    }
    kernel = MockKernel(plans)
    kernel.gate = threading.Event()  # 阻塞第一次 evidence，稳定观察 running 进度
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http)
        targets = [
            {"agent": "codex", "model": "gpt-5.2-codex"},
            {"agent": "claude-code", "model": "claude-opus-4.6"},
        ]
        response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                targets,
                repeats=2,
                mode="stability",
                async_mode=True,
            ),
        )
        assert response.status_code == 202, response.text
        started = response.json()
        assert started["status"] == "running"
        assert started["mode"] == "stability"
        assert started["async_mode"] is True
        assert started["observations"] == []
        assert started["progress"]["total_targets"] == 2
        assert started["progress"]["repeats"] == 2
        benchmark_id = started["benchmark_id"]

        # 后台线程已被闸门挡住：能稳定读到逐目标 run_id / attempt_id / running
        assert kernel.gate_reached.wait(timeout=5) is True
        live = http.get(f"/v1/benchmarks/{benchmark_id}").json()
        assert live["status"] == "running"
        assert live["mode"] == "stability"
        progress = live["progress"]
        assert progress is not None
        assert progress["total_targets"] == 2
        with_run = [entry for entry in progress["targets"] if entry["run_id"]]
        assert with_run, progress
        entry = with_run[0]
        assert entry["attempt_ids"], entry
        assert all(attempt.startswith("att_") for attempt in entry["attempt_ids"])
        assert entry["status"] == "running"
        assert any(run["status"] == "running" for run in entry["runs"])

        kernel.gate.set()
        result = _poll_benchmark(http, benchmark_id)
        assert result["status"] == "completed", result
        assert result["mode"] == "stability"
        assert result["parent_benchmark_id"] is None
        assert len(result["observations"]) == 4
        assert [obs["repeat"] for obs in result["observations"]] == [0, 1, 0, 1]
        assert [obs["agent"] for obs in result["observations"]] == [
            "codex",
            "codex",
            "claude-code",
            "claude-code",
        ]
        for observation in result["observations"]:
            assert observation["control"] is None
            assert observation["mode"] == "stability"
            assert observation["treatment"]["baseline_attempt_id"] is None

        # 只提交实验组：无任何 control RunSpec，run 数 = 目标数（repeats 在 budget 内）
        assert len(kernel.created_runs) == 2
        for run in kernel.created_runs:
            assert run["metadata"]["role"] == "treatment"
            assert run["metadata"]["mode"] == "stability"
            assert run["assets"], run
            assert run["budget"]["repeats"] == 2
        post_runs = [r for r in kernel.requests if r["method"] == "POST"]
        assert len(post_runs) == 2

        listed = http.get(
            "/v1/benchmarks",
            params={"asset_id": asset["id"], "status": "completed"},
        ).json()
        assert listed["count"] == 1
        assert listed["items"][0]["mode"] == "stability"
    finally:
        kernel.gate.set()
        client.close()


def test_stability_mode_sync_by_default_and_ab_backward_compatible(
    tmp_path: Path,
) -> None:
    plans = {
        ("codex", "gpt-5.2-codex", "control"): {"decision": "block"},
        ("codex", "gpt-5.2-codex", "treatment"): {"decision": "pass"},
    }
    kernel = MockKernel(plans)
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http)
        targets = [{"agent": "codex", "model": "gpt-5.2-codex"}]

        # 显式 stability + 默认 async_mode=False → 同步 201
        stability = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                targets,
                repeats=3,
                mode="stability",
            ),
        )
        assert stability.status_code == 201, stability.text
        stability_body = stability.json()
        assert stability_body["status"] == "completed"
        assert stability_body["mode"] == "stability"
        assert stability_body["async_mode"] is False
        assert len(stability_body["observations"]) == 3
        assert all(obs["control"] is None for obs in stability_body["observations"])
        assert sum(
            1 for run in kernel.created_runs if run["metadata"]["role"] == "control"
        ) == 0

        # 不传 mode → 保持旧 A/B 行为（control + treatment）
        ab = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"], snapshot["snapshot_hash"], targets
            ),
        )
        assert ab.status_code == 201, ab.text
        ab_body = ab.json()
        assert ab_body["mode"] == "ab"
        assert ab_body["observations"][0]["control"] is not None
        assert ab_body["observations"][0]["treatment"]["baseline_attempt_id"]
        assert sum(
            1 for run in kernel.created_runs if run["metadata"]["role"] == "control"
        ) == 1
    finally:
        client.close()


def test_async_benchmark_failure_is_persisted(tmp_path: Path) -> None:
    kernel = MockKernel()
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http)
        response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                [{"agent": "not-an-agent", "model": "no-such-model"}],
                mode="stability",
                async_mode=True,
            ),
        )
        assert response.status_code == 202, response.text
        failed = _poll_benchmark(http, response.json()["benchmark_id"])
        assert failed["status"] == "failed"
        assert failed["error"]["code"] == "invalid_run_spec"
        progress = failed["progress"]
        assert progress["failed_targets"] == 1
        assert progress["targets"][0]["status"] == "failed"
        assert progress["targets"][0]["error"]["code"] == "invalid_run_spec"
    finally:
        client.close()


# ============================================================================
# 6. 两段式复测：failed_only vs all
# ============================================================================


def test_retest_failed_only_and_all(tmp_path: Path) -> None:
    plans = {
        ("codex", "gpt-5.2-codex", "treatment"): {"decision": "pass"},
        ("dsh", "deepseek-v4.1", "treatment"): {"decision": "block"},
    }
    kernel = MockKernel(plans)
    http, db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, v1 = _register_asset(http)
        v2 = http.post(
            f"/v1/assets/{asset['id']}/snapshots",
            json={
                "content": V2_CONTENT,
                "parent_snapshot_hash": v1["snapshot_hash"],
                "note": "v2 fixes step two",
            },
        ).json()
        targets = [
            {"agent": "codex", "model": "gpt-5.2-codex"},
            {"agent": "dsh", "model": "deepseek-v4.1"},
        ]
        parent = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                v1["snapshot_hash"],
                targets,
                repeats=2,
                mode="stability",
            ),
        ).json()
        assert parent["status"] == "completed"
        assert len(parent["observations"]) == 4

        # failed_only → 只复测 dsh，并关联 parent_benchmark_id
        failed_only = http.post(
            f"/v1/benchmarks/{parent['benchmark_id']}/retest",
            json={
                "snapshot_hash": v2["snapshot_hash"],
                "scope": "failed_only",
                "repeats": 2,
                "async_mode": False,
            },
        )
        assert failed_only.status_code == 201, failed_only.text
        retest = failed_only.json()
        assert retest["status"] == "completed"
        assert retest["mode"] == "stability"
        assert retest["parent_benchmark_id"] == parent["benchmark_id"]
        assert retest["snapshot_hash"] == v2["snapshot_hash"]
        assert [target["agent"] for target in retest["targets"]] == ["dsh"]
        assert {obs["agent"] for obs in retest["observations"]} == {"dsh"}
        assert len(retest["observations"]) == 2
        assert retest["retest"]["parent_benchmark_id"] == parent["benchmark_id"]
        assert retest["retest"]["scope"] == "failed_only"
        assert retest["retest"]["fallback_used"] is False
        assert retest["retest"]["repeats"] == 2
        assert retest["retest"]["selected_targets"] == [
            {
                "agent": "dsh",
                "model": "deepseek-v4.1",
                "policy_mode": "eval_unrestricted",
            }
        ]
        assert db.get_benchmark(retest["benchmark_id"])["parent_benchmark_id"] == (
            parent["benchmark_id"]
        )
        assert db.get_benchmark(retest["benchmark_id"])["mode"] == "stability"

        children = http.get(
            "/v1/benchmarks",
            params={"parent_benchmark_id": parent["benchmark_id"]},
        ).json()
        assert children["count"] == 1
        assert children["items"][0]["benchmark_id"] == retest["benchmark_id"]

        # all → 全矩阵零回归复测（对原始父 benchmark 发起）
        all_scope = http.post(
            f"/v1/benchmarks/{parent['benchmark_id']}/retest",
            json={
                "snapshot_hash": v2["snapshot_hash"],
                "scope": "all",
                "repeats": 1,
                "async_mode": False,
            },
        )
        assert all_scope.status_code == 201, all_scope.text
        all_body = all_scope.json()
        assert all_body["parent_benchmark_id"] == parent["benchmark_id"]
        assert {target["agent"] for target in all_body["targets"]} == {"codex", "dsh"}
        assert len(all_body["observations"]) == 2
        assert all_body["retest"]["scope"] == "all"

        # 全通过 benchmark + failed_only → 回落到全矩阵
        passing_plans = {
            ("codex", "gpt-5.2-codex", "treatment"): {"decision": "pass"},
            ("dsh", "deepseek-v4.1", "treatment"): {"decision": "pass"},
        }
        passing_kernel = MockKernel(passing_plans)
        http2, _db2, client2, _settings2 = _make_app(
            tmp_path / "passing", passing_kernel
        )
        try:
            asset2, snapshot2 = _register_asset(http2)
            parent2 = http2.post(
                "/v1/benchmarks",
                json=_benchmark_payload(
                    asset2["id"],
                    snapshot2["snapshot_hash"],
                    targets,
                    mode="stability",
                ),
            ).json()
            fallback = http2.post(
                f"/v1/benchmarks/{parent2['benchmark_id']}/retest",
                json={
                    "snapshot_hash": snapshot2["snapshot_hash"],
                    "scope": "failed_only",
                    "async_mode": False,
                },
            ).json()
            assert fallback["retest"]["fallback_used"] is True
            assert len(fallback["targets"]) == 2

            # 未知 benchmark / 非法 scope
            missing = http2.post(
                "/v1/benchmarks/bch_missing/retest",
                json={"snapshot_hash": snapshot2["snapshot_hash"]},
            )
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "benchmark_not_found"

            bad_scope = http2.post(
                f"/v1/benchmarks/{parent2['benchmark_id']}/retest",
                json={
                    "snapshot_hash": snapshot2["snapshot_hash"],
                    "scope": "only_failures",
                },
            )
            assert bad_scope.status_code == 422
            assert bad_scope.json()["error"]["code"] == "validation_error"

            # 未完成 benchmark 拒绝复测
            passing_kernel.gate = threading.Event()
            running = http2.post(
                "/v1/benchmarks",
                json=_benchmark_payload(
                    asset2["id"],
                    snapshot2["snapshot_hash"],
                    [{"agent": "codex", "model": "gpt-5.2-codex"}],
                    mode="stability",
                    async_mode=True,
                ),
            ).json()
            assert passing_kernel.gate_reached.wait(timeout=5)
            not_ready = http2.post(
                f"/v1/benchmarks/{running['benchmark_id']}/retest",
                json={"snapshot_hash": snapshot2["snapshot_hash"]},
            )
            assert not_ready.status_code == 409
            assert not_ready.json()["error"]["code"] == "benchmark_not_completed"
            passing_kernel.gate.set()
            _poll_benchmark(http2, running["benchmark_id"])
        finally:
            passing_kernel.gate.set()
            client2.close()

        # 父 benchmark 为 ab 模式时，复测沿用 ab（保留对照组语义）
        ab_parent = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"], v1["snapshot_hash"], targets, mode="ab"
            ),
        ).json()
        ab_retest = http.post(
            f"/v1/benchmarks/{ab_parent['benchmark_id']}/retest",
            json={
                "snapshot_hash": v2["snapshot_hash"],
                "scope": "all",
                "async_mode": False,
            },
        ).json()
        assert ab_retest["mode"] == "ab"
        assert ab_retest["observations"][0]["control"] is not None

        # 默认 async_mode=True 的复测：202 + 后台执行 + 轮询完成
        async_retest = http.post(
            f"/v1/benchmarks/{parent['benchmark_id']}/retest",
            json={"snapshot_hash": v2["snapshot_hash"], "scope": "all"},
        )
        assert async_retest.status_code == 202, async_retest.text
        async_body = async_retest.json()
        assert async_body["status"] == "running"
        assert async_body["mode"] == "stability"
        assert async_body["parent_benchmark_id"] == parent["benchmark_id"]
        assert async_body["retest"]["scope"] == "all"
        assert async_body["progress"]["total_targets"] == 2
        async_done = _poll_benchmark(http, async_body["benchmark_id"])
        assert async_done["status"] == "completed"
        assert async_done["parent_benchmark_id"] == parent["benchmark_id"]
        assert len(async_done["observations"]) == 4
    finally:
        client.close()


# ============================================================================
# 7. Kernel 目录代理
# ============================================================================


def test_kernel_envs_and_models_proxy(tmp_path: Path) -> None:
    kernel = MockKernel(models_shape="models")
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        envs = http.get("/v1/kernel/envs")
        assert envs.status_code == 200, envs.text
        envs_body = envs.json()
        assert envs_body["items"] == kernel.envs
        assert envs_body["count"] == 1
        assert envs_body["kernel_web_base_url"] == "http://127.0.0.1:8100"

        models = http.get("/v1/kernel/models")
        assert models.status_code == 200, models.text
        models_body = models.json()
        assert models_body["items"] == kernel.models
        assert models_body["count"] == 2
        assert models_body["kernel_web_base_url"] == "http://127.0.0.1:8100"

        capabilities = http.get("/v1/capabilities").json()
        assert capabilities["benchmark_modes"] == ["stability", "ab"]

        # 自定义 kernel_web_base_url
        custom_kernel = MockKernel()
        http2, _db2, client2, settings2 = _make_app(
            tmp_path / "custom",
            custom_kernel,
            kernel_web_base_url="http://kernel.test:9999",
        )
        try:
            assert settings2.kernel_web_base_url == "http://kernel.test:9999"
            custom = http2.get("/v1/kernel/models").json()
            assert custom["kernel_web_base_url"] == "http://kernel.test:9999"
        finally:
            client2.close()

        # 内核故障 → 502 octagon_error
        broken_kernel = MockKernel(fail_envs=True)
        http3, _db3, client3, _settings3 = _make_app(
            tmp_path / "broken", broken_kernel
        )
        try:
            broken = http3.get("/v1/kernel/envs")
            assert broken.status_code == 502
            assert broken.json()["error"]["code"] == "octagon_error"
        finally:
            client3.close()
    finally:
        client.close()


def test_kernel_web_base_url_defaults_to_octagon_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OCTAGON_BASE_URL", "http://kernel.local:8101")
    monkeypatch.delenv("KERNEL_WEB_BASE_URL", raising=False)
    settings = StudioSettings.from_env()
    assert settings.octagon_base_url == "http://kernel.local:8101"
    assert settings.kernel_web_base_url == "http://kernel.local:8101"

    monkeypatch.setenv("KERNEL_WEB_BASE_URL", "http://web.local:8102")
    settings = StudioSettings.from_env()
    assert settings.kernel_web_base_url == "http://web.local:8102"


# ============================================================================
# 8. stability 模式 Passport：minimum_stable_model + infra_error 剔除
# ============================================================================


def test_passport_stability_mode_minimum_model_and_infra_exclusion(
    tmp_path: Path,
) -> None:
    plans: dict[tuple[str, str, str], dict[str, Any]] = {
        ("claude-code", "claude-opus-4.6", "treatment"): {
            "decision": "pass",
            "cost_usd": 0.30,
            "duration_seconds": 20.0,
        },
        ("blade-agent", "qwen3.8-max", "treatment"): {
            "decision": "pass",
            "cost_usd": 0.12,
            "duration_seconds": 12.0,
        },
        ("dsh", "deepseek-v4.1-flash", "treatment"): {
            "decisions": ["pass", "pass", "block"],
            "cost_usd": 0.05,
            "duration_seconds": 6.0,
        },
        ("opencode", "gemini-3.1-pro", "treatment"): {"decision": "infra_error"},
    }
    kernel = MockKernel(plans)
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http, asset_id="stability-skill")
        targets = [
            {"agent": "claude-code", "model": "claude-opus-4.6"},
            {"agent": "blade-agent", "model": "qwen3.8-max"},
            {"agent": "dsh", "model": "deepseek-v4.1-flash"},
            {"agent": "opencode", "model": "gemini-3.1-pro"},
        ]
        benchmark = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                targets,
                repeats=3,
                mode="stability",
            ),
        ).json()
        assert benchmark["status"] == "completed"
        assert len(benchmark["observations"]) == 12
        assert all(obs["control"] is None for obs in benchmark["observations"])

        passport_response = http.post(
            "/v1/passports", json={"benchmark_id": benchmark["benchmark_id"]}
        )
        assert passport_response.status_code == 201, passport_response.text
        passport = passport_response.json()

        summary = passport["summary"]
        assert summary["mode"] == "stability"
        assert passport["evaluation"]["mode"] == "stability"
        assert summary["observations"] == 12
        assert summary["capability_observations"] == 9  # infra_error 不计入
        assert summary["infra_observations"] == 3
        assert summary["coverage_complete"] is False
        # 最低成本且 full 兼容 → qwen3.8-max（0.12 < 0.30）
        assert summary["minimum_stable_model"] == "qwen3.8-max"

        assert summary["verdict_states"]["control"] == {
            "pass": 0,
            "warn": 0,
            "block": 0,
            "infra_error": 0,
        }
        assert summary["verdict_states"]["treatment"] == {
            "pass": 8,
            "warn": 0,
            "block": 1,
            "infra_error": 3,
        }
        assert summary["compatibility"] == {
            "full": 2,
            "partial": 1,
            "none": 0,
            "unknown": 1,
        }
        # 1 次 block → 整体 block
        assert summary["overall_decision"] == "block"
        assert summary["certified"] is False
        assert summary["probe_certified"] is True

        matrix = {entry["agent"]: entry for entry in passport["compatibility_matrix"]}
        assert matrix["claude-code"]["compatibility"] == "full"
        assert matrix["blade-agent"]["compatibility"] == "full"
        assert matrix["dsh"]["compatibility"] == "partial"
        assert matrix["opencode"]["compatibility"] == "unknown"
        assert matrix["opencode"]["infra_observations"] == 3
        for entry in matrix.values():
            assert entry["control"]["observations"] == 0
            assert entry["control"]["pass_rate"] is None
            assert entry["treatment"]["observations"] >= 0
        assert matrix["dsh"]["treatment"]["pass_rate"] == pytest.approx(2 / 3)
        assert matrix["dsh"]["attempts"][0]["control_attempt_id"] is None
        assert matrix["dsh"]["attempts"][0]["control_decision"] is None

        net = passport["net_gain"]
        assert net["has_control"] is False
        assert net["control"]["pass_rate"] is None
        assert net["treatment"]["pass_rate"] == pytest.approx(8 / 9)
        assert net["pass_rate_delta"] is None
        assert net["decision_score_delta"] is None
        assert net["hard_gate_pass_rate_delta"] is None
        assert net["improved_observations"] == 0
        assert net["regressed_observations"] == 0
        assert net["recovered_gate_ids"] == []
        assert net["regressed_gate_ids"] == []

        cost = net["cost"]
        assert cost["control_total_usd"] is None
        assert cost["treatment_total_usd"] == pytest.approx(1.41)
        assert cost["delta_usd"] is None
        assert cost["comparability"] == "none"
        assert cost["comparable_observations"] == 0
        assert cost["control_known_observations"] == 0
        assert cost["treatment_known_observations"] == 9
        assert cost["control_settling_observations"] == 0
        # 3 次 infra 未结算成本绝不估算
        assert cost["treatment_settling_observations"] == 3
        assert net["duration"]["delta_seconds"] is None
        assert net["duration"]["control_total_seconds"] is None

        gates = {
            gate["id"]: gate
            for gate in passport["capabilities_and_gates"]["hard_gates"]
        }
        assert gates["excel_reconciliation_balance"]["treatment_passed"] == 8
        assert gates["excel_reconciliation_balance"]["treatment_total"] == 9
        assert gates["excel_reconciliation_balance"]["control_total"] == 0
        assert gates["excel_reconciliation_balance"]["control_pass_rate"] is None
        assert gates["excel_reconciliation_balance"]["regression"] is False
        assert passport["capabilities_and_gates"]["probe_certified"] is True

        boundaries = passport["known_failure_boundaries"]
        kinds = [entry["kind"] for entry in boundaries]
        assert kinds.count("infra_error") == 3
        assert kinds.count("hard_gate_failure") == 1
        assert all(
            entry["agent"] == "opencode" and entry["role"] == "treatment"
            for entry in boundaries
            if entry["kind"] == "infra_error"
        )
        assert all(
            entry["excluded_from_capability_stats"] is True
            for entry in boundaries
            if entry["kind"] == "infra_error"
        )
        hard_failure = next(
            entry for entry in boundaries if entry["kind"] == "hard_gate_failure"
        )
        assert hard_failure["agent"] == "dsh"
        assert hard_failure["gate_ids"] == ["excel_reconciliation_balance"]
        assert hard_failure["excluded_from_capability_stats"] is False

        # 只有 treatment 证据引用（12 条），无 control
        assert len(passport["evidence"]) == 12
        assert {ref["role"] for ref in passport["evidence"]} == {"treatment"}
        infra_ref = next(
            ref
            for ref in passport["evidence"]
            if ref["agent"] == "opencode" and ref["role"] == "treatment"
        )
        assert infra_ref["decision"] == "infra_error"
        assert infra_ref["evidence_bundle"]["cost"]["status"] == "settling"
        assert infra_ref["evidence_bundle"]["cost"]["total_usd"] is None

        assert passport["behavior_diff"]["gate_regressions"] == []
        assert verify_passport_hash(passport) is True
        assert verify_passport_signature(passport, "unit-test-secret") is True
    finally:
        client.close()


def _unit_side(
    attempt_id: str,
    *,
    decision: str,
    gates: list[dict[str, Any]],
    cost_usd: float | None,
    failure_kind: str | None = None,
    diff_vs_baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    is_infra = decision == "infra_error" or failure_kind == "infra"
    return {
        "attempt_id": attempt_id,
        "run_id": f"run_{attempt_id}",
        "evidence": {
            "schema_version": "octagon-evidence-bundle-v1",
            "attempt_id": attempt_id,
            "run_id": f"run_{attempt_id}",
            "execution_status": "failed" if is_infra else "completed",
            "failure_kind": failure_kind,
            "provenance": {
                "schema_version": "octagon-attempt-provenance-v1",
                "agent": "codex",
                "model_declared": "gpt-5.2-codex",
                "model_integrity": "not_observed" if is_infra else "verified",
                "provenance_complete": not is_infra,
            },
            "evidence": {
                "atif_uri": f"file:///tmp/{attempt_id}/trajectory.atif.json",
                "wire_summary": {
                    "coverage": "full",
                    "claims_checked": 1,
                    "unverified_claims": 0,
                    "security_events": [],
                },
            },
            "cost": {
                "source": "unknown" if cost_usd is None else "upstream_usage",
                "status": "settling" if cost_usd is None else "settled",
                "total_usd": cost_usd,
                "prompt_tokens": None if cost_usd is None else 100,
                "completion_tokens": None if cost_usd is None else 20,
                "duration_seconds": None if cost_usd is None else 8.0,
            },
        },
        "verdict": {
            "schema_version": "octagon-verdict-v1",
            "verdict_id": f"vrd_{attempt_id}",
            "attempt_id": attempt_id,
            "decision": decision,
            "decision_reason": f"decision={decision}",
            "provenance": {"schema_version": "octagon-attempt-provenance-v1"},
            "hard_gates": gates,
            "soft_findings": [],
            "requested_changes": [],
            "diff_vs_baseline": diff_vs_baseline,
            "replay_cmd": f"octagon replay --verdict vrd_{attempt_id}",
        },
    }


def test_passport_stability_unit_no_full_model_returns_none() -> None:
    gates = [
        {
            "id": "runtime_artifact_readable",
            "layer": "L1",
            "status": "passed",
            "probe_certified": True,
        }
    ]
    observations = [
        {
            "index": 0,
            "repeat": 0,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_w0",
                decision="warn",
                gates=gates,
                cost_usd=0.10,
                diff_vs_baseline={
                    "baseline_verdict_id": None,
                    "gate_regressions": [],
                    "first_divergence_step": None,
                    "cost_delta_usd": None,
                    "duration_delta_seconds": None,
                },
            ),
        },
        {
            "index": 1,
            "repeat": 1,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_w1", decision="pass", gates=gates, cost_usd=0.10
            ),
        },
        {
            "index": 2,
            "repeat": 0,
            "agent": "dsh",
            "model": "deepseek-v4.1-flash",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_i0", decision="infra_error", gates=[], cost_usd=None
            ),
        },
    ]
    benchmark = {
        "benchmark_id": "bch_unit_stability",
        "snapshot_hash": "sha256:" + "c" * 64,
        "mode": "stability",
        "observations": observations,
        "created_at": "2026-12-21T00:00:00.000Z",
        "completed_at": "2026-12-21T00:01:00.000Z",
    }
    passport = build_passport(
        benchmark=benchmark,
        asset={
            "id": "ast_unit",
            "kind": "skill",
            "asset_id": "unit-skill",
            "name": "Unit Skill",
            "source": "blade-hub",
        },
    )
    # warn + pass(partial) → 没有 full 兼容目标
    assert passport["summary"]["mode"] == "stability"
    assert passport["summary"]["minimum_stable_model"] is None
    assert passport["summary"]["overall_decision"] == "warn"
    assert passport["summary"]["compatibility"] == {
        "full": 0,
        "partial": 1,
        "none": 0,
        "unknown": 1,
    }
    assert passport["net_gain"]["capability_observations"] == 2
    assert passport["net_gain"]["cost"]["treatment_settling_observations"] == 1
    # control 缺失的稳定性观测不会被误判为回归
    assert passport["net_gain"]["regressed_observations"] == 0
    assert passport["net_gain"]["control"]["observations"] == 0
    assert all(
        entry["kind"] != "regression"
        for entry in passport["known_failure_boundaries"]
    )
    # 无对照组时即使内核自带 diff_vs_baseline，也不应引用不存在的 control 判决
    assert passport["behavior_diff"]["baseline_diffs"][0]["control_verdict_id"] is None
    assert passport["behavior_diff"]["baseline_diffs"][0]["treatment_verdict_id"] == "vrd_att_w0"
    assert verify_passport_hash(passport) is True

def test_summarize_benchmark_result_excludes_infra_from_capability_stats(
    tmp_path: Path,
) -> None:
    db = StudioDB(tmp_path / "summary.db")
    asset = db.register_asset(kind="skill", asset_id="summary-skill")
    snapshot = db.create_snapshot(
        asset["id"], content={"files": [{"path": "SKILL.md", "content": "#"}]}
    )
    record = db.create_benchmark(
        asset_pk=asset["id"],
        snapshot_hash=snapshot["snapshot_hash"],
        request={"targets": []},
        mode="stability",
    )
    gates = [
        {
            "id": "runtime_artifact_readable",
            "layer": "L1",
            "status": "passed",
            "probe_certified": True,
        }
    ]
    observations = [
        {
            "index": 0,
            "repeat": 0,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_s0", decision="pass", gates=gates, cost_usd=0.10
            ),
        },
        {
            "index": 1,
            "repeat": 1,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_s1", decision="warn", gates=gates, cost_usd=0.10
            ),
        },
        {
            "index": 2,
            "repeat": 0,
            "agent": "dsh",
            "model": "deepseek-v4.1-flash",
            "policy_mode": "eval_unrestricted",
            "control": None,
            "treatment": _unit_side(
                "att_s2",
                decision="infra_error",
                gates=[],
                cost_usd=None,
                failure_kind="infra",
            ),
        },
    ]
    db.complete_benchmark(
        record["benchmark_id"],
        {"mode": "stability", "observations": observations},
    )
    summary = db.list_asset_version_summaries(asset["id"])[0]["latest_benchmark"]
    assert summary["total_runs"] == 3
    assert summary["capability_runs"] == 2
    assert summary["infra_runs"] == 1
    # infra 不计入分母：1/2 而非 1/3
    assert summary["passed_runs"] == 1
    assert summary["pass_rate"] == pytest.approx(0.5)
    assert summary["avg_decision_score"] == pytest.approx(0.75)
    per_model = {entry["agent"]: entry for entry in summary["per_model"]}
    assert per_model["codex"]["capability_runs"] == 2
    assert per_model["codex"]["pass_rate"] == pytest.approx(0.5)
    assert per_model["codex"]["avg_decision_score"] == pytest.approx(0.75)
    assert per_model["dsh"]["capability_runs"] == 0
    assert per_model["dsh"]["pass_rate"] is None
    assert per_model["dsh"]["avg_decision_score"] is None


# ============================================================================
# 8. Prompt-First：测试用例 CRUD + 无 Kernel env 的稳定性评测 / 复测
# ============================================================================


PROMPT_FIRST_TEXT = "帮我根据 Q3 销售数据生成 10 页商业汇报 PPT"
PROMPT_FIRST_CHECKS = ["输出 10 页 slide", "包含至少 2 张图表"]


def test_test_case_crud_and_prompt_first_benchmark(tmp_path: Path) -> None:
    kernel = MockKernel()
    http, db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http)

        # 初始空列表
        empty = http.get(f"/v1/assets/{asset['id']}/test-cases")
        assert empty.status_code == 200, empty.text
        assert empty.json() == {"items": [], "count": 0}

        # 显式命名创建
        created = http.post(
            f"/v1/assets/{asset['id']}/test-cases",
            json={
                "name": "Q3 销售汇报",
                "prompt": PROMPT_FIRST_TEXT,
                "expected_checks": PROMPT_FIRST_CHECKS,
            },
        )
        assert created.status_code == 201, created.text
        case = created.json()
        assert case["id"].startswith("tcs_")
        assert case["asset_pk"] == asset["id"]
        assert case["name"] == "Q3 销售汇报"
        assert case["prompt"] == PROMPT_FIRST_TEXT
        assert case["expected_checks"] == PROMPT_FIRST_CHECKS
        assert case["created_at"] == case["updated_at"]
        assert db.get_test_case(case["id"])["prompt"] == PROMPT_FIRST_TEXT

        # 未命名 → 用 Prompt 首行自动生成可读名称
        auto = http.post(
            f"/v1/assets/{asset['id']}/test-cases",
            json={"prompt": "自动命名用例\n第二行不应进入名称"},
        )
        assert auto.status_code == 201, auto.text
        assert auto.json()["name"] == "自动命名用例"
        assert auto.json()["expected_checks"] == []

        listed = http.get(f"/v1/assets/{asset['id']}/test-cases").json()
        assert listed["count"] == 2
        assert {item["id"] for item in listed["items"]} == {
            case["id"],
            auto.json()["id"],
        }

        targets = [{"agent": "codex", "model": "gpt-5.2-codex"}]

        # Prompt-First 稳定性评测：完全不给 env_ref！
        response = http.post(
            "/v1/benchmarks",
            json={
                "asset_id": asset["id"],
                "snapshot_hash": snapshot["snapshot_hash"],
                "targets": targets,
                "prompt": PROMPT_FIRST_TEXT,
                "expected_checks": PROMPT_FIRST_CHECKS,
                "budget": {**BUDGET, "repeats": 2},
                "mode": "stability",
                "async_mode": True,
                "metadata": {"trigger": "prompt-first"},
            },
        )
        assert response.status_code == 202, response.text
        started = response.json()
        assert started["status"] == "running"
        assert started["env_ref"] == {
            "name": "__adhoc__",
            "version": "v1",
            "task_ids": [],
        }
        assert started["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert started["metadata"]["expected_checks"] == PROMPT_FIRST_CHECKS
        assert started["metadata"]["trigger"] == "prompt-first"

        done = _poll_benchmark(http, started["benchmark_id"])
        assert done["status"] == "completed", done
        assert done["mode"] == "stability"
        assert done["env_ref"]["name"] == "__adhoc__"
        assert done["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert len(done["observations"]) == 2
        assert all(obs["control"] is None for obs in done["observations"])

        # 持久化的 request 保留 prompt 语义，供复测与前端版本表复用
        record = db.get_benchmark(done["benchmark_id"])
        assert record["request"]["env_ref"]["name"] == "__adhoc__"
        assert record["request"]["prompt"] == PROMPT_FIRST_TEXT
        assert record["request"]["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT

        # 发往 Octagon Kernel 的 RunSpec：虚拟场景 + prompt metadata
        assert len(kernel.created_runs) == 1
        run_spec = kernel.created_runs[0]
        assert run_spec["env_ref"] == {
            "name": "__adhoc__",
            "version": "v1",
            "task_ids": [],
        }
        assert run_spec["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert run_spec["metadata"]["expected_checks"] == PROMPT_FIRST_CHECKS
        assert run_spec["metadata"]["role"] == "treatment"
        assert run_spec["assets"][0]["snapshot_hash"] == snapshot["snapshot_hash"]
        assert run_spec["budget"]["repeats"] == 2

        # 版本演进摘要带出 env_ref / metadata（前端据此展示 Prompt 摘要）
        versions = http.get(f"/v1/assets/{asset['id']}/versions").json()
        summary = versions["items"][0]["latest_benchmark"]
        assert summary["env_ref"]["name"] == "__adhoc__"
        assert summary["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT

        # 用已保存用例启动（不传 prompt / env_ref）：从 DB 读取 prompt 与检查点
        by_case = http.post(
            "/v1/benchmarks",
            json={
                "asset_id": asset["id"],
                "snapshot_hash": snapshot["snapshot_hash"],
                "targets": targets,
                "test_case_id": case["id"],
                "mode": "stability",
                "async_mode": False,
            },
        )
        assert by_case.status_code == 201, by_case.text
        by_case_body = by_case.json()
        assert by_case_body["env_ref"]["name"] == "__adhoc__"
        assert by_case_body["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert by_case_body["metadata"]["expected_checks"] == PROMPT_FIRST_CHECKS
        assert by_case_body["metadata"]["test_case_name"] == "Q3 销售汇报"
        assert len(by_case_body["observations"]) == 1

        # 复测无缝保留 Prompt-First 语义（env_ref=__adhoc__ + adhoc_prompt）
        retest = http.post(
            f"/v1/benchmarks/{done['benchmark_id']}/retest",
            json={
                "snapshot_hash": snapshot["snapshot_hash"],
                "scope": "all",
                "async_mode": False,
            },
        )
        assert retest.status_code == 201, retest.text
        retested = retest.json()
        assert retested["status"] == "completed"
        assert retested["parent_benchmark_id"] == done["benchmark_id"]
        assert retested["env_ref"]["name"] == "__adhoc__"
        assert retested["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert retested["metadata"]["retest_of"] == done["benchmark_id"]
        assert len(retested["observations"]) == 2
        retest_spec = kernel.created_runs[-1]
        assert retest_spec["env_ref"]["name"] == "__adhoc__"
        assert retest_spec["metadata"]["adhoc_prompt"] == PROMPT_FIRST_TEXT
        assert retest_spec["metadata"]["expected_checks"] == PROMPT_FIRST_CHECKS
        assert retest_spec["metadata"]["retest_of"] == done["benchmark_id"]

        # 删除用例：返回 {deleted: true}，重复删除 / 未知资产 404
        deleted = http.delete(
            f"/v1/assets/{asset['id']}/test-cases/{case['id']}"
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True}
        assert (
            http.get(f"/v1/assets/{asset['id']}/test-cases").json()["count"] == 1
        )
        missing_case = http.delete(
            f"/v1/assets/{asset['id']}/test-cases/{case['id']}"
        )
        assert missing_case.status_code == 404
        assert missing_case.json()["error"]["code"] == "test_case_not_found"
        missing_asset = http.get("/v1/assets/ast_missing/test-cases")
        assert missing_asset.status_code == 404
        assert missing_asset.json()["error"]["code"] == "asset_not_found"

        # 空 prompt → 422 统一校验错误
        bad_case = http.post(
            f"/v1/assets/{asset['id']}/test-cases", json={"prompt": "   "}
        )
        assert bad_case.status_code == 422
        assert bad_case.json()["error"]["code"] == "invalid_prompt"
    finally:
        client.close()


def test_prompt_first_validation_requires_env_or_prompt(tmp_path: Path) -> None:
    kernel = MockKernel()
    http, _db, client, _settings = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http)
        other_asset, _other_snapshot = _register_asset(
            http, asset_id="other-skill"
        )
        targets = [{"agent": "codex", "model": "gpt-5.2-codex"}]

        # 既没有 env_ref 也没有 prompt / test_case_id → 422 StudioError
        missing = http.post(
            "/v1/benchmarks",
            json={
                "asset_id": asset["id"],
                "snapshot_hash": snapshot["snapshot_hash"],
                "targets": targets,
                "mode": "stability",
            },
        )
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "missing_env_or_prompt"

        # 用例必须属于当前资产，防止跨 Skill 误用 prompt
        foreign_case = http.post(
            f"/v1/assets/{other_asset['id']}/test-cases",
            json={"prompt": "另一个 Skill 的任务"},
        ).json()
        mismatch = http.post(
            "/v1/benchmarks",
            json={
                "asset_id": asset["id"],
                "snapshot_hash": snapshot["snapshot_hash"],
                "targets": targets,
                "test_case_id": foreign_case["id"],
                "mode": "stability",
            },
        )
        assert mismatch.status_code == 422
        assert mismatch.json()["error"]["code"] == "test_case_asset_mismatch"

        # 未知用例 → 404
        unknown_case = http.post(
            "/v1/benchmarks",
            json={
                "asset_id": asset["id"],
                "snapshot_hash": snapshot["snapshot_hash"],
                "targets": targets,
                "test_case_id": "tcs_missing",
                "mode": "stability",
            },
        )
        assert unknown_case.status_code == 404
        assert unknown_case.json()["error"]["code"] == "test_case_not_found"

        # 仍然支持 Kernel 基准场景（高级模式零回归）
        legacy = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"], snapshot["snapshot_hash"], targets, mode="stability"
            ),
        )
        assert legacy.status_code == 201, legacy.text
        assert legacy.json()["env_ref"]["name"] == "example-coding"
        assert kernel.created_runs[-1]["env_ref"]["name"] == "example-coding"
        assert kernel.created_runs[-1]["metadata"]["role"] == "treatment"
    finally:
        client.close()
