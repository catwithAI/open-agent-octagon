"""Skill Studio T3.3 测试：独立 SQLite、Octagon 三契约 HTTP 客户端、Passport 生成与 FastAPI 端到端。"""

from __future__ import annotations

import ast
import copy
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from skill_studio.app import StudioSettings, create_app
from skill_studio.db import StudioDB, StudioError
from skill_studio.octagon_client import (
    SUPPORTED_AGENTS,
    AssetRef,
    BudgetSpec,
    EnvRef,
    EvidenceBundle,
    OctagonClient,
    OctagonError,
    RunSpec,
    TargetSpec,
    Verdict,
)
from skill_studio.passport import (
    PASSPORT_SCHEMA_VERSION,
    build_passport,
    verify_passport_hash,
    verify_passport_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_HASH_A = "sha256:" + "a" * 64


# ============================================================================
# Mock Octagon HTTP 内核（按三契约 v1 校验请求并返回 EvidenceBundle / Verdict）
# ============================================================================


class MockOctagonKernel:
    """内存态 Octagon 兼容内核，模拟 POST /api/v1/runs + GET evidence/verdict。"""

    def __init__(self, plans: dict[tuple[str, str, str], dict[str, Any]] | None = None) -> None:
        self.plans = plans or {}
        self.attempts: dict[str, dict[str, Any]] = {}
        self.created_runs: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.verdict_requests: list[dict[str, Any]] = []
        self.fail_next_gets = 0
        self.not_found_served = 0

    # ---------- behaviors ----------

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
                {
                    "id": "task_completion",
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
                    "detail": "Sheet 'Summary' row 14 diff = +128.50 (expected 0.00)",
                },
                {
                    "id": "task_completion",
                    "layer": "L2",
                    "status": "passed",
                    "probe_certified": True,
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

    @staticmethod
    def _soft_findings_for(decision: str) -> list[dict[str, Any]]:
        if decision != "warn":
            return []
        return [
            {
                "id": "report_clarity",
                "layer": "L3",
                "severity": "warn",
                "detail": "第 3 节缺少异常科目说明（证据：output.docx §3）",
                "score_hint": 78,
            }
        ]

    @staticmethod
    def _requested_changes_for(decision: str) -> list[dict[str, Any]]:
        if decision == "pass":
            return []
        if decision == "warn":
            return [
                {
                    "priority": "medium",
                    "area": "Summary Sheet 说明",
                    "problem": "异常科目说明缺失",
                    "request": "补充异常科目说明",
                    "acceptance_signal": "报告包含异常科目章节",
                }
            ]
        if decision == "block":
            return [
                {
                    "priority": "high",
                    "area": "Summary Sheet 摊销汇总",
                    "problem": "未剔除状态为 Cancelled 的合同导致总额多计 128.50",
                    "request": "汇总前按 status != 'Cancelled' 过滤明细行",
                    "acceptance_signal": "Summary 与 Detail 差额归零且无公式报错",
                }
            ]
        return []

    def _build_attempt(
        self, spec: RunSpec, *, attempt_id: str, task_id: str, role: str
    ) -> dict[str, Any]:
        plan = self._plan(spec.target.agent, spec.target.model, role)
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
                "total_usd": float(plan.get("cost_usd", 0.10 if role == "control" else 0.12)),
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
        verdict_provenance = {
            **provenance,
            "eval_plan_hash": f"sha256:plan-{spec.env_ref.name}",
            "scorer_version": "evals-v2.1",
        }
        if decision == "warn":
            reason = "L3 soft finding warning: report_clarity"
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
            "provenance": verdict_provenance,
            "hard_gates": self._gates_for(decision),
            "soft_findings": self._soft_findings_for(decision),
            "requested_changes": self._requested_changes_for(decision),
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
        self.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": body,
                "params": dict(request.url.params),
            }
        )
        path = request.url.path

        if request.method == "POST" and path == "/api/v1/runs":
            return self._create_run(request, body)

        evidence_match = re.fullmatch(r"/api/v1/attempts/([^/]+)/evidence", path)
        if request.method == "GET" and evidence_match:
            return self._get_evidence(unquote(evidence_match.group(1)))

        verdict_match = re.fullmatch(r"/api/v1/attempts/([^/]+)/verdict", path)
        if request.method == "GET" and verdict_match:
            return self._get_verdict(
                unquote(verdict_match.group(1)), request.url.params
            )

        return httpx.Response(
            404, json={"error_code": "not_found", "message": f"no route {path}"}
        )

    def _create_run(self, request: httpx.Request, body: Any) -> httpx.Response:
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
        if any(attempt["spec"].run_id == spec.run_id for attempt in self.attempts.values()):
            return httpx.Response(
                409,
                json={
                    "error_code": "run_already_exists",
                    "message": "run_id already exists",
                },
            )
        self.created_runs.append(spec.model_dump(mode="json"))

        task_ids = list(spec.env_ref.task_ids) or [f"{spec.run_id}_task"]
        safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", spec.run_id)
        attempt_ids: list[str] = []
        counter = 0
        for task_id in task_ids:
            for _repeat in range(max(1, spec.budget.repeats)):
                counter += 1
                attempt_id = f"att_{safe_run_id}_{counter:02d}"
                self.attempts[attempt_id] = self._build_attempt(
                    spec, attempt_id=attempt_id, task_id=task_id, role=role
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
        if self.fail_next_gets > 0:
            self.fail_next_gets -= 1
            self.not_found_served += 1
            return httpx.Response(
                404, json={"error_code": "attempt_not_found", "message": "not ready"}
            )
        record = self.attempts.get(attempt_id)
        if record is None:
            return httpx.Response(
                404,
                json={
                    "error_code": "attempt_not_found",
                    "message": "attempt not found",
                },
            )
        return httpx.Response(200, json=record["evidence"])

    def _get_verdict(
        self, attempt_id: str, params: httpx.QueryParams
    ) -> httpx.Response:
        baseline_id = params.get("baseline_attempt_id")
        self.verdict_requests.append(
            {"attempt_id": attempt_id, "baseline_attempt_id": baseline_id}
        )
        if self.fail_next_gets > 0:
            self.fail_next_gets -= 1
            self.not_found_served += 1
            return httpx.Response(
                404, json={"error_code": "attempt_not_found", "message": "not ready"}
            )
        record = self.attempts.get(attempt_id)
        if record is None:
            return httpx.Response(
                404,
                json={
                    "error_code": "attempt_not_found",
                    "message": "attempt not found",
                },
            )
        verdict = copy.deepcopy(record["verdict"])
        if baseline_id:
            baseline = self.attempts.get(baseline_id)
            if baseline is not None:
                baseline_verdict = baseline["verdict"]
                current_failed = {
                    gate["id"]
                    for gate in verdict["hard_gates"]
                    if gate["status"] != "passed"
                }
                baseline_passed = {
                    gate["id"]
                    for gate in baseline_verdict["hard_gates"]
                    if gate["status"] == "passed"
                }
                regressions = sorted(current_failed & baseline_passed)
                current_cost = record["evidence"]["cost"]["total_usd"]
                base_cost = baseline["evidence"]["cost"]["total_usd"]
                cost_delta = (
                    round(float(current_cost) - float(base_cost), 6)
                    if current_cost is not None and base_cost is not None
                    else None
                )
                current_dur = record["evidence"]["cost"]["duration_seconds"]
                base_dur = baseline["evidence"]["cost"]["duration_seconds"]
                dur_delta = (
                    round(float(current_dur) - float(base_dur), 3)
                    if current_dur is not None and base_dur is not None
                    else None
                )
                verdict["diff_vs_baseline"] = {
                    "baseline_verdict_id": baseline_verdict["verdict_id"],
                    "gate_regressions": regressions,
                    "first_divergence_step": 3 if regressions else None,
                    "cost_delta_usd": cost_delta,
                    "duration_delta_seconds": dur_delta,
                }
        return httpx.Response(200, json=verdict)


# ============================================================================
# helpers / fixtures
# ============================================================================


ENV_REF = {"name": "example-coding", "version": "v1", "task_ids": ["sum_of_squares"]}
BUDGET = {"timeout_seconds": 300, "max_cost_usd": 1.5, "repeats": 1}
SNAPSHOT_CONTENT = {
    "files": [
        {"path": "SKILL.md", "content": "# Finance Amortization Skill"},
        {"path": "scripts/run.py", "content": "print('ok')\n"},
    ],
    "entrypoint": "scripts/run.py",
}


def _make_app(
    tmp_path: Path,
    kernel: MockOctagonKernel,
    *,
    secret: str | None = "unit-test-secret",
    wait_timeout: float = 1.0,
    poll_interval: float = 0.01,
):
    db_path = tmp_path / "skill_studio.db"
    db = StudioDB(db_path)
    client = OctagonClient(
        "http://octagon.test",
        token="test-token",
        wait_timeout=wait_timeout,
        poll_interval=poll_interval,
        transport=httpx.MockTransport(kernel.handle),
    )
    settings = StudioSettings(
        db_path=str(db_path),
        passport_secret=secret,
        passport_ttl_days=30,
        octagon_wait_timeout_seconds=wait_timeout,
        octagon_poll_interval_seconds=poll_interval,
    )
    app = create_app(db=db, octagon_client=client, settings=settings)
    return TestClient(app), db, client


def _register_asset(
    http: TestClient,
    *,
    kind: str = "skill",
    asset_id: str = "finance-amortization",
    name: str | None = None,
    source_revision: str | None = "rev-1",
    content: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    response = http.post(
        "/v1/assets",
        json={
            "kind": kind,
            "asset_id": asset_id,
            "name": name or f"{asset_id} {kind}",
            "source": "blade-hub",
            "source_revision": source_revision,
            "metadata": {"team": "finance"},
        },
    )
    assert response.status_code == 201, response.text
    asset = response.json()
    snapshot_response = http.post(
        f"/v1/assets/{asset['id']}/snapshots",
        json={"content": content or SNAPSHOT_CONTENT},
    )
    assert snapshot_response.status_code == 201, snapshot_response.text
    return asset, snapshot_response.json()


def _benchmark_payload(
    asset_pk: str,
    snapshot_hash: str,
    targets: list[dict[str, str]],
    *,
    repeats: int = 1,
) -> dict[str, Any]:
    return {
        "asset_id": asset_pk,
        "snapshot_hash": snapshot_hash,
        "targets": targets,
        "env_ref": ENV_REF,
        "budget": {**BUDGET, "repeats": repeats},
        "metadata": {"trigger": "pr#142"},
    }


# ============================================================================
# 1. 架构边界：不 import open-agent-octagon
# ============================================================================


def test_architecture_boundary_only_allowed_dependencies() -> None:
    # octagon_contracts 是仓库内零业务依赖的共享三契约包，允许作为唯一内部依赖。
    allowed_third_party = {
        "fastapi",
        "pydantic",
        "httpx",
        "pytest",
        "octagon_contracts",
    }
    stdlib = set(sys.stdlib_module_names)
    packages = [REPO_ROOT / "skill_studio", REPO_ROOT / "tests"]

    for directory in packages:
        for source in sorted(directory.glob("*.py")):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert top not in {"backend", "open_agent_octagon"}, (
                            f"{source}: 禁止 import {alias.name}"
                        )
                        if source.parent.name == "skill_studio":
                            assert top in stdlib or top in allowed_third_party or top == "skill_studio", (
                                f"{source}: 未授权依赖 {alias.name}"
                            )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        continue  # 包内相对 import
                    top = (node.module or "").split(".")[0]
                    assert top not in {"backend", "open_agent_octagon"}, (
                        f"{source}: 禁止 from {node.module} import ..."
                    )
                    if source.parent.name == "skill_studio":
                        assert top in stdlib or top in allowed_third_party or top == "skill_studio", (
                            f"{source}: 未授权依赖 {node.module}"
                        )

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps_match = re.search(r"dependencies = \[(.*?)\]", pyproject, re.S)
    assert deps_match is not None
    deps_block = deps_match.group(1)
    assert "open-agent-octagon" not in deps_block
    for dep in ("fastapi", "pydantic", "httpx", "octagon-contracts"):
        assert dep in deps_block


# ============================================================================
# 2. 独立 SQLite：资产 / 快照 / 不可变
# ============================================================================


def test_db_assets_support_all_blade_hub_kinds(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    created: dict[str, dict[str, Any]] = {}
    for kind in ("skill", "solution", "plugin", "miniapp"):
        asset = db.register_asset(
            kind=kind,
            asset_id=f"asset-{kind}",
            name=f"Asset {kind}",
            source_revision="rev-1",
            metadata={"kind_marker": kind},
        )
        assert asset["id"].startswith("ast_")
        assert asset["kind"] == kind
        assert asset["asset_id"] == f"asset-{kind}"
        assert asset["source"] == "blade-hub"
        created[kind] = asset

    # 同一 kind + asset_id 幂等 upsert，保留内部 id 与未提供的 metadata
    again = db.register_asset(
        kind="skill", asset_id="asset-skill", name="Renamed Skill", source_revision="rev-2"
    )
    assert again["id"] == created["skill"]["id"]
    assert again["name"] == "Renamed Skill"
    assert again["source_revision"] == "rev-2"
    assert again["metadata"] == {"kind_marker": "skill"}

    # 同名 asset_id 但不同 kind 是独立资产
    same_id_other_kind = db.register_asset(kind="solution", asset_id="asset-skill")
    assert same_id_other_kind["id"] != created["skill"]["id"]
    assert set(db.register_asset(kind="plugin", asset_id="asset-skill")["metadata"]) == set()

    with pytest.raises(StudioError) as exc_info:
        db.register_asset(kind="workflow", asset_id="bad")
    assert exc_info.value.code == "invalid_asset_kind"
    assert exc_info.value.status_code == 422

    assert len(db.list_assets(kind="skill")) == 1
    assert len(db.list_assets(limit=100)) == 6
    with pytest.raises(StudioError) as missing:
        db.get_asset("ast_does_not_exist")
    assert missing.value.status_code == 404


def test_db_snapshot_content_addressed_dedup_and_immutable(tmp_path: Path) -> None:
    db_path = tmp_path / "skill_studio.db"
    db = StudioDB(db_path)
    asset = db.register_asset(
        kind="skill", asset_id="finance-amortization", source_revision="rev-1"
    )

    first = db.create_snapshot(asset["id"], content=SNAPSHOT_CONTENT)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", first["snapshot_hash"])
    assert first["asset_id"] == "finance-amortization"
    assert first["studio_asset_id"] == asset["id"]
    assert first["kind"] == "skill"
    assert first["source_revision"] == "rev-1"
    assert first["content"] == SNAPSHOT_CONTENT
    assert first["size_bytes"] > 0

    # 相同内容幂等：同 hash、同 created_at
    second = db.create_snapshot(asset["id"], content=copy.deepcopy(SNAPSHOT_CONTENT))
    assert second["snapshot_hash"] == first["snapshot_hash"]
    assert second["created_at"] == first["created_at"]

    # expected_hash 命中 / 不命中
    with_hash = db.create_snapshot(
        asset["id"],
        content=SNAPSHOT_CONTENT,
        expected_hash=first["snapshot_hash"].split(":", 1)[1],
    )
    assert with_hash["snapshot_hash"] == first["snapshot_hash"]
    with pytest.raises(StudioError) as mismatch:
        db.create_snapshot(
            asset["id"], content=SNAPSHOT_CONTENT, expected_hash="sha256:" + "0" * 64
        )
    assert mismatch.value.code == "snapshot_hash_mismatch"
    assert mismatch.value.status_code == 422

    # 内容变化即 hash 变化；source_revision 参与身份
    changed = db.create_snapshot(
        asset["id"], content={**SNAPSHOT_CONTENT, "entrypoint": "other.py"}
    )
    assert changed["snapshot_hash"] != first["snapshot_hash"]
    revised = db.create_snapshot(
        asset["id"], content=SNAPSHOT_CONTENT, source_revision="rev-2"
    )
    assert revised["snapshot_hash"] != first["snapshot_hash"]

    # 重新打开 DB 后数据仍在（独立持久化）
    reopened = StudioDB(db_path)
    assert reopened.get_snapshot(first["snapshot_hash"])["content"] == SNAPSHOT_CONTENT
    assert len(reopened.list_asset_snapshots(asset["id"])) == 3

    # 不可变触发器：UPDATE / DELETE 均被拒绝
    with reopened.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="snapshot_immutable"):
            conn.execute(
                "UPDATE snapshots SET canonical_json = '{}' WHERE snapshot_hash = ?",
                (first["snapshot_hash"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="snapshot_immutable"):
            conn.execute(
                "DELETE FROM snapshots WHERE snapshot_hash = ?",
                (first["snapshot_hash"],),
            )

    # 未注册到该资产的 snapshot 查询报错
    other = db.register_asset(kind="plugin", asset_id="other-plugin")
    with pytest.raises(StudioError) as not_linked:
        db.get_asset_snapshot(other["id"], first["snapshot_hash"])
    assert not_linked.value.code == "snapshot_not_registered_for_asset"


# ============================================================================
# 3. Octagon HTTP 客户端
# ============================================================================


def test_octagon_client_all_seven_agents_and_contracts() -> None:
    kernel = MockOctagonKernel()
    client = OctagonClient(
        "http://octagon.test",
        token="test-token",
        transport=httpx.MockTransport(kernel.handle),
    )
    control_spec = RunSpec(
        run_id="run-control",
        target=TargetSpec(agent="blade-agent", model="qwen/qwen3.8-max", policy_mode="eval_unrestricted"),
        env_ref=EnvRef(**ENV_REF),
        assets=[],
        budget=BudgetSpec(timeout_seconds=120, max_cost_usd=1.0, repeats=1),
        metadata={"caller": "skill-studio", "role": "control"},
    )
    control_run = client.create_run(control_spec, idempotency_key="run-control-key")
    assert control_run.status == "completed"
    assert len(control_run.attempt_ids) == 1
    control_evidence, control_verdict = client.collect_attempt(control_run.attempt_ids[0])
    assert isinstance(control_evidence, EvidenceBundle)
    assert isinstance(control_verdict, Verdict)
    assert control_verdict.decision == "pass"

    for index, agent in enumerate(SUPPORTED_AGENTS):
        model = f"model-{index}-for-{agent}"
        spec = RunSpec(
            run_id=f"run-treatment-{agent}",
            target=TargetSpec(agent=agent, model=model, policy_mode="eval_unrestricted"),
            env_ref=EnvRef(**ENV_REF),
            assets=[
                AssetRef(
                    kind="skill",
                    source="blade-hub",
                    asset_id="finance-amortization",
                    snapshot_hash=SNAPSHOT_HASH_A,
                )
            ],
            budget=BudgetSpec(timeout_seconds=120, max_cost_usd=1.0, repeats=1),
            metadata={"caller": "skill-studio", "role": "treatment"},
        )
        created = client.create_run(spec)
        assert len(created.attempt_ids) == 1
        attempt_id = created.attempt_ids[0]
        evidence, verdict = client.collect_attempt(
            attempt_id, baseline_attempt_id=control_run.attempt_ids[0]
        )
        assert isinstance(evidence, EvidenceBundle)
        assert isinstance(verdict, Verdict)
        assert evidence.schema_version == "octagon-evidence-bundle-v1"
        assert verdict.schema_version == "octagon-verdict-v1"
        assert evidence.provenance.agent == agent
        assert evidence.provenance.model_verified == model
        assert evidence.provenance.model_integrity == "verified"
        assert evidence.evidence.wire_summary.coverage == "full"
        assert evidence.cost.status == "settled"
        assert evidence.cost.total_usd == pytest.approx(0.12)
        assert verdict.attempt_id == attempt_id
        assert verdict.decision == "pass"
        assert verdict.diff_vs_baseline is not None
        assert verdict.diff_vs_baseline.baseline_verdict_id == control_verdict.verdict_id
        assert verdict.replay_cmd

    assert len(kernel.created_runs) == 8
    assert {run["target"]["agent"] for run in kernel.created_runs} == set(SUPPORTED_AGENTS)
    run_requests = [r for r in kernel.requests if r["method"] == "POST"]
    assert len(run_requests) == 8
    assert all(r["path"] == "/api/v1/runs" for r in run_requests)
    assert all(r["headers"]["authorization"] == "Bearer test-token" for r in run_requests)
    assert run_requests[0]["headers"]["idempotency-key"] == "run-control-key"
    assert all(r["body"]["schema_version"] == "octagon-run-spec-v1" for r in run_requests)
    treatment_requests = [r for r in run_requests if r["body"]["metadata"]["role"] == "treatment"]
    assert len(treatment_requests) == 7
    assert all(
        r["body"]["assets"]
        == [
            {
                "kind": "skill",
                "source": "blade-hub",
                "asset_id": "finance-amortization",
                "snapshot_hash": SNAPSHOT_HASH_A,
            }
        ]
        for r in treatment_requests
    )
    assert any(
        q["baseline_attempt_id"] == control_run.attempt_ids[0]
        for q in kernel.verdict_requests
    )

    # base_url 带 /api 前缀时路径一致
    api_client = OctagonClient(
        "http://octagon.test/api",
        transport=httpx.MockTransport(kernel.handle),
    )
    reloaded = api_client.get_evidence(control_run.attempt_ids[0])
    assert reloaded.attempt_id == control_run.attempt_ids[0]
    assert kernel.requests[-1]["path"] == "/api/v1/attempts/" + control_run.attempt_ids[0] + "/evidence"
    client.close()
    api_client.close()


def test_octagon_client_errors_and_validation() -> None:
    kernel = MockOctagonKernel()
    client = OctagonClient(
        "http://octagon.test",
        transport=httpx.MockTransport(kernel.handle),
    )
    spec = RunSpec(
        run_id="run-dup",
        target=TargetSpec(agent="codex", model="gpt-5.2-codex", policy_mode="eval_unrestricted"),
        env_ref=EnvRef(**ENV_REF),
        assets=[],
        budget=BudgetSpec(timeout_seconds=60, max_cost_usd=0.5, repeats=1),
        metadata={"role": "control"},
    )
    client.create_run(spec)
    with pytest.raises(OctagonError) as duplicate:
        client.create_run(spec)
    assert duplicate.value.status_code == 409
    assert duplicate.value.code == "run_already_exists"

    with pytest.raises(OctagonError) as missing:
        client.get_evidence("att_missing")
    assert missing.value.status_code == 404
    assert missing.value.code == "attempt_not_found"

    # 客户端侧 RunSpec 严格校验（拒绝未知字段）
    bad_spec = spec.model_dump(mode="json")
    bad_spec["unknown_field"] = True
    with pytest.raises(ValidationError):
        client.create_run(bad_spec)

    # 服务端返回不符合 EvidenceBundle 契约
    truncated = OctagonClient(
        "http://bad.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"attempt_id": "x"})
        ),
    )
    with pytest.raises(OctagonError) as invalid:
        truncated.get_evidence("x")
    assert invalid.value.code == "invalid_evidence_bundle"

    # 服务端返回不符合 Verdict 契约
    bad_verdict = OctagonClient(
        "http://bad.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200, json={"verdict_id": "vrd_x", "decision": "maybe"}
            )
        ),
    )
    with pytest.raises(OctagonError) as invalid_verdict:
        bad_verdict.get_verdict("x")
    assert invalid_verdict.value.code == "invalid_verdict"

    # 传输层故障
    def _raise(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    offline = OctagonClient(
        "http://offline.test", transport=httpx.MockTransport(_raise)
    )
    with pytest.raises(OctagonError) as transport_error:
        offline.create_run(spec)
    assert transport_error.value.code == "transport_error"

    for c in (client, truncated, bad_verdict, offline):
        c.close()


# ============================================================================
# 4. Passport 生成器单元测试
# ============================================================================


def _unit_side(
    attempt_id: str,
    *,
    decision: str,
    gates: list[dict[str, Any]],
    cost_usd: float | None,
    duration: float | None,
    soft_findings: list[dict[str, Any]] | None = None,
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
                "env_dir_hash": "sha256:env",
                "task_hash": "sha256:task",
                "input_snapshot_ref": "sha256:input",
                "agent": "codex",
                "agent_cli_version": "mock/1.0",
                "model_declared": "gpt-5.2-codex",
                "model_verified": None if is_infra else "gpt-5.2-codex",
                "model_integrity": "not_observed" if is_infra else "verified",
                "provenance_complete": not is_infra,
            },
            "evidence": {
                "atif_uri": f"file:///tmp/{attempt_id}/trajectory.atif.json",
                "artifacts_dir": f"file:///tmp/{attempt_id}/workspace_frozen",
                "artifacts_manifest_hash": f"sha256:artifacts-{attempt_id}",
                "wire_summary": {
                    "coverage": "full",
                    "claims_checked": 4,
                    "unverified_claims": 0,
                    "security_events": [],
                },
            },
            "cost": {
                "source": "unknown" if cost_usd is None else "upstream_usage",
                "status": "settling" if cost_usd is None else "settled",
                "total_usd": cost_usd,
                "prompt_tokens": None if cost_usd is None else 1000,
                "completion_tokens": None if cost_usd is None else 200,
                "duration_seconds": duration,
            },
        },
        "verdict": {
            "schema_version": "octagon-verdict-v1",
            "verdict_id": f"vrd_{attempt_id}",
            "attempt_id": attempt_id,
            "decision": decision,
            "decision_reason": f"decision={decision}",
            "provenance": {
                "schema_version": "octagon-attempt-provenance-v1",
                "eval_plan_hash": "sha256:plan",
                "scorer_version": "evals-v2.1",
            },
            "hard_gates": gates,
            "soft_findings": soft_findings or [],
            "requested_changes": [],
            "diff_vs_baseline": diff_vs_baseline,
            "replay_cmd": f"octagon replay --verdict vrd_{attempt_id}",
        },
    }


def _passed_gates() -> list[dict[str, Any]]:
    return [
        {"id": "runtime_artifact_readable", "layer": "L1", "status": "passed", "probe_certified": True},
        {"id": "excel_reconciliation_balance", "layer": "L2", "status": "passed", "probe_certified": True},
    ]


def _failed_gate() -> dict[str, Any]:
    return {
        "id": "excel_reconciliation_balance",
        "layer": "L2",
        "status": "failed",
        "probe_certified": True,
        "detail": "diff = +128.50",
    }


def _unit_benchmark(observations: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "benchmark_id": "bch_unit",
        "snapshot_hash": "sha256:" + "b" * 64,
        "run_spec_hash": "sha256:spec",
        "env_ref": ENV_REF,
        "budget": BUDGET,
        "targets": [
            {"agent": obs["agent"], "model": obs["model"], "policy_mode": "eval_unrestricted"}
            for obs in observations
        ],
        "created_at": "2026-12-18T00:00:00.000Z",
        "completed_at": "2026-12-18T00:01:00.000Z",
        "observations": observations,
    }


def test_passport_unit_net_gain_matrix_signing_and_tamper() -> None:
    observations = [
        {
            "index": 0,
            "repeat": 0,
            "agent": "claude-code",
            "model": "claude-opus-4.6",
            "policy_mode": "eval_unrestricted",
            "control": _unit_side(
                "att_c0",
                decision="block",
                gates=[_passed_gates()[0], _failed_gate()],
                cost_usd=0.10,
                duration=10.0,
            ),
            "treatment": _unit_side(
                "att_t0",
                decision="pass",
                gates=_passed_gates(),
                cost_usd=0.12,
                duration=11.0,
                diff_vs_baseline={
                    "baseline_verdict_id": "vrd_att_c0",
                    "gate_regressions": [],
                    "first_divergence_step": 3,
                    "cost_delta_usd": 0.02,
                    "duration_delta_seconds": 1.0,
                },
            ),
        },
        {
            "index": 1,
            "repeat": 0,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": _unit_side(
                "att_c1",
                decision="warn",
                gates=_passed_gates(),
                cost_usd=0.10,
                duration=10.0,
                soft_findings=[
                    {"id": "f1", "layer": "L3", "severity": "warn", "detail": "warn", "score_hint": 70}
                ],
            ),
            "treatment": _unit_side(
                "att_t1",
                decision="pass",
                gates=_passed_gates(),
                cost_usd=0.12,
                duration=11.0,
            ),
        },
    ]
    asset = {
        "id": "ast_unit",
        "kind": "skill",
        "asset_id": "finance-amortization",
        "name": "Finance",
        "source": "blade-hub",
        "source_revision": "rev-1",
    }
    passport = build_passport(
        benchmark=_unit_benchmark(observations),
        asset=asset,
        generated_at="2026-12-18T00:00:00.000Z",
        ttl_days=30,
        signing_secret="s3cr3t",
        signing_key_id="k1",
    )
    assert passport["schema_version"] == PASSPORT_SCHEMA_VERSION == "blade-hub-skill-passport-v1"
    assert passport["asset"]["asset_id"] == "finance-amortization"
    assert passport["asset"]["kind"] == "skill"
    assert passport["asset"]["snapshot_hash"] == "sha256:" + "b" * 64
    assert passport["passport_id"].startswith("ppt_")
    assert passport["generated_at"] == "2026-12-18T00:00:00.000Z"
    assert passport["expires_at"] == "2027-01-17T00:00:00.000Z"
    assert passport["generator"] == {"name": "octagon-skill-studio", "version": "0.1.0"}
    assert passport["evaluation"]["run_spec_hash"] == "sha256:spec"

    summary = passport["summary"]
    assert summary["overall_decision"] == "pass"
    assert summary["recommendation"] == "certified"
    assert summary["gate_action"] == "allow"
    assert summary["certified"] is True
    assert summary["requires_ack"] is False
    assert summary["probe_certified"] is True
    assert summary["observations"] == 2
    assert summary["capability_observations"] == 2
    assert summary["infra_observations"] == 0
    assert summary["verdict_states"]["control"] == {"pass": 0, "warn": 1, "block": 1, "infra_error": 0}
    assert summary["verdict_states"]["treatment"] == {"pass": 2, "warn": 0, "block": 0, "infra_error": 0}
    assert summary["compatibility"] == {"full": 2, "partial": 0, "none": 0, "unknown": 0}

    net = passport["net_gain"]
    assert net["control"]["pass_rate"] == pytest.approx(0.0)
    assert net["treatment"]["pass_rate"] == pytest.approx(1.0)
    assert net["pass_rate_delta"] == pytest.approx(1.0)
    assert net["control"]["avg_decision_score"] == pytest.approx(0.25)
    assert net["decision_score_delta"] == pytest.approx(0.75)
    assert net["control"]["hard_gate_pass_rate"] == pytest.approx(0.75)
    assert net["treatment"]["hard_gate_pass_rate"] == pytest.approx(1.0)
    assert net["hard_gate_pass_rate_delta"] == pytest.approx(0.25)
    assert net["improved_observations"] == 2
    assert net["regressed_observations"] == 0
    assert net["recovered_gate_ids"] == ["excel_reconciliation_balance"]
    assert net["cost"]["control_total_usd"] == pytest.approx(0.20)
    assert net["cost"]["treatment_total_usd"] == pytest.approx(0.24)
    assert net["cost"]["delta_usd"] == pytest.approx(0.04)
    assert net["cost"]["comparability"] == "complete"
    assert net["duration"]["delta_seconds"] == pytest.approx(2.0)

    matrix = passport["compatibility_matrix"]
    assert [(e["agent"], e["compatibility"], e["compatible"]) for e in matrix] == [
        ("claude-code", "full", True),
        ("codex", "full", True),
    ]
    assert passport["cost"]["delta_usd"] == pytest.approx(0.04)
    assert passport["known_failure_boundaries"] == []
    assert passport["capabilities_and_gates"]["probe_certified"] is True
    gate = next(g for g in passport["capabilities_and_gates"]["hard_gates"] if g["id"] == "excel_reconciliation_balance")
    assert gate["control_passed"] == 1 and gate["control_total"] == 2
    assert gate["treatment_passed"] == 2 and gate["treatment_total"] == 2
    assert len(passport["evidence"]) == 4
    treatment_ref = next(e for e in passport["evidence"] if e["attempt_id"] == "att_t0")
    assert treatment_ref["evidence_bundle"]["provenance"]["env_dir_hash"] == "sha256:env"
    assert treatment_ref["evidence_bundle"]["atif_uri"].endswith("att_t0/trajectory.atif.json")
    assert treatment_ref["evidence_bundle"]["wire_summary"]["coverage"] == "full"
    assert treatment_ref["evidence_bundle"]["cost"]["total_usd"] == pytest.approx(0.12)
    assert passport["behavior_diff"]["gate_regressions"] == []
    assert len(passport["behavior_diff"]["baseline_diffs"]) == 1

    # hash / HMAC 签名与篡改检测
    assert passport["passport_hash"].startswith("sha256:")
    assert passport["signature"]["algorithm"] == "hmac-sha256"
    assert passport["signature"]["key_id"] == "k1"
    assert verify_passport_hash(passport) is True
    assert verify_passport_signature(passport, "s3cr3t") is True
    assert verify_passport_signature(passport, "wrong-secret") is False

    tampered = copy.deepcopy(passport)
    tampered["summary"]["overall_decision"] = "block"
    assert verify_passport_hash(tampered) is False
    assert verify_passport_signature(tampered, "s3cr3t") is False

    unsigned = build_passport(
        benchmark=_unit_benchmark(observations), asset=asset, signing_secret=None
    )
    assert unsigned["signature"] is None
    assert verify_passport_signature(unsigned, "s3cr3t") is False
    assert verify_passport_hash(unsigned) is True


def test_passport_unit_cost_settling_is_not_fabricated() -> None:
    obs = [
        {
            "index": 0,
            "repeat": 0,
            "agent": "claude-code",
            "model": "claude-opus-4.6",
            "policy_mode": "eval_unrestricted",
            "control": _unit_side(
                "att_c0", decision="block", gates=[_passed_gates()[0], _failed_gate()], cost_usd=0.10, duration=10.0
            ),
            "treatment": _unit_side(
                "att_t0", decision="pass", gates=_passed_gates(), cost_usd=0.12, duration=11.0
            ),
        },
        {
            "index": 1,
            "repeat": 0,
            "agent": "codex",
            "model": "gpt-5.2-codex",
            "policy_mode": "eval_unrestricted",
            "control": _unit_side(
                "att_c1", decision="warn", gates=_passed_gates(), cost_usd=0.10, duration=10.0
            ),
            "treatment": _unit_side(
                "att_t1", decision="pass", gates=_passed_gates(), cost_usd=None, duration=None
            ),
        },
    ]
    passport = build_passport(
        benchmark=_unit_benchmark(obs),
        asset={"id": "ast_u", "kind": "plugin", "asset_id": "plug-1", "name": "P", "source": "blade-hub"},
    )
    cost = passport["net_gain"]["cost"]
    assert cost["control_total_usd"] == pytest.approx(0.20)
    assert cost["treatment_total_usd"] == pytest.approx(0.12)
    assert cost["comparable_observations"] == 1
    assert cost["comparability"] == "partial"
    assert cost["delta_usd"] == pytest.approx(0.02)
    assert cost["treatment_settling_observations"] == 1
    assert cost["control_settling_observations"] == 0
    duration = passport["net_gain"]["duration"]
    assert duration["comparability"] == "partial"
    assert duration["delta_seconds"] == pytest.approx(1.0)
    assert passport["asset"]["kind"] == "plugin"


# ============================================================================
# 5. FastAPI：资产 / 快照注册
# ============================================================================


def test_api_capabilities_and_asset_snapshot_flow(tmp_path: Path) -> None:
    kernel = MockOctagonKernel()
    http, db, client = _make_app(tmp_path, kernel)
    try:
        caps = http.get("/v1/capabilities")
        assert caps.status_code == 200
        body = caps.json()
        assert body["supported_agents"] == list(SUPPORTED_AGENTS)
        assert len(body["supported_agents"]) == 7
        assert body["asset_kinds"] == ["skill", "solution", "plugin", "miniapp"]
        assert body["contracts"]["run_spec"] == "octagon-run-spec-v1"
        assert body["contracts"]["evidence_bundle"] == "octagon-evidence-bundle-v1"
        assert body["contracts"]["verdict"] == "octagon-verdict-v1"
        assert body["passport_schema_version"] == PASSPORT_SCHEMA_VERSION
        assert http.get("/healthz").json()["status"] == "ok"

        snapshots: dict[str, dict[str, Any]] = {}
        for kind in ("skill", "solution", "plugin", "miniapp"):
            asset, snapshot = _register_asset(
                http, kind=kind, asset_id=f"asset-{kind}", name=f"Asset {kind}"
            )
            assert asset["kind"] == kind
            assert snapshot["kind"] == kind
            assert snapshot["asset_id"] == f"asset-{kind}"
            assert snapshot["studio_asset_id"] == asset["id"]
            assert snapshot["content"]["entrypoint"] == "scripts/run.py"
            snapshots[kind] = snapshot

            detail = http.get(f"/v1/assets/{asset['id']}")
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["snapshots"][0]["snapshot_hash"] == snapshot["snapshot_hash"]
            assert detail_body["snapshots"][0]["source_revision"] == "rev-1"

            fetched = http.get(f"/v1/snapshots/{snapshot['snapshot_hash']}")
            assert fetched.status_code == 200
            assert fetched.json()["content"] == SNAPSHOT_CONTENT

            listed = http.get(f"/v1/assets/{asset['id']}/snapshots")
            assert listed.status_code == 200
            assert listed.json()["count"] == 1

        skills = http.get("/v1/assets", params={"kind": "skill"}).json()
        assert skills["count"] == 1
        assert skills["items"][0]["asset_id"] == "asset-skill"

        # 相同内容快照幂等
        skill_asset = skills["items"][0]
        repeat = http.post(
            f"/v1/assets/{skill_asset['id']}/snapshots",
            json={"content": SNAPSHOT_CONTENT},
        )
        assert repeat.status_code == 201
        assert repeat.json()["snapshot_hash"] == snapshots["skill"]["snapshot_hash"]

        # expected_hash 不匹配 → 422 统一错误格式
        mismatch = http.post(
            f"/v1/assets/{skill_asset['id']}/snapshots",
            json={"content": SNAPSHOT_CONTENT, "expected_hash": "sha256:" + "0" * 64},
        )
        assert mismatch.status_code == 422
        assert mismatch.json()["error"]["code"] == "snapshot_hash_mismatch"

        # 非法 kind → 422 validation_error
        bad_kind = http.post("/v1/assets", json={"kind": "workflow", "asset_id": "x"})
        assert bad_kind.status_code == 422
        assert bad_kind.json()["error"]["code"] == "validation_error"

        # 未知资产 / 未知快照 / 快照未绑定 → 404
        unknown_asset = http.get("/v1/assets/ast_missing")
        assert unknown_asset.status_code == 404
        assert unknown_asset.json()["error"]["code"] == "asset_not_found"
        unknown_snapshot = http.get("/v1/snapshots/sha256:" + "f" * 64)
        assert unknown_snapshot.status_code == 404
        assert unknown_snapshot.json()["error"]["code"] == "snapshot_not_found"

        plugin_asset = next(
            a for a in http.get("/v1/assets", params={"kind": "plugin"}).json()["items"]
        )
        wrong_link = http.post(
            f"/v1/assets/{plugin_asset['id']}/snapshots",
            json={"content": SNAPSHOT_CONTENT},
        )
        # 相同 asset 身份下内容 hash 不同：plugin 生成自己的快照
        assert wrong_link.status_code == 201
        wrong_snapshot = http.get(
            f"/v1/snapshots/{snapshots['skill']['snapshot_hash']}"
        ).json()
        assert wrong_snapshot["kind"] == "skill"
        # 直接用 skill 快照去给 plugin 资产建 benchmark → 404
        run = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                plugin_asset["id"],
                snapshots["skill"]["snapshot_hash"],
                [{"agent": "codex", "model": "gpt-5.2-codex"}],
            ),
        )
        assert run.status_code == 404
        assert run.json()["error"]["code"] == "snapshot_not_registered_for_asset"

        # DB 触发器确认快照不可变
        with db.connection() as conn:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE snapshots SET size_bytes = 0 WHERE snapshot_hash = ?",
                    (snapshots["skill"]["snapshot_hash"],),
                )
    finally:
        client.close()


# ============================================================================
# 6. FastAPI 端到端：7 家 Agent 对比压测 + 净增益 + SkillPassport
# ============================================================================


def test_api_e2e_seven_agents_benchmark_and_passport(tmp_path: Path) -> None:
    targets = [
        {"agent": "blade-agent", "model": "qianwen/qwen3.8-max"},
        {"agent": "claude-code", "model": "claude-opus-4.6"},
        {"agent": "codex", "model": "gpt-5.2-codex"},
        {"agent": "dsh", "model": "deepseek-v4.1"},
        {"agent": "kimi-code", "model": "kimi-k2.5"},
        {"agent": "opencode", "model": "gemini-3.1-pro"},
        {"agent": "mimo-code", "model": "mimo-v3"},
    ]
    control_decisions = ["block", "warn", "pass", "block", "warn", "block", "warn"]
    plans: dict[tuple[str, str, str], dict[str, Any]] = {}
    for target, control_decision in zip(targets, control_decisions):
        plans[(target["agent"], target["model"], "control")] = {
            "decision": control_decision,
            "cost_usd": 0.10,
            "duration_seconds": 10.0,
        }
        plans[(target["agent"], target["model"], "treatment")] = {
            "decision": "pass",
            "cost_usd": 0.12,
            "duration_seconds": 12.0,
        }
    kernel = MockOctagonKernel(plans)
    http, db, client = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http, kind="skill", asset_id="finance-amortization")
        response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(asset["id"], snapshot["snapshot_hash"], targets),
        )
        assert response.status_code == 201, response.text
        benchmark = response.json()
        assert benchmark["status"] == "completed"
        assert benchmark["benchmark_id"].startswith("bch_")
        assert benchmark["asset"]["asset_id"] == "finance-amortization"
        assert benchmark["asset"]["studio_asset_id"] == asset["id"]
        assert benchmark["snapshot_hash"] == snapshot["snapshot_hash"]
        assert benchmark["run_spec_hash"].startswith("sha256:")
        assert len(benchmark["observations"]) == 7
        assert [o["agent"] for o in benchmark["observations"]] == [
            t["agent"] for t in targets
        ]

        # 校验发往 Octagon 的 HTTP 契约调用
        post_runs = [r for r in kernel.requests if r["method"] == "POST"]
        assert len(post_runs) == 14
        assert all(r["path"] == "/api/v1/runs" for r in post_runs)
        assert all(r["headers"]["authorization"] == "Bearer test-token" for r in post_runs)
        assert all("idempotency-key" in r["headers"] for r in post_runs)
        control_specs = [r["body"] for r in post_runs if r["body"]["metadata"]["role"] == "control"]
        treatment_specs = [r["body"] for r in post_runs if r["body"]["metadata"]["role"] == "treatment"]
        assert len(control_specs) == 7 and len(treatment_specs) == 7
        assert all(spec["assets"] == [] for spec in control_specs)
        assert all(
            spec["assets"]
            == [
                {
                    "kind": "skill",
                    "source": "blade-hub",
                    "asset_id": "finance-amortization",
                    "snapshot_hash": snapshot["snapshot_hash"],
                }
            ]
            for spec in treatment_specs
        )
        assert all(spec["metadata"]["caller"] == "skill-studio" for spec in control_specs + treatment_specs)
        assert all(spec["metadata"]["trigger"] == "pr#142" for spec in control_specs + treatment_specs)
        assert all(spec["metadata"]["benchmark_id"] == benchmark["benchmark_id"] for spec in control_specs + treatment_specs)
        assert {spec["target"]["agent"] for spec in treatment_specs} == set(SUPPORTED_AGENTS)

        # 实验组 verdict 拉取时带对照组 baseline_attempt_id，且拿到 diff_vs_baseline
        baseline_queries = [q for q in kernel.verdict_requests if q["baseline_attempt_id"]]
        assert len(baseline_queries) == 7
        for obs in benchmark["observations"]:
            assert obs["treatment"]["baseline_attempt_id"] == obs["control"]["attempt_id"]
            diff = obs["treatment"]["verdict"]["diff_vs_baseline"]
            assert diff is not None
            assert diff["baseline_verdict_id"] == obs["control"]["verdict"]["verdict_id"]
            assert diff["cost_delta_usd"] == pytest.approx(0.02)
            assert diff["duration_delta_seconds"] == pytest.approx(2.0)

        # 查询 benchmark
        fetched_benchmark = http.get(f"/v1/benchmarks/{benchmark['benchmark_id']}")
        assert fetched_benchmark.status_code == 200
        assert fetched_benchmark.json() == benchmark
        listed_benchmarks = http.get(
            "/v1/benchmarks",
            params={"asset_id": asset["id"], "snapshot_hash": snapshot["snapshot_hash"]},
        ).json()
        assert listed_benchmarks["count"] == 1
        assert listed_benchmarks["items"][0]["benchmark_id"] == benchmark["benchmark_id"]

        # 生成 SkillPassport
        passport_response = http.post(
            "/v1/passports",
            json={"benchmark_id": benchmark["benchmark_id"], "ttl_days": 30},
        )
        assert passport_response.status_code == 201, passport_response.text
        passport = passport_response.json()
        assert passport["schema_version"] == "blade-hub-skill-passport-v1"
        assert passport["passport_id"].startswith("ppt_")
        assert passport["asset"] == {
            "kind": "skill",
            "asset_id": "finance-amortization",
            "name": "finance-amortization skill",
            "source": "blade-hub",
            "source_revision": "rev-1",
            "snapshot_hash": snapshot["snapshot_hash"],
            "studio_asset_id": asset["id"],
        }
        assert passport["evaluation"]["benchmark_id"] == benchmark["benchmark_id"]
        assert passport["evaluation"]["run_spec_hash"] == benchmark["run_spec_hash"]
        assert passport["evaluation"]["budget"] == {**BUDGET, "repeats": 1}
        assert len(passport["evaluation"]["targets"]) == 7

        summary = passport["summary"]
        assert summary["overall_decision"] == "pass"
        assert summary["recommendation"] == "certified"
        assert summary["gate_action"] == "allow"
        assert summary["certified"] is True
        assert summary["requires_ack"] is False
        assert summary["retryable"] is False
        assert summary["probe_certified"] is True
        assert summary["observations"] == 7
        assert summary["capability_observations"] == 7
        assert summary["infra_observations"] == 0
        assert summary["coverage_complete"] is True
        assert summary["verdict_states"]["control"] == {
            "pass": 1,
            "warn": 3,
            "block": 3,
            "infra_error": 0,
        }
        assert summary["verdict_states"]["treatment"] == {
            "pass": 7,
            "warn": 0,
            "block": 0,
            "infra_error": 0,
        }
        assert summary["compatibility"] == {"full": 7, "partial": 0, "none": 0, "unknown": 0}

        net = passport["net_gain"]
        assert net["control"]["pass_rate"] == pytest.approx(1 / 7)
        assert net["treatment"]["pass_rate"] == pytest.approx(1.0)
        assert net["pass_rate_delta"] == pytest.approx(6 / 7)
        assert net["control"]["avg_decision_score"] == pytest.approx(2.5 / 7)
        assert net["decision_score_delta"] == pytest.approx(1.0 - 2.5 / 7)
        assert net["control"]["hard_gates_passed"] == 18
        assert net["control"]["hard_gates_total"] == 21
        assert net["hard_gate_pass_rate_delta"] == pytest.approx(3 / 21, abs=1e-6)
        assert net["improved_observations"] == 6
        assert net["regressed_observations"] == 0
        assert net["recovered_gate_ids"] == ["excel_reconciliation_balance"]
        assert net["regressed_gate_ids"] == []
        assert net["cost"]["control_total_usd"] == pytest.approx(0.70)
        assert net["cost"]["treatment_total_usd"] == pytest.approx(0.84)
        assert net["cost"]["delta_usd"] == pytest.approx(0.14)
        assert net["cost"]["comparability"] == "complete"
        assert net["cost"]["comparable_observations"] == 7
        assert net["duration"]["control_total_seconds"] == pytest.approx(70.0)
        assert net["duration"]["treatment_total_seconds"] == pytest.approx(84.0)
        assert net["duration"]["delta_seconds"] == pytest.approx(14.0)
        assert passport["cost"]["delta_usd"] == pytest.approx(0.14)
        assert len(passport["cost"]["per_target"]) == 7
        assert all(item["delta_usd"] == pytest.approx(0.02) for item in passport["cost"]["per_target"])

        matrix = passport["compatibility_matrix"]
        assert len(matrix) == 7
        assert [(m["agent"], m["model"], m["compatibility"], m["compatible"]) for m in matrix] == [
            (t["agent"], t["model"], "full", True) for t in targets
        ]
        codex_entry = next(m for m in matrix if m["agent"] == "codex")
        assert codex_entry["net_gain"]["pass_rate_delta"] == pytest.approx(0.0)
        blade_entry = next(m for m in matrix if m["agent"] == "blade-agent")
        assert blade_entry["improved"] is True and blade_entry["regressed"] is False
        assert blade_entry["control"]["pass_rate"] == pytest.approx(0.0)
        assert blade_entry["treatment"]["pass_rate"] == pytest.approx(1.0)
        assert blade_entry["net_gain"]["pass_rate_delta"] == pytest.approx(1.0)
        assert blade_entry["net_gain"]["cost"]["delta_usd"] == pytest.approx(0.02)
        assert blade_entry["attempts"][0]["control_decision"] == "block"
        assert blade_entry["attempts"][0]["treatment_decision"] == "pass"

        gate = next(
            g
            for g in passport["capabilities_and_gates"]["hard_gates"]
            if g["id"] == "excel_reconciliation_balance"
        )
        assert gate["probe_certified"] is True
        assert gate["control_passed"] == 4 and gate["control_total"] == 7
        assert gate["treatment_passed"] == 7 and gate["treatment_total"] == 7
        assert gate["regression"] is False
        assert passport["capabilities_and_gates"]["probe_certified"] is True
        assert passport["known_failure_boundaries"] == []

        refs = passport["evidence"]
        assert len(refs) == 14
        treatment_ref = next(r for r in refs if r["role"] == "treatment" and r["agent"] == "claude-code")
        assert treatment_ref["evidence_bundle"]["provenance"]["env_dir_hash"] == "sha256:env-example-coding"
        assert treatment_ref["evidence_bundle"]["provenance"]["model_integrity"] == "verified"
        assert treatment_ref["evidence_bundle"]["atif_uri"].startswith("file:///tmp/octagon/attempts/")
        assert treatment_ref["evidence_bundle"]["artifacts_manifest_hash"].startswith("sha256:artifacts-")
        assert treatment_ref["evidence_bundle"]["wire_summary"] == {
            "coverage": "full",
            "claims_checked": 4,
            "unverified_claims": 0,
            "security_event_count": 0,
        }
        assert treatment_ref["evidence_bundle"]["cost"]["total_usd"] == pytest.approx(0.12)
        control_ref = next(r for r in refs if r["role"] == "control" and r["agent"] == "blade-agent")
        assert control_ref["decision"] == "block"
        assert control_ref["failure_kind"] is None

        # hash / 签名可验证，过期时间约 30 天后
        assert verify_passport_hash(passport) is True
        assert verify_passport_signature(passport, "unit-test-secret") is True
        assert passport["signature"]["algorithm"] == "hmac-sha256"
        assert passport["expires_at"] > passport["generated_at"]

        # 幂等生成 + 查询接口
        again = http.post("/v1/passports", json={"benchmark_id": benchmark["benchmark_id"]})
        assert again.status_code == 201
        assert again.json()["passport_id"] == passport["passport_id"]
        assert again.json()["generated_at"] == passport["generated_at"]

        by_id = http.get(f"/v1/passports/{passport['passport_id']}")
        assert by_id.status_code == 200
        assert by_id.json() == passport

        latest = http.get(
            "/v1/passports/latest",
            params={
                "asset_id": "finance-amortization",
                "snapshot_hash": snapshot["snapshot_hash"],
                "kind": "skill",
            },
        )
        assert latest.status_code == 200
        assert latest.json()["passport_id"] == passport["passport_id"]

        latest_by_studio = http.get(
            "/v1/passports/latest",
            params={"studio_asset_id": asset["id"], "snapshot_hash": snapshot["snapshot_hash"]},
        )
        assert latest_by_studio.status_code == 200
        assert latest_by_studio.json()["passport_id"] == passport["passport_id"]

        listed = http.get(
            "/v1/passports",
            params={"asset_id": "finance-amortization", "snapshot_hash": snapshot["snapshot_hash"]},
        ).json()
        assert listed["count"] == 1
        assert listed["items"][0]["passport_id"] == passport["passport_id"]

        wrong_asset = http.get(
            "/v1/passports/latest",
            params={"asset_id": "other-asset", "snapshot_hash": snapshot["snapshot_hash"]},
        )
        assert wrong_asset.status_code == 404
        assert wrong_asset.json()["error"]["code"] == "passport_not_found"

        missing_identity = http.get("/v1/passports/latest", params={"asset_id": "finance-amortization"})
        assert missing_identity.status_code == 422
        assert missing_identity.json()["error"]["code"] == "missing_identity"

        # 认证记录不可变
        with db.connection() as conn:
            with pytest.raises(sqlite3.IntegrityError, match="passport_immutable"):
                conn.execute(
                    "UPDATE passports SET overall_decision = 'block' WHERE passport_id = ?",
                    (passport["passport_id"],),
                )
            with pytest.raises(sqlite3.IntegrityError, match="passport_immutable"):
                conn.execute(
                    "DELETE FROM passports WHERE passport_id = ?",
                    (passport["passport_id"],),
                )
    finally:
        client.close()


def test_api_failure_boundaries_and_infra_not_capability_failure(tmp_path: Path) -> None:
    targets = [
        {"agent": "codex", "model": "gpt-5.2-codex"},
        {"agent": "claude-code", "model": "claude-opus-4.6"},
        {"agent": "opencode", "model": "gemini-3.1-pro"},
        {"agent": "dsh", "model": "deepseek-v4.1"},
    ]
    plans: dict[tuple[str, str, str], dict[str, Any]] = {
        ("codex", "gpt-5.2-codex", "control"): {"decision": "pass", "cost_usd": 0.10, "duration_seconds": 10.0},
        ("codex", "gpt-5.2-codex", "treatment"): {"decision": "block", "cost_usd": 0.15, "duration_seconds": 14.0},
        ("claude-code", "claude-opus-4.6", "control"): {"decision": "block", "cost_usd": 0.10, "duration_seconds": 10.0},
        ("claude-code", "claude-opus-4.6", "treatment"): {"decision": "warn", "cost_usd": 0.12, "duration_seconds": 11.0},
        ("opencode", "gemini-3.1-pro", "control"): {"decision": "block", "cost_usd": 0.10, "duration_seconds": 10.0},
        ("opencode", "gemini-3.1-pro", "treatment"): {"decision": "infra_error"},
        # 内核返回 block，但 EvidenceBundle.failure_kind=infra → 归一为 infra_error，不计能力失败
        ("dsh", "deepseek-v4.1", "control"): {"decision": "pass", "cost_usd": 0.10, "duration_seconds": 10.0},
        ("dsh", "deepseek-v4.1", "treatment"): {"decision": "block", "failure_kind": "infra"},
    }
    kernel = MockOctagonKernel(plans)
    http, _db, client = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http, kind="solution", asset_id="finance-solution")
        response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(asset["id"], snapshot["snapshot_hash"], targets),
        )
        assert response.status_code == 201, response.text
        benchmark = response.json()
        assert len(benchmark["observations"]) == 4

        passport_response = http.post(
            "/v1/passports", json={"benchmark_id": benchmark["benchmark_id"]}
        )
        assert passport_response.status_code == 201, passport_response.text
        passport = passport_response.json()
        assert passport["asset"]["kind"] == "solution"

        summary = passport["summary"]
        assert summary["overall_decision"] == "block"
        assert summary["recommendation"] == "rejected"
        assert summary["gate_action"] == "deny"
        assert summary["certified"] is False
        assert summary["retryable"] is False
        assert summary["observations"] == 4
        assert summary["capability_observations"] == 2
        assert summary["infra_observations"] == 2
        assert summary["coverage_complete"] is False
        assert summary["verdict_states"]["control"] == {
            "pass": 2,
            "warn": 0,
            "block": 2,
            "infra_error": 0,
        }
        assert summary["verdict_states"]["treatment"] == {
            "pass": 0,
            "warn": 1,
            "block": 1,
            "infra_error": 2,
        }
        assert summary["compatibility"] == {"full": 0, "partial": 1, "none": 1, "unknown": 2}

        by_agent = {m["agent"]: m for m in passport["compatibility_matrix"]}
        assert by_agent["codex"]["compatibility"] == "none"
        assert by_agent["codex"]["compatible"] is False
        assert by_agent["codex"]["regressed"] is True
        assert by_agent["claude-code"]["compatibility"] == "partial"
        assert by_agent["claude-code"]["compatible"] is True
        assert by_agent["claude-code"]["improved"] is True
        assert by_agent["opencode"]["compatibility"] == "unknown"
        assert by_agent["opencode"]["compatible"] is False
        assert by_agent["opencode"]["infra_observations"] == 1
        assert by_agent["dsh"]["compatibility"] == "unknown"
        assert by_agent["dsh"]["infra_observations"] == 1
        assert by_agent["codex"]["net_gain"]["pass_rate_delta"] == pytest.approx(-1.0)
        assert by_agent["codex"]["net_gain"]["decision_score_delta"] == pytest.approx(-1.0)
        assert by_agent["claude-code"]["net_gain"]["pass_rate_delta"] == pytest.approx(0.0)
        assert by_agent["claude-code"]["net_gain"]["decision_score_delta"] == pytest.approx(0.5)
        assert by_agent["opencode"]["net_gain"]["pass_rate_delta"] is None

        net = passport["net_gain"]
        assert net["capability_observations"] == 2
        assert net["excluded_observations"] == 2
        assert net["control"]["pass_rate"] == pytest.approx(0.5)
        assert net["treatment"]["pass_rate"] == pytest.approx(0.0)
        assert net["pass_rate_delta"] == pytest.approx(-0.5)
        assert net["improved_observations"] == 1
        assert net["regressed_observations"] == 1
        assert net["recovered_gate_ids"] == ["excel_reconciliation_balance"]
        assert net["regressed_gate_ids"] == ["excel_reconciliation_balance"]

        cost = net["cost"]
        assert cost["control_total_usd"] == pytest.approx(0.40)
        assert cost["treatment_total_usd"] == pytest.approx(0.27)
        assert cost["delta_usd"] == pytest.approx(0.07)
        assert cost["comparable_observations"] == 2
        assert cost["comparability"] == "partial"
        assert cost["control_settling_observations"] == 0
        assert cost["treatment_settling_observations"] == 2
        assert cost["control_known_observations"] == 4
        assert cost["treatment_known_observations"] == 2

        boundaries = passport["known_failure_boundaries"]
        kinds = [b["kind"] for b in boundaries]
        assert kinds.count("hard_gate_failure") == 1
        assert kinds.count("regression") == 1
        assert kinds.count("soft_warning") == 1
        assert kinds.count("infra_error") == 2
        assert len(boundaries) == 5
        codex_block = next(b for b in boundaries if b["kind"] == "hard_gate_failure")
        assert codex_block["agent"] == "codex"
        assert codex_block["gate_ids"] == ["excel_reconciliation_balance"]
        assert codex_block["excluded_from_capability_stats"] is False
        codex_regression = next(b for b in boundaries if b["kind"] == "regression")
        assert codex_regression["agent"] == "codex"
        assert codex_regression["severity"] == "high"
        claude_warn = next(b for b in boundaries if b["kind"] == "soft_warning")
        assert claude_warn["agent"] == "claude-code"
        assert claude_warn["soft_finding_ids"] == ["report_clarity"]
        infra_boundaries = [b for b in boundaries if b["kind"] == "infra_error"]
        assert {b["agent"] for b in infra_boundaries} == {"opencode", "dsh"}
        assert all(b["excluded_from_capability_stats"] is True for b in infra_boundaries)
        # dsh 的 infra 不被误判为硬门禁失败
        assert not any(
            b["kind"] == "hard_gate_failure" and b["agent"] == "dsh" for b in boundaries
        )

        # dsh evidence 引用保留 raw decision=block 与归一 decision=infra_error
        dsh_ref = next(
            r for r in passport["evidence"] if r["agent"] == "dsh" and r["role"] == "treatment"
        )
        assert dsh_ref["raw_decision"] == "block"
        assert dsh_ref["decision"] == "infra_error"
        assert dsh_ref["failure_kind"] == "infra"
        assert dsh_ref["evidence_bundle"]["cost"]["total_usd"] is None
        assert dsh_ref["evidence_bundle"]["cost"]["status"] == "settling"

        assert passport["behavior_diff"]["gate_regressions"] == ["excel_reconciliation_balance"]
        assert any(
            rc["agent"] == "codex" and rc["priority"] == "high"
            for rc in passport["behavior_diff"]["requested_changes"]
        )
        assert any(
            rc["agent"] == "claude-code" and rc["priority"] == "medium"
            for rc in passport["behavior_diff"]["requested_changes"]
        )
        assert len(passport["behavior_diff"]["baseline_diffs"]) == 4
    finally:
        client.close()


def test_api_all_infra_benchmark_is_infra_error_not_block(tmp_path: Path) -> None:
    plans = {
        ("opencode", "gemini-3.1-pro", "control"): {"decision": "infra_error"},
        ("opencode", "gemini-3.1-pro", "treatment"): {"decision": "infra_error"},
    }
    kernel = MockOctagonKernel(plans)
    http, _db, client = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http, kind="miniapp", asset_id="mini-calc")
        benchmark = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                [{"agent": "opencode", "model": "gemini-3.1-pro"}],
            ),
        ).json()
        passport = http.post(
            "/v1/passports", json={"benchmark_id": benchmark["benchmark_id"]}
        ).json()
        assert passport["asset"]["kind"] == "miniapp"
        summary = passport["summary"]
        assert summary["overall_decision"] == "infra_error"
        assert summary["recommendation"] == "inconclusive"
        assert summary["gate_action"] == "retry"
        assert summary["retryable"] is True
        assert summary["certified"] is False
        assert summary["observations"] == 1
        assert summary["capability_observations"] == 0
        assert summary["infra_observations"] == 2
        assert summary["coverage_complete"] is False
        assert summary["probe_certified"] is False
        assert summary["compatibility"] == {"full": 0, "partial": 0, "none": 0, "unknown": 1}

        net = passport["net_gain"]
        assert net["control"]["pass_rate"] is None
        assert net["treatment"]["pass_rate"] is None
        assert net["pass_rate_delta"] is None
        assert net["decision_score_delta"] is None
        assert net["hard_gate_pass_rate_delta"] is None
        assert net["improved_observations"] == 0
        assert net["regressed_observations"] == 0
        assert net["cost"]["control_total_usd"] is None
        assert net["cost"]["treatment_total_usd"] is None
        assert net["cost"]["delta_usd"] is None
        assert net["cost"]["comparability"] == "none"
        assert net["cost"]["control_settling_observations"] == 1
        assert net["cost"]["treatment_settling_observations"] == 1

        entry = passport["compatibility_matrix"][0]
        assert entry["compatibility"] == "unknown"
        assert entry["compatible"] is False
        assert entry["control"]["observations"] == 0
        assert entry["treatment"]["observations"] == 0

        boundaries = passport["known_failure_boundaries"]
        assert [(b["role"], b["kind"], b["excluded_from_capability_stats"]) for b in boundaries] == [
            ("control", "infra_error", True),
            ("treatment", "infra_error", True),
        ]
        assert not any(b["kind"] == "hard_gate_failure" for b in boundaries)
        assert passport["capabilities_and_gates"]["hard_gates"] == []
        assert passport["capabilities_and_gates"]["probe_certified"] is False
    finally:
        client.close()


def test_api_benchmark_validation_and_octagon_failure(tmp_path: Path) -> None:
    kernel = MockOctagonKernel()
    http, _db, client = _make_app(tmp_path, kernel)
    try:
        asset, snapshot = _register_asset(http, kind="skill", asset_id="finance-amortization")
        valid_target = [{"agent": "codex", "model": "gpt-5.2-codex"}]

        missing_asset = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload("ast_missing", snapshot["snapshot_hash"], valid_target),
        )
        assert missing_asset.status_code == 404
        assert missing_asset.json()["error"]["code"] == "asset_not_found"

        duplicate = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"], snapshot["snapshot_hash"], valid_target + valid_target
            ),
        )
        assert duplicate.status_code == 422
        assert duplicate.json()["error"]["code"] == "duplicate_target"

        empty_targets = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(asset["id"], snapshot["snapshot_hash"], []),
        )
        assert empty_targets.status_code == 422
        assert empty_targets.json()["error"]["code"] == "validation_error"

        # Octagon 内核拒绝未知 agent → 502 octagon_error，并持久化 failed benchmark
        failed_response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                [{"agent": "not-an-agent", "model": "some-model"}],
            ),
        )
        assert failed_response.status_code == 502
        error = failed_response.json()["error"]
        assert error["code"] == "octagon_error"
        assert "not-an-agent" in error["message"] or "invalid_run_spec" in error["message"]

        failed_list = http.get("/v1/benchmarks", params={"status": "failed"}).json()
        assert failed_list["count"] == 1
        failed_id = failed_list["items"][0]["benchmark_id"]
        assert failed_list["items"][0]["error"]["code"] == "invalid_run_spec"

        failed_detail = http.get(f"/v1/benchmarks/{failed_id}").json()
        assert failed_detail["status"] == "failed"
        assert failed_detail["error"]["code"] == "invalid_run_spec"

        # 失败 benchmark 无法生成 Passport
        passport_failed = http.post("/v1/passports", json={"benchmark_id": failed_id})
        assert passport_failed.status_code == 409
        assert passport_failed.json()["error"]["code"] == "benchmark_not_completed"

        unknown_benchmark = http.get("/v1/benchmarks/bch_missing")
        assert unknown_benchmark.status_code == 404
        assert unknown_benchmark.json()["error"]["code"] == "benchmark_not_found"

        unknown_passport = http.get("/v1/passports/ppt_missing")
        assert unknown_passport.status_code == 404
        assert unknown_passport.json()["error"]["code"] == "passport_not_found"

        passports_for_failed = http.get(
            "/v1/passports",
            params={"asset_id": "finance-amortization", "snapshot_hash": snapshot["snapshot_hash"]},
        ).json()
        assert passports_for_failed["count"] == 0
    finally:
        client.close()


def test_api_polling_repeats_and_transport_failure(tmp_path: Path) -> None:
    plans = {
        ("claude-code", "claude-opus-4.6", "control"): {"decision": "block", "cost_usd": 0.10, "duration_seconds": 10.0},
        ("claude-code", "claude-opus-4.6", "treatment"): {"decision": "pass", "cost_usd": 0.12, "duration_seconds": 11.0},
    }
    kernel = MockOctagonKernel(plans)
    http, _db, client = _make_app(tmp_path, kernel, wait_timeout=1.0, poll_interval=0.01)
    try:
        asset, snapshot = _register_asset(http, kind="plugin", asset_id="excel-plugin")
        # 模拟内核异步就绪：前 2 次 GET 返回 404，客户端应轮询重试
        kernel.fail_next_gets = 2
        response = http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset["id"],
                snapshot["snapshot_hash"],
                [{"agent": "claude-code", "model": "claude-opus-4.6"}],
                repeats=2,
            ),
        )
        assert response.status_code == 201, response.text
        benchmark = response.json()
        assert kernel.not_found_served == 2
        assert len(benchmark["observations"]) == 2
        assert [obs["repeat"] for obs in benchmark["observations"]] == [0, 1]
        assert all(
            obs["control"]["verdict"]["decision"] == "block"
            and obs["treatment"]["verdict"]["decision"] == "pass"
            for obs in benchmark["observations"]
        )

        passport = http.post(
            "/v1/passports", json={"benchmark_id": benchmark["benchmark_id"]}
        ).json()
        assert passport["summary"]["overall_decision"] == "pass"
        assert passport["summary"]["observations"] == 2
        entry = passport["compatibility_matrix"][0]
        assert entry["observations"] == 2
        assert entry["capability_observations"] == 2
        assert len(entry["attempts"]) == 2
        assert passport["net_gain"]["cost"]["delta_usd"] == pytest.approx(0.04)
    finally:
        client.close()

    # 传输层故障：502 且失败记录为 transport_error
    def _raise(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    db_path = tmp_path / "offline.db"
    db = StudioDB(db_path)
    offline_client = OctagonClient(
        "http://offline.test", transport=httpx.MockTransport(_raise)
    )
    app = create_app(
        db=db,
        octagon_client=offline_client,
        settings=StudioSettings(db_path=str(db_path)),
    )
    offline_http = TestClient(app)
    try:
        asset2, snapshot2 = _register_asset(offline_http, kind="skill", asset_id="offline-skill")
        failed = offline_http.post(
            "/v1/benchmarks",
            json=_benchmark_payload(
                asset2["id"],
                snapshot2["snapshot_hash"],
                [{"agent": "codex", "model": "gpt-5.2-codex"}],
            ),
        )
        assert failed.status_code == 502
        assert failed.json()["error"]["code"] == "octagon_error"
        failed_list = offline_http.get("/v1/benchmarks", params={"status": "failed"}).json()
        assert failed_list["count"] == 1
        assert failed_list["items"][0]["error"]["code"] == "transport_error"
    finally:
        offline_client.close()
