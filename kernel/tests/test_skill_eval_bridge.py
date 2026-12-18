"""Tests for T5.1 Skill Eval <-> Core Octagon Experiment Matrix Bridge."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from backend import runtime_state
from backend.config import Settings
from backend.db import _init_db_sync
from backend.experiments.models import (
    AgentModel,
    ExperimentProtocol,
    LeaderConfig,
    ProtocolLimits,
    VariantSpec,
)
from backend.experiments.protocol import ProtocolNormalizer
from backend.experiments.repository import ExperimentRepository
from backend.experiments.service import (
    ExperimentServiceError,
    create_experiment,
    preview_experiment,
)
from backend.pricing import ModelPricing, PricingTable
from backend.research_api import ResearchApiException, build_router
from backend.skill_eval.api import register_routes as register_asset_routes
from backend.skill_eval.bridge import (
    build_skill_run_telemetry,
    list_bridge_snapshots,
    resolve_skill_snapshots,
)
from backend.skill_eval.capture import Capture
from backend.skill_eval.events import EventStore
from backend.skill_eval.run_api import register_routes as register_run_routes
from backend.skill_eval.runs import RunService


def _zip_skill(name: str = "demo-skill", version: str = "0.1.0", extra: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "SKILL.md",
            f"---\nname: {name}\nmetadata:\n  version: {version}\n---\nDo the work.\n",
        )
        zf.writestr("scripts/run.py", "print('hello')\n")
        for rel, content in (extra or {}).items():
            zf.writestr(rel, content)
    return buf.getvalue()


class _FakeCatalog:
    async def discover(self) -> dict[str, Any]:
        return {"models": [{"id": "anthropic/claude-sonnet-4", "label": "Sonnet 4"}]}


@dataclass(frozen=True)
class _FakeTask:
    id: str
    env_name: str
    prompt: str
    context: dict[str, Any]
    constraints: dict[str, Any]
    timeout_seconds: int = 300


class _FakeEnv:
    def __init__(self, name: str = "bridge-env") -> None:
        self.name = name
        self.meta = {"mutations": {"allowed": ["baseline", "spacing"]}}
        self.tasks_by_id = {
            "task-1": _FakeTask(
                id="task-1",
                env_name=name,
                prompt="Inspect the repository and summarize findings.",
                context={},
                constraints={},
                timeout_seconds=300,
            )
        }


def _make_run_service(tmp_path: Path) -> RunService:
    db_path = tmp_path / "octagon.db"
    data_path = tmp_path / "data"
    settings = Settings()
    settings.skill_eval.enabled = True
    service = RunService(db_path, data_path, settings=settings)
    service.repo.initialize()
    return service


def _make_protocol(
    *,
    skill_snapshot_ids: tuple[str, ...] = (),
) -> ExperimentProtocol:
    return ExperimentProtocol(
        schema_version="octagon-experiment-protocol-v1",
        compare_mode="multi-agent",
        agents=(
            AgentModel(agent="blade-agent", model="anthropic/claude-sonnet-4"),
            AgentModel(agent="claude-code", model="anthropic/claude-sonnet-4"),
        ),
        variant_specs=(
            VariantSpec(
                schema_version="octagon-variant-spec-v1",
                mutator="baseline",
                version="1",
                seed=0,
                intensity="identity",
                params={},
            ),
        ),
        repeats=1,
        execution="serial",
        capture_policy="full",
        leader=LeaderConfig(
            schema_version="octagon-leader-config-v1",
            scope="variant-repeat",
            metric="task_score",
            tie_break="candidate_id",
        ),
        skill_snapshot_ids=skill_snapshot_ids,
        limits=ProtocolLimits(max_cells=10, max_attempts=20),
    )


def _seed_skill_versions(service: RunService) -> dict[str, Any]:
    imported_pkg = service.import_package("demo-skill.zip", _zip_skill("demo-skill", "0.1.0"))
    committed = service.commit_import(imported_pkg["id"], "demo-skill", "0.1.0")
    draft = committed["draft"]
    snap_v1 = committed["snapshot"]
    # Create an edited immutable snapshot and publish it as v2.0.0.
    snap_v2 = service.snapshot_draft(
        draft["id"],
        draft["revision"],
        [{"op": "write", "path": "scripts/v2.py", "text": "print('v2')\n", "mode": 0o644}],
    )
    release_v2 = service.publish_snapshot(snap_v2["id"], "2.0.0")
    # Also mutate the draft so the draft has uncommitted changes that are NOT a version.
    edited_draft = service.patch_draft(
        draft["id"],
        draft["revision"],
        [{"op": "write", "path": "scripts/draft_only.py", "text": "print('draft')\n", "mode": 0o644}],
    )
    return {
        "skill": committed["skill"],
        "snap_v1": snap_v1,
        "snap_v2": snap_v2,
        "release_v2": release_v2,
        "draft": edited_draft,
    }


# ---------------------------------------------------------------------------
# 1. Bridge snapshots endpoint & helpers
# ---------------------------------------------------------------------------


async def test_bridge_snapshots_empty_db_and_excludes_drafts(tmp_path: Path) -> None:
    # Uninitialized DB file (no skill_eval_* tables) returns [] gracefully.
    bare_db = tmp_path / "empty.db"
    with sqlite3.connect(bare_db):
        pass
    assert list_bridge_snapshots(bare_db) == []
    assert list_bridge_snapshots(tmp_path / "missing.db") == []

    service = _make_run_service(tmp_path)
    app = FastAPI()
    register_asset_routes(app, service)
    register_run_routes(app, service, _FakeCatalog())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        empty_resp = await client.get("/api/skill-eval/bridge/snapshots")
        assert empty_resp.status_code == 200
        assert empty_resp.json() == {"items": []}

        seeded = _seed_skill_versions(service)
        resp = await client.get("/api/skill-eval/bridge/snapshots")
        assert resp.status_code == 200
        items = resp.json()["items"]
        by_id = {item["snapshot_id"]: item for item in items}

        assert seeded["snap_v1"]["id"] in by_id
        assert seeded["snap_v2"]["id"] in by_id
        # Drafts are never listed as bridge snapshots.
        assert seeded["draft"]["id"] not in by_id

        v1 = by_id[seeded["snap_v1"]["id"]]
        assert v1["skill_name"] == "demo-skill"
        assert v1["kind"] == "snapshot"
        assert v1["version_label"] == "0.1.0"
        assert v1["manifest_hash"] == seeded["snap_v1"]["content_hash"]
        assert v1["file_count"] == 2

        v2 = by_id[seeded["snap_v2"]["id"]]
        assert v2["skill_name"] == "demo-skill"
        assert v2["kind"] == "release"
        assert v2["version_label"] == "2.0.0"
        assert v2["manifest_hash"] == seeded["snap_v2"]["content_hash"]
        assert v2["file_count"] == 3


def test_resolve_skill_snapshots_rejects_draft_and_unknown(tmp_path: Path) -> None:
    service = _make_run_service(tmp_path)
    seeded = _seed_skill_versions(service)

    resolved = resolve_skill_snapshots(
        service.repo.db_path,
        [seeded["snap_v2"]["id"], seeded["snap_v1"]["id"]],
    )
    # Deterministic order preserved.
    assert [item["snapshot_id"] for item in resolved] == [
        seeded["snap_v2"]["id"],
        seeded["snap_v1"]["id"],
    ]
    assert resolved[0]["kind"] == "release"
    assert resolved[0]["manifest_hash"] == seeded["snap_v2"]["content_hash"]
    assert resolved[1]["kind"] == "snapshot"
    assert resolved[1]["manifest_hash"] == seeded["snap_v1"]["content_hash"]

    with pytest.raises(ValueError, match="mutable drafts"):
        resolve_skill_snapshots(service.repo.db_path, [seeded["draft"]["id"]])

    with pytest.raises(ValueError, match="unknown skill snapshot"):
        resolve_skill_snapshots(service.repo.db_path, ["nonexistent-snap-id"])


# ---------------------------------------------------------------------------
# 2. Skill run telemetry endpoint & builder
# ---------------------------------------------------------------------------


async def test_skill_run_telemetry_tokens_cost_curve_atif_and_404(tmp_path: Path) -> None:
    service = _make_run_service(tmp_path)
    seeded = _seed_skill_versions(service)
    exp = service.create_experiment(seeded["skill"]["id"], "exp-telemetry")
    created = service.create_run(
        {
            "experiment_id": exp["id"],
            "snapshot_id": seeded["snap_v2"]["id"],
            "model": {"id": "anthropic/claude-sonnet-4", "provider": "openrouter"},
            "prompt": "Run the demo skill",
        },
        idempotency_key="tel-run-1",
        allowed_models=["anthropic/claude-sonnet-4"],
    )
    run_id = created["run_id"]

    # Stamp timestamps + completed status for duration calculation.
    with service.repo.transaction() as conn:
        conn.execute(
            "UPDATE skill_eval_runs SET run_status='completed', started_at=?, ended_at=? WHERE id=?",
            ("2026-11-30T08:00:00+00:00", "2026-11-30T08:00:04.500000+00:00", run_id),
        )

    store = EventStore(service.repo, Capture())
    store.append(
        run_id,
        "turn:snapshot",
        {
            "payload": {
                "turn": {
                    "id": "turn-1",
                    "loop_id": "root",
                    "role": "assistant",
                    "status": "completed",
                    "blocks": [
                        {"type": "text", "content": "Checking files"},
                        {
                            "type": "tool_use",
                            "tool_call_id": "call-1",
                            "tool_name": "Bash",
                            "content": '{"cmd":"ls"}',
                        },
                        {
                            "type": "tool_result",
                            "tool_call_id": "call-1",
                            "content": "SKILL.md\nscripts/",
                        },
                    ],
                    "usage": {
                        "input_tokens": 1000,
                        "output_tokens": 200,
                        "cache_read_input_tokens": 250,
                        "cache_creation_input_tokens": 50,
                    },
                },
                "duration_ms": 1500,
            }
        },
    )
    store.append(
        run_id,
        "turn:snapshot",
        {
            "payload": {
                "turn": {
                    "id": "turn-2",
                    "loop_id": "root",
                    "role": "assistant",
                    "status": "completed",
                    "blocks": [
                        {
                            "type": "tool_use",
                            "tool_call_id": "call-2",
                            "tool_name": "Read",
                            "content": '{"path":"missing.txt"}',
                        },
                        {
                            "type": "tool_result",
                            "tool_call_id": "call-2",
                            "content": "Error: file not found",
                        },
                    ],
                    "usage": {
                        "input_tokens": 1500,
                        "output_tokens": 300,
                        "cached_tokens": 500,
                    },
                },
                "duration_ms": 3000,
            }
        },
    )

    # Verify cost calculation with an explicit pricing table.
    pricing_file = tmp_path / "pricing.json"
    PricingTable(
        {
            "anthropic/claude-sonnet-4": ModelPricing(
                model="anthropic/claude-sonnet-4",
                prompt=3e-6,
                completion=15e-6,
                input_cache_read=0.3e-6,
                input_cache_write=3.75e-6,
            )
        }
    ).dump(pricing_file)

    direct = build_skill_run_telemetry(service, store, run_id, pricing_path=pricing_file)
    assert direct["run_id"] == run_id
    assert direct["status"] == "completed"
    assert direct["agent"] == "blade-agent"
    assert direct["model"] == {
        "model_id": "anthropic/claude-sonnet-4",
        "model_provider": "openrouter",
    }
    assert direct["snapshot_id"] == seeded["snap_v2"]["id"]
    assert direct["tokens"] == {
        "input_tokens": 2500,
        "output_tokens": 500,
        "cache_read_tokens": 750,
        "cache_write_tokens": 50,
        "total_tokens": 3000,
    }
    assert direct["pricing_status"] == "priced"
    assert direct["estimated_cost_usd"] is not None
    assert direct["estimated_cost_usd"] > 0
    assert direct["duration_ms"] == 4500

    assert len(direct["token_curve"]) == 2
    assert direct["token_curve"][0]["step_index"] == 1
    assert direct["token_curve"][0]["cumulative_tokens"] == 1200
    assert direct["token_curve"][1]["step_index"] == 2
    assert direct["token_curve"][1]["cumulative_tokens"] == 3000

    atif = direct["atif_summary"]
    assert atif["schema_version"] == "ATIF-v1.7"
    assert atif["step_count"] == 2
    assert atif["tool_calls"] == 2
    assert atif["tool_errors"] == 1
    assert atif["final_status"] == "completed"
    assert [s["step_id"] for s in atif["steps"]] == [1, 2]
    assert atif["steps"][0]["tool_name"] == "Bash"
    assert atif["steps"][1]["tool_name"] == "Read"
    assert atif["steps"][1]["status"] == "error"

    # Verify HTTP route & 404 on unknown run ID.
    app = FastAPI()
    register_asset_routes(app, service)
    register_run_routes(app, service, _FakeCatalog())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        ok_resp = await client.get(f"/api/skill-eval/runs/{run_id}/telemetry")
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["run_id"] == run_id
        assert body["tokens"]["total_tokens"] == 3000
        assert body["atif_summary"]["schema_version"] == "ATIF-v1.7"

        missing_resp = await client.get("/api/skill-eval/runs/does-not-exist/telemetry")
        assert missing_resp.status_code == 404


# ---------------------------------------------------------------------------
# 3. ExperimentProtocol & ExperimentService skill_snapshot_ids integration
# ---------------------------------------------------------------------------


def test_experiment_protocol_skill_snapshot_ids_validation() -> None:
    # Default empty tuple -> 100% backward compatible.
    base = _make_protocol()
    assert base.skill_snapshot_ids == ()
    assert base.cell_count == 1
    assert base.attempt_count == 2

    # Valid unique snapshot IDs.
    with_snaps = _make_protocol(skill_snapshot_ids=("snap-1", "snap-2"))
    assert with_snaps.skill_snapshot_ids == ("snap-1", "snap-2")
    assert with_snaps.cell_count == 1
    assert with_snaps.attempt_count == 2

    # Duplicate snapshot IDs rejected.
    with pytest.raises(ValidationError, match="skill_snapshot_ids must be unique"):
        _make_protocol(skill_snapshot_ids=("snap-1", "snap-1"))

    # Blank snapshot ID rejected.
    with pytest.raises(ValidationError, match="non-empty strings"):
        _make_protocol(skill_snapshot_ids=("   ",))


def test_experiment_preview_and_create_freeze_skill_snapshot_manifest_hashes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "octagon.db"
    data_path = tmp_path / "data"
    _init_db_sync(db_path)

    settings = Settings()
    settings.skill_eval.enabled = True
    skill_service = RunService(db_path, data_path, settings=settings)
    skill_service.repo.initialize()
    seeded = _seed_skill_versions(skill_service)

    fake_state = runtime_state.RuntimeState(
        db_path=db_path,
        data_path=data_path,
        envs={"bridge-env": _FakeEnv("bridge-env")},
    )
    monkeypatch.setattr(runtime_state, "get", lambda: fake_state)

    # 1. Backward compatible when skill_snapshot_ids is omitted.
    plain_proto = _make_protocol()
    plain_preview = preview_experiment(
        settings=settings,
        env_name="bridge-env",
        task_id="task-1",
        protocol=plain_proto,
    )
    assert "skill_snapshots" not in plain_preview.protocol.catalog_snapshot

    # 2. Preview & Create with immutable skill_snapshot_ids freeze manifest_hash.
    snap_ids = (seeded["snap_v1"]["id"], seeded["snap_v2"]["id"])
    proto_with_snaps = _make_protocol(skill_snapshot_ids=snap_ids)
    prepared = preview_experiment(
        settings=settings,
        env_name="bridge-env",
        task_id="task-1",
        protocol=proto_with_snaps,
    )
    frozen_snaps = prepared.protocol.catalog_snapshot["skill_snapshots"]
    assert [s["snapshot_id"] for s in frozen_snaps] == list(snap_ids)
    assert frozen_snaps[0]["manifest_hash"] == seeded["snap_v1"]["content_hash"]
    assert frozen_snaps[1]["manifest_hash"] == seeded["snap_v2"]["content_hash"]
    assert frozen_snaps[1]["kind"] == "release"
    assert frozen_snaps[1]["version_label"] == "2.0.0"

    # Protocol hash changes when skill snapshots are bound (audit trail integrity).
    assert prepared.preview.protocol_hash != plain_preview.preview.protocol_hash

    created = create_experiment(
        settings=settings,
        title="Skill v1 vs v2 matrix",
        question="Does v2 improve score?",
        env_name="bridge-env",
        task_id="task-1",
        protocol=proto_with_snaps,
        preview_token=prepared.preview.preview_token,
        idempotency_key="bridge-exp-create-1",
    )
    bundle = ExperimentRepository(db_path, data_path).get_bundle(created.experiment_id)
    assert bundle is not None
    persisted_protocol = json.loads(bundle["experiment"]["protocol_json"])
    assert persisted_protocol["skill_snapshot_ids"] == list(snap_ids)
    assert persisted_protocol["catalog_snapshot"]["skill_snapshots"] == frozen_snaps
    variant_summary = json.loads(bundle["variants"][0]["summary_json"])
    assert variant_summary["skill_snapshots"] == frozen_snaps

    # 3. Unknown snapshot IDs and mutable drafts are rejected cleanly.
    with pytest.raises(ExperimentServiceError) as missing_exc:
        preview_experiment(
            settings=settings,
            env_name="bridge-env",
            task_id="task-1",
            protocol=_make_protocol(skill_snapshot_ids=("missing-snap-id",)),
        )
    assert missing_exc.value.code == "protocol_invalid"

    with pytest.raises(ExperimentServiceError) as draft_exc:
        preview_experiment(
            settings=settings,
            env_name="bridge-env",
            task_id="task-1",
            protocol=_make_protocol(skill_snapshot_ids=(seeded["draft"]["id"],)),
        )
    assert draft_exc.value.code == "protocol_invalid"


async def test_research_api_preview_and_create_expose_skill_snapshots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "octagon.db"
    data_path = tmp_path / "data"
    _init_db_sync(db_path)

    settings = Settings()
    settings.skill_eval.enabled = True

    skill_service = RunService(db_path, data_path, settings=settings)
    skill_service.repo.initialize()
    seeded = _seed_skill_versions(skill_service)

    fake_state = runtime_state.RuntimeState(
        db_path=db_path,
        data_path=data_path,
        envs={"bridge-env": _FakeEnv("bridge-env")},
    )
    monkeypatch.setattr(runtime_state, "get", lambda: fake_state)

    app = FastAPI()
    app.state.settings = settings
    app.state.run_group_starter = lambda _settings, _group_id: True

    @app.exception_handler(ResearchApiException)
    async def _handle_research_exc(_request, exc: ResearchApiException):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message},
        )

    app.include_router(build_router(), prefix="/api")

    proto_dict = _make_protocol(skill_snapshot_ids=(seeded["snap_v2"]["id"],)).model_dump(
        mode="json", by_alias=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        prev = await client.post(
            "/api/experiments/preview",
            json={"env_name": "bridge-env", "task_id": "task-1", "protocol": proto_dict},
        )
        assert prev.status_code == 200, prev.text
        prev_body = prev.json()
        assert len(prev_body["skill_snapshots"]) == 1
        assert prev_body["skill_snapshots"][0]["manifest_hash"] == seeded["snap_v2"]["content_hash"]

        created = await client.post(
            "/api/experiments",
            headers={"Idempotency-Key": "http-bridge-create-1"},
            json={
                "env_name": "bridge-env",
                "task_id": "task-1",
                "title": "HTTP Bridge Matrix",
                "question": "Check pinned release",
                "preview_token": prev_body["preview_token"],
                "protocol": proto_dict,
            },
        )
        assert created.status_code == 201, created.text
        created_body = created.json()
        assert created_body["skill_snapshots"][0]["snapshot_id"] == seeded["snap_v2"]["id"]

        bad_proto = _make_protocol(skill_snapshot_ids=("nonexistent",)).model_dump(
            mode="json", by_alias=True
        )
        bad = await client.post(
            "/api/experiments/preview",
            json={"env_name": "bridge-env", "task_id": "task-1", "protocol": bad_proto},
        )
        assert bad.status_code == 400
        assert bad.json()["code"] == "protocol_invalid"
