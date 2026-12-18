"""Language-agnostic HTTP contract conformance suite for Octagon API v1.

Two modes are supported:

* **Local mode (default)**: starts an in-process FastAPI ``TestClient`` backed by
  a temporary SQLite database seeded with ``pass`` / ``warn`` / ``block`` /
  ``infra_error`` attempts and validates the responses against
  :mod:`backend.contracts`.
* **External mode** (``OCTAGON_CONTRACT_BASE_URL`` set): sends a valid
  ``RunSpec`` with ``agent="fake"`` to ``POST /api/v1/runs`` using ``httpx``,
  obtains the created attempt id, then runs the exact same Pydantic contract,
  404, semantic and idempotency checks against the remote service (for example
  ``open-agent-octagon-go``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.config import OctagonSection, Settings
from backend.contracts import (
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    VERDICT_SCHEMA_VERSION,
    BudgetSpec,
    EnvRef,
    EvidenceBundle,
    RunSpec,
    TargetSpec,
    Verdict,
)
from backend.db import _init_db_sync, _now_iso
from backend.verdict import register_verdict_routes


EXTERNAL_BASE_URL = os.environ.get("OCTAGON_CONTRACT_BASE_URL", "").strip()
HTTP_TIMEOUT_SECONDS = float(
    os.environ.get("OCTAGON_CONTRACT_HTTP_TIMEOUT_SECONDS", "30")
)
RUN_TIMEOUT_SECONDS = float(
    os.environ.get("OCTAGON_CONTRACT_RUN_TIMEOUT_SECONDS", "60")
)

_LOCAL_ATTEMPTS: dict[str, str] = {
    "pass": "att_contract_pass",
    "warn": "att_contract_warn",
    "block": "att_contract_block",
    "infra_error": "att_contract_infra_error",
}


@dataclass
class ConformanceTarget:
    mode: str
    client: httpx.Client
    attempt_ids: dict[str, str]
    db_path: Path | None = None


# ---------- shared HTTP validation helpers ----------------------------------


def _json_payload(
    response: httpx.Response, *, path: str, expected_status: int = 200
) -> dict[str, Any]:
    assert response.status_code == expected_status, (
        f"GET {path}: expected HTTP {expected_status}, got "
        f"{response.status_code}: {response.text[:500]}"
    )
    content_type = response.headers.get("content-type", "").lower()
    assert "application/json" in content_type, (
        f"GET {path}: expected application/json, got {content_type!r}"
    )
    try:
        body = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        pytest.fail(f"GET {path}: response is not valid JSON: {exc}")
    assert isinstance(body, dict), f"GET {path}: expected JSON object, got {type(body)}"
    return body


def _fetch_evidence_bundle(
    client: httpx.Client, attempt_id: str
) -> tuple[dict[str, Any], EvidenceBundle]:
    path = f"/api/v1/attempts/{attempt_id}/evidence"
    body = _json_payload(client.get(path), path=path)
    assert body.get("schema_version") == EVIDENCE_BUNDLE_SCHEMA_VERSION, (
        f"GET {path}: expected schema_version="
        f"{EVIDENCE_BUNDLE_SCHEMA_VERSION!r}, got {body.get('schema_version')!r}"
    )
    try:
        bundle = EvidenceBundle.model_validate(body)
    except ValidationError as exc:
        pytest.fail(f"GET {path}: EvidenceBundle contract violation:\n{exc}")
    assert bundle.attempt_id == attempt_id, (
        f"GET {path}: attempt_id mismatch: {bundle.attempt_id!r} != {attempt_id!r}"
    )
    assert bundle.provenance.schema_version == PROVENANCE_SCHEMA_VERSION
    return body, bundle


def _fetch_verdict(
    client: httpx.Client, attempt_id: str
) -> tuple[dict[str, Any], Verdict]:
    path = f"/api/v1/attempts/{attempt_id}/verdict"
    body = _json_payload(client.get(path), path=path)
    assert body.get("schema_version") == VERDICT_SCHEMA_VERSION, (
        f"GET {path}: expected schema_version={VERDICT_SCHEMA_VERSION!r}, "
        f"got {body.get('schema_version')!r}"
    )
    try:
        verdict = Verdict.model_validate(body)
    except ValidationError as exc:
        pytest.fail(f"GET {path}: Verdict contract violation:\n{exc}")
    assert verdict.attempt_id == attempt_id, (
        f"GET {path}: attempt_id mismatch: {verdict.attempt_id!r} != {attempt_id!r}"
    )
    assert verdict.verdict_id, f"GET {path}: verdict_id must not be empty"
    assert verdict.replay_cmd, f"GET {path}: replay_cmd must not be empty"
    return body, verdict


# ---------- local FastAPI fixture -------------------------------------------


def _write_attempt_artifacts(
    data_path: Path, attempt_id: str, *, include_wire: bool = False
) -> None:
    attempt_dir = data_path / "attempts" / attempt_id
    atif_path = attempt_dir / "atif" / "trajectory.json"
    atif_path.parent.mkdir(parents=True, exist_ok=True)
    atif_path.write_text(
        json.dumps(
            {
                "schema_version": "ATIF-v1.7",
                "session_id": f"sess_{attempt_id}",
                "agent": {"name": "fake", "version": "1.0.0"},
                "steps": [],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    workspace = attempt_dir / "workspace_frozen"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "answer.txt").write_text("385", encoding="utf-8")
    if include_wire:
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
                    },
                    "totals": {
                        "records": 8,
                        "logical_calls": 4,
                        "conflicts": 0,
                    },
                }
            ),
            encoding="utf-8",
        )


def _seed_local_database(data_path: Path) -> Path:
    db_path = data_path / "octagon.db"
    _init_db_sync(db_path)
    now = _now_iso()
    run_id = "run_contract"
    task_id = "task_contract"

    specs: list[dict[str, Any]] = [
        {
            "state": "pass",
            "id": _LOCAL_ATTEMPTS["pass"],
            "status": "completed",
            "score_total": 90,
            "duration_ms": 5000,
            "cost_estimate": 0.05,
            "scores": [("report_quality", 90, "ok")],
            "wire": True,
        },
        {
            "state": "warn",
            "id": _LOCAL_ATTEMPTS["warn"],
            "status": "completed",
            "score_total": 88,
            "duration_ms": 6000,
            "cost_estimate": 0.06,
            "scores": [
                (
                    "report_clarity",
                    88,
                    "warning: section 3 omits anomalous account explanation",
                )
            ],
            "wire": False,
        },
        {
            "state": "block",
            "id": _LOCAL_ATTEMPTS["block"],
            "status": "completed",
            "score_total": 45,
            "duration_ms": 7000,
            "cost_estimate": 0.07,
            "scores": [
                (
                    "excel_reconciliation_balance",
                    45,
                    "Sheet 'Summary' row 14 diff = +128.50 (expected 0.00)",
                )
            ],
            "wire": False,
        },
        {
            "state": "infra_error",
            "id": _LOCAL_ATTEMPTS["infra_error"],
            "status": "failed",
            "score_total": None,
            "duration_ms": 1000,
            "cost_estimate": None,
            "failure_kind": "infra",
            "error_code": "upstream_502",
            "error_message": "gateway 502",
            "scores": [],
            "wire": False,
        },
    ]

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks(id, env_name, prompt, created_at) VALUES(?,?,?,?)",
            (task_id, "example-coding", "Compute 1^2 + ... + 10^2", now),
        )
        conn.execute(
            "INSERT INTO runs(id, task_id, env_name, status, created_at) "
            "VALUES(?,?,?,?,?)",
            (run_id, task_id, "example-coding", "completed", now),
        )

        for index, spec in enumerate(specs):
            attempt_id = spec["id"]
            external_refs = json.dumps(
                {
                    "cli_version": "2612.0.0b41",
                    "model_used": "fake-model",
                }
            )
            columns = [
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
                "external_refs_json",
                "model_integrity_status",
                "rubric_version",
            ]
            values: list[Any] = [
                attempt_id,
                run_id,
                task_id,
                "example-coding",
                "fake",
                "fake/model",
                spec["status"],
                f"env_{attempt_id}",
                "tok",
                spec["duration_ms"],
                spec["score_total"],
                spec["cost_estimate"],
                f"{now}-{index:02d}",
                external_refs,
                "verified",
                "evals-v2.1",
            ]
            for optional_key in ("failure_kind", "error_code", "error_message"):
                if spec.get(optional_key) is not None:
                    columns.append(optional_key)
                    values.append(spec[optional_key])
            placeholders = ", ".join("?" for _ in columns)
            conn.execute(
                f"INSERT INTO attempts({', '.join(columns)}) VALUES({placeholders})",
                tuple(values),
            )

            conn.execute(
                "INSERT INTO attempt_provenance("
                "attempt_id, schema_version, env_dir_hash, task_id,"
                " task_content_hash, agent_name, agent_cli_version,"
                " model_canonical, judge_model, judge_prompt_version,"
                " rubric_hash, rubric_version, input_snapshot_ref, manifest_ref,"
                " provenance_complete, created_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt_id,
                    PROVENANCE_SCHEMA_VERSION,
                    "sha256:env",
                    task_id,
                    "sha256:task",
                    "fake",
                    "2612.0.0b41",
                    "fake-model",
                    "judge-model",
                    "judge-v1",
                    "sha256:rubric",
                    "evals-v2.1",
                    "sha256:input",
                    "sha256:manifest",
                    1,
                    now,
                ),
            )

            for dimension, value, detail in spec["scores"]:
                conn.execute(
                    "INSERT INTO scores("
                    "attempt_id, dimension, value, detail, scored_at,"
                    " evaluation_manifest_ref"
                    ") VALUES(?,?,?,?,?,?)",
                    (
                        attempt_id,
                        dimension,
                        value,
                        detail,
                        now,
                        "sha256:manifest",
                    ),
                )

            conn.execute(
                "INSERT INTO cost_key_ledgers("
                "id, run_id, scope, scope_id, agent_name, provider,"
                " attribution_mode, status, cost_usd, started_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    f"ck_{attempt_id}",
                    run_id,
                    "attempt",
                    attempt_id,
                    "fake",
                    "fake",
                    "ephemeral_run_key",
                    "final",
                    spec["cost_estimate"] or 0.0,
                    now,
                ),
            )
        conn.commit()

    for spec in specs:
        _write_attempt_artifacts(data_path, spec["id"], include_wire=spec["wire"])
    return db_path


@contextlib.contextmanager
def _local_target(base_dir: Path) -> Iterator[ConformanceTarget]:
    db_path = _seed_local_database(base_dir)
    app = FastAPI()
    app.state.settings = Settings(
        octagon=OctagonSection(data_path=base_dir, display_only=True)
    )
    register_verdict_routes(app)
    with TestClient(app, base_url="http://testserver") as client:
        yield ConformanceTarget(
            mode="local",
            client=client,
            attempt_ids=dict(_LOCAL_ATTEMPTS),
            db_path=db_path,
        )


# ---------- external service fixture ----------------------------------------


def _external_run_spec() -> RunSpec:
    env_name = os.environ.get("OCTAGON_CONTRACT_ENV_NAME", "example-coding").strip()
    env_version = os.environ.get("OCTAGON_CONTRACT_ENV_VERSION", "v1").strip()
    task_id = os.environ.get("OCTAGON_CONTRACT_TASK_ID", "sum_of_squares").strip()
    return RunSpec(
        run_id=f"run_contract_{uuid.uuid4().hex[:12]}",
        target=TargetSpec(
            agent="fake",
            model="fake/model",
            policy_mode="eval_unrestricted",
        ),
        env_ref=EnvRef(
            name=env_name or "example-coding",
            version=env_version or "v1",
            task_ids=[task_id or "sum_of_squares"],
        ),
        assets=[],
        budget=BudgetSpec(
            timeout_seconds=120,
            max_cost_usd=1.0,
            repeats=1,
        ),
        metadata={"caller": "contract-conformance-suite"},
    )


def _extract_attempt_id(body: Any) -> str:
    if isinstance(body, dict):
        for container in (body, body.get("data")):
            if not isinstance(container, dict):
                continue
            direct = container.get("attempt_id") or container.get("id")
            if isinstance(direct, str) and direct.strip():
                return direct.strip()
            attempt_ids = container.get("attempt_ids")
            if isinstance(attempt_ids, list):
                for item in attempt_ids:
                    if isinstance(item, str) and item.strip():
                        return item.strip()
                    if isinstance(item, dict):
                        nested = item.get("attempt_id") or item.get("id")
                        if isinstance(nested, str) and nested.strip():
                            return nested.strip()
    pytest.fail(
        f"POST /api/v1/runs response did not include attempt_id/attempt_ids: {body!r}"
    )


def _wait_for_attempt_ready(client: httpx.Client, attempt_id: str) -> None:
    deadline = time.monotonic() + RUN_TIMEOUT_SECONDS
    pending_statuses = {200, 202, 404, 409, 425, 503}
    last_evidence: httpx.Response | None = None
    last_verdict: httpx.Response | None = None
    while True:
        evidence_resp = client.get(
            f"/api/v1/attempts/{attempt_id}/evidence"
        )
        verdict_resp = client.get(f"/api/v1/attempts/{attempt_id}/verdict")
        last_evidence, last_verdict = evidence_resp, verdict_resp
        if evidence_resp.status_code == 200 and verdict_resp.status_code == 200:
            return
        if (
            evidence_resp.status_code not in pending_statuses
            or verdict_resp.status_code not in pending_statuses
        ):
            pytest.fail(
                f"attempt {attempt_id} failed readiness checks: "
                f"evidence={evidence_resp.status_code} {evidence_resp.text[:300]!r}; "
                f"verdict={verdict_resp.status_code} {verdict_resp.text[:300]!r}"
            )
        if time.monotonic() >= deadline:
            pytest.fail(
                f"attempt {attempt_id} did not become readable within "
                f"{RUN_TIMEOUT_SECONDS:.1f}s: "
                f"evidence={evidence_resp.status_code}; "
                f"verdict={verdict_resp.status_code}; "
                f"last evidence={last_evidence.text[:200]!r}; "
                f"last verdict={last_verdict.text[:200]!r}"
            )
        time.sleep(0.25)


@contextlib.contextmanager
def _external_target(base_url: str) -> Iterator[ConformanceTarget]:
    timeout = httpx.Timeout(HTTP_TIMEOUT_SECONDS)
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        spec = _external_run_spec()
        payload = spec.model_dump(mode="json")
        assert payload["schema_version"] == RUN_SPEC_SCHEMA_VERSION
        response = client.post("/api/v1/runs", json=payload)
        assert response.status_code in {200, 201, 202}, (
            f"POST /api/v1/runs: expected 200/201/202, got "
            f"{response.status_code}: {response.text[:500]}"
        )
        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            pytest.fail(f"POST /api/v1/runs: response is not valid JSON: {exc}")
        attempt_id = _extract_attempt_id(body)
        _wait_for_attempt_ready(client, attempt_id)
        yield ConformanceTarget(
            mode="external",
            client=client,
            attempt_ids={"fake": attempt_id},
        )


@pytest.fixture(scope="module")
def target(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ConformanceTarget]:
    if EXTERNAL_BASE_URL:
        with _external_target(EXTERNAL_BASE_URL) as external:
            yield external
    else:
        base_dir = tmp_path_factory.mktemp("contract_conformance")
        with _local_target(base_dir) as local:
            yield local


# ---------- conformance tests -----------------------------------------------


def test_evidence_bundle_conforms_to_v1_contract(target: ConformanceTarget) -> None:
    for state, attempt_id in target.attempt_ids.items():
        _body, bundle = _fetch_evidence_bundle(target.client, attempt_id)
        assert bundle.schema_version == EVIDENCE_BUNDLE_SCHEMA_VERSION
        assert bundle.provenance.schema_version == PROVENANCE_SCHEMA_VERSION
        # Touch state in assertion messages for failures against external runs.
        assert bundle.attempt_id == attempt_id, state


def test_verdict_conforms_to_v1_contract(target: ConformanceTarget) -> None:
    for state, attempt_id in target.attempt_ids.items():
        _body, verdict = _fetch_verdict(target.client, attempt_id)
        assert verdict.schema_version == VERDICT_SCHEMA_VERSION
        assert verdict.attempt_id == attempt_id, state
        assert verdict.decision in {"pass", "warn", "block", "infra_error"}
        assert verdict.hard_gates is not None
        assert verdict.soft_findings is not None
        assert verdict.requested_changes is not None


def test_verdict_semantics_are_consistent_with_evidence(
    target: ConformanceTarget,
) -> None:
    for state, attempt_id in target.attempt_ids.items():
        _evidence_body, bundle = _fetch_evidence_bundle(target.client, attempt_id)
        _verdict_body, verdict = _fetch_verdict(target.client, attempt_id)

        if bundle.failure_kind == "infra":
            assert verdict.decision == "infra_error", (
                f"{state}/{attempt_id}: infra failure_kind must map to "
                f"decision='infra_error', got {verdict.decision!r}"
            )
        if verdict.decision == "infra_error":
            assert bundle.failure_kind == "infra", (
                f"{state}/{attempt_id}: decision='infra_error' requires "
                f"evidence.failure_kind='infra', got {bundle.failure_kind!r}"
            )

        failed_certified = [
            gate
            for gate in verdict.hard_gates
            if gate.status == "failed" and gate.probe_certified
        ]
        if verdict.decision == "block":
            assert failed_certified, (
                f"{state}/{attempt_id}: block requires a failed probe_certified "
                "hard gate"
            )
        elif verdict.decision in {"pass", "warn"}:
            # infra_error intentionally bypasses block even when an execution gate
            # failed; pass/warn must never carry a failed certified hard gate.
            assert not failed_certified, (
                f"{state}/{attempt_id}: decision={verdict.decision!r} must not have "
                "failed probe_certified hard gates"
            )
        if verdict.decision == "pass":
            assert all(
                gate.status == "passed" for gate in verdict.hard_gates
            ), f"{state}/{attempt_id}: pass requires all hard gates passed"


def test_missing_attempt_returns_404(target: ConformanceTarget) -> None:
    missing_id = f"att_contract_missing_{uuid.uuid4().hex}"
    for endpoint in ("evidence", "verdict"):
        path = f"/api/v1/attempts/{missing_id}/{endpoint}"
        response = target.client.get(path)
        assert response.status_code == 404, (
            f"GET {path}: expected 404 for missing attempt, got "
            f"{response.status_code}: {response.text[:300]}"
        )


def test_repeated_reads_are_idempotent(target: ConformanceTarget) -> None:
    for attempt_id in target.attempt_ids.values():
        for endpoint in ("evidence", "verdict"):
            path = f"/api/v1/attempts/{attempt_id}/{endpoint}"
            first = target.client.get(path)
            second = target.client.get(path)
            assert first.status_code == 200, (
                f"GET {path}: first call returned {first.status_code}: "
                f"{first.text[:300]}"
            )
            assert second.status_code == 200, (
                f"GET {path}: second call returned {second.status_code}: "
                f"{second.text[:300]}"
            )
            first_json = first.json()
            second_json = second.json()
            assert first_json == second_json, (
                f"GET {path}: repeated read is not idempotent"
            )


def test_local_four_state_attempts(target: ConformanceTarget) -> None:
    if target.mode != "local":
        pytest.skip("four-state fixtures only exist in local FastAPI mode")
    assert set(target.attempt_ids) == {"pass", "warn", "block", "infra_error"}

    bundles = {
        state: _fetch_evidence_bundle(target.client, attempt_id)[1]
        for state, attempt_id in target.attempt_ids.items()
    }
    verdicts = {
        state: _fetch_verdict(target.client, attempt_id)[1]
        for state, attempt_id in target.attempt_ids.items()
    }

    assert verdicts["pass"].decision == "pass"
    assert bundles["pass"].failure_kind is None
    assert all(gate.status == "passed" for gate in verdicts["pass"].hard_gates)

    assert verdicts["warn"].decision == "warn"
    assert bundles["warn"].failure_kind is None
    assert verdicts["warn"].soft_findings
    assert all(gate.status == "passed" for gate in verdicts["warn"].hard_gates)

    assert verdicts["block"].decision == "block"
    assert bundles["block"].failure_kind is None
    assert any(
        gate.status == "failed" and gate.probe_certified
        for gate in verdicts["block"].hard_gates
    )

    # The critical infra_error invariant: never misclassified as block.
    assert verdicts["infra_error"].decision == "infra_error"
    assert verdicts["infra_error"].decision != "block"
    assert bundles["infra_error"].failure_kind == "infra"
    assert bundles["infra_error"].execution_status == "failed"


def test_local_reads_do_not_mutate_database(target: ConformanceTarget) -> None:
    if target.mode != "local":
        pytest.skip("database snapshot check only applies to local FastAPI mode")
    assert target.db_path is not None
    before = hashlib.sha256(target.db_path.read_bytes()).hexdigest()

    for attempt_id in target.attempt_ids.values():
        evidence_resp = target.client.get(
            f"/api/v1/attempts/{attempt_id}/evidence"
        )
        verdict_resp = target.client.get(
            f"/api/v1/attempts/{attempt_id}/verdict"
        )
        assert evidence_resp.status_code == 200
        assert verdict_resp.status_code == 200

    after = hashlib.sha256(target.db_path.read_bytes()).hexdigest()
    assert after == before, "read-only /api/v1 endpoints modified SQLite database"
