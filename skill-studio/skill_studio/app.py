"""Skill Studio FastAPI 服务。

路由面（统一前缀 ``/v1``）：
- ``POST /v1/assets`` / ``GET /v1/assets`` / ``GET /v1/assets/{asset_pk}``
- ``POST /v1/assets/{asset_pk}/snapshots`` / ``GET /v1/snapshots/{snapshot_hash}``
- ``POST /v1/benchmarks``（发起“无 Skill 对照组 vs 加载 Skill”多 Agent/多模型矩阵压测）
- ``GET /v1/benchmarks/{benchmark_id}`` / ``GET /v1/benchmarks``
- ``POST /v1/passports``（生成 SkillPassport）
- ``GET /v1/passports/{passport_id}`` / ``GET /v1/passports/latest`` / ``GET /v1/passports``
- ``GET /v1/capabilities`` / ``GET /healthz``
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import __version__
from .db import (
    ASSET_KINDS,
    StudioDB,
    StudioError,
    canonical_json,
    sha256_prefixed,
    utc_now,
)
from .octagon_client import (
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    SUPPORTED_AGENTS,
    VERDICT_SCHEMA_VERSION,
    AssetKind,
    AssetRef,
    BudgetSpec,
    EnvRef,
    OctagonClient,
    OctagonError,
    PolicyMode,
    RunSpec,
    TargetSpec,
)
from .passport import (
    DEFAULT_TTL_DAYS,
    GENERATOR_NAME,
    GENERATOR_VERSION,
    PASSPORT_SCHEMA_VERSION,
    build_passport,
)

# ---------- settings ----------


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class StudioSettings:
    db_path: str = "skill_studio.db"
    octagon_base_url: str = "http://127.0.0.1:8100"
    octagon_token: str | None = None
    octagon_timeout_seconds: float = 30.0
    octagon_wait_timeout_seconds: float = 30.0
    octagon_poll_interval_seconds: float = 0.1
    passport_ttl_days: int = DEFAULT_TTL_DAYS
    passport_secret: str | None = None
    passport_key_id: str = "default"

    @classmethod
    def from_env(cls) -> "StudioSettings":
        return cls(
            db_path=os.environ.get("SKILL_STUDIO_DB_PATH", "skill_studio.db"),
            octagon_base_url=os.environ.get(
                "OCTAGON_BASE_URL", "http://127.0.0.1:8100"
            ),
            octagon_token=(
                os.environ.get("OCTAGON_TOKEN")
                or os.environ.get("OCTAGON_API_TOKEN")
                or None
            ),
            octagon_timeout_seconds=_env_float(
                "OCTAGON_HTTP_TIMEOUT_SECONDS", 30.0
            ),
            octagon_wait_timeout_seconds=_env_float(
                "OCTAGON_WAIT_TIMEOUT_SECONDS", 30.0
            ),
            octagon_poll_interval_seconds=_env_float(
                "OCTAGON_POLL_INTERVAL_SECONDS", 0.1
            ),
            passport_ttl_days=_env_int(
                "SKILL_STUDIO_PASSPORT_TTL_DAYS", DEFAULT_TTL_DAYS
            ),
            passport_secret=os.environ.get("SKILL_STUDIO_PASSPORT_SECRET") or None,
            passport_key_id=os.environ.get("SKILL_STUDIO_PASSPORT_KEY_ID", "default"),
        )


# ---------- request models ----------


class AssetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AssetKind
    asset_id: str = Field(min_length=1, max_length=200, description="blade-hub 资产 ID")
    name: str | None = Field(default=None, max_length=300)
    source: str = Field(default="blade-hub", min_length=1, max_length=100)
    source_revision: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] | None = None


class SnapshotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: dict[str, Any]
    source_revision: str | None = Field(default=None, max_length=200)
    expected_hash: str | None = Field(
        default=None,
        description="可选：调用方预先计算的 SHA-256（sha256:<hex> 或 64 位 hex），不一致时拒绝",
    )


class TargetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    policy_mode: PolicyMode = "eval_unrestricted"


class EnvRefInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=200)
    task_ids: list[str] = Field(default_factory=list)


class BudgetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_seconds: int = Field(default=900, gt=0)
    max_cost_usd: float = Field(default=2.0, ge=0)
    repeats: int = Field(default=1, ge=1, le=50)


class BenchmarkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(
        min_length=1,
        description="Studio 资产 ID（POST /v1/assets 返回的 id，形如 ast_...）",
    )
    snapshot_hash: str = Field(min_length=1, description="不可变快照 SHA-256")
    targets: list[TargetInput] = Field(
        min_length=1, max_length=100, description="Agent × 模型矩阵（支持全部 7 家 Agent）"
    )
    env_ref: EnvRefInput
    budget: BudgetInput = Field(default_factory=BudgetInput)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PassportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    benchmark_id: str = Field(min_length=1)
    ttl_days: int | None = Field(default=None, gt=0, le=3650)


# ---------- benchmark helpers ----------


def _slug(value: str, max_len: int = 20) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()[:max_len]
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned or 'x'}_{digest}"


def _compute_run_spec_hash(snapshot: dict[str, Any], payload: BenchmarkCreate) -> str:
    core = {
        "asset": {
            "kind": snapshot["kind"],
            "asset_id": snapshot["asset_id"],
            "source": snapshot["source"],
            "snapshot_hash": snapshot["snapshot_hash"],
        },
        "targets": [target.model_dump(mode="json") for target in payload.targets],
        "env_ref": payload.env_ref.model_dump(mode="json"),
        "budget": payload.budget.model_dump(mode="json"),
    }
    return sha256_prefixed(canonical_json(core))


def _execute_benchmark(
    client: OctagonClient,
    *,
    benchmark_id: str,
    asset: dict[str, Any],
    snapshot: dict[str, Any],
    payload: BenchmarkCreate,
    created_at: str,
) -> dict[str, Any]:
    env_ref = EnvRef(
        name=payload.env_ref.name,
        version=payload.env_ref.version,
        task_ids=list(payload.env_ref.task_ids),
    )
    budget = BudgetSpec(
        timeout_seconds=payload.budget.timeout_seconds,
        max_cost_usd=payload.budget.max_cost_usd,
        repeats=payload.budget.repeats,
    )
    snapshot_hash = snapshot["snapshot_hash"]
    asset_ref = AssetRef(
        kind=snapshot["kind"],
        source=snapshot["source"],
        asset_id=snapshot["asset_id"],
        snapshot_hash=snapshot_hash,
    )
    base_metadata = dict(payload.metadata)
    base_metadata.setdefault("caller", "skill-studio")
    base_metadata.setdefault("trigger", "studio")
    common_metadata = {
        **base_metadata,
        "benchmark_id": benchmark_id,
        "asset_kind": snapshot["kind"],
        "asset_id": snapshot["asset_id"],
        "snapshot_hash": snapshot_hash,
    }

    observations: list[dict[str, Any]] = []
    for target_index, target in enumerate(payload.targets):
        target_spec = TargetSpec(
            agent=target.agent,
            model=target.model,
            policy_mode=target.policy_mode,
        )
        tag = _slug(f"{target.agent}:{target.model}")
        control_run_id = f"{benchmark_id}-c{target_index}-{tag}"
        treatment_run_id = f"{benchmark_id}-t{target_index}-{tag}"

        control_spec = RunSpec(
            run_id=control_run_id,
            target=target_spec,
            env_ref=env_ref,
            assets=[],
            budget=budget,
            metadata={**common_metadata, "role": "control"},
        )
        treatment_spec = RunSpec(
            run_id=treatment_run_id,
            target=target_spec,
            env_ref=env_ref,
            assets=[asset_ref],
            budget=budget,
            metadata={**common_metadata, "role": "treatment"},
        )

        control_run = client.create_run(
            control_spec,
            idempotency_key=f"{benchmark_id}:control:{target_index}:{tag}",
        )
        treatment_run = client.create_run(
            treatment_spec,
            idempotency_key=f"{benchmark_id}:treatment:{target_index}:{tag}",
        )
        if (
            not control_run.attempt_ids
            or len(control_run.attempt_ids) != len(treatment_run.attempt_ids)
        ):
            raise StudioError(
                "attempt_count_mismatch",
                f"target {target.agent}/{target.model} 的对照组与实验组 attempt 数不一致"
                f"（{len(control_run.attempt_ids)} vs {len(treatment_run.attempt_ids)}）",
                502,
            )

        for pair_index, (control_attempt, treatment_attempt) in enumerate(
            zip(control_run.attempt_ids, treatment_run.attempt_ids)
        ):
            control_evidence, control_verdict = client.collect_attempt(
                control_attempt
            )
            treatment_evidence, treatment_verdict = client.collect_attempt(
                treatment_attempt, baseline_attempt_id=control_attempt
            )
            observations.append(
                {
                    "index": len(observations),
                    "repeat": pair_index,
                    "agent": target.agent,
                    "model": target.model,
                    "policy_mode": target.policy_mode,
                    "control": {
                        "run_id": control_run.run_id,
                        "attempt_id": control_attempt,
                        "evidence": control_evidence.model_dump(mode="json"),
                        "verdict": control_verdict.model_dump(mode="json"),
                    },
                    "treatment": {
                        "run_id": treatment_run.run_id,
                        "attempt_id": treatment_attempt,
                        "baseline_attempt_id": control_attempt,
                        "evidence": treatment_evidence.model_dump(mode="json"),
                        "verdict": treatment_verdict.model_dump(mode="json"),
                    },
                }
            )

    return {
        "benchmark_id": benchmark_id,
        "status": "completed",
        "asset": {
            "studio_asset_id": asset["id"],
            "kind": asset["kind"],
            "asset_id": asset["asset_id"],
            "name": asset["name"],
            "source": asset["source"],
            "source_revision": snapshot.get("source_revision"),
        },
        "snapshot_hash": snapshot_hash,
        "run_spec_hash": _compute_run_spec_hash(snapshot, payload),
        "env_ref": payload.env_ref.model_dump(mode="json"),
        "budget": payload.budget.model_dump(mode="json"),
        "targets": [target.model_dump(mode="json") for target in payload.targets],
        "metadata": payload.metadata,
        "observations": observations,
        "created_at": created_at,
        "completed_at": utc_now(),
    }


# ---------- app factory ----------


def create_app(
    *,
    db: StudioDB | None = None,
    octagon_client: OctagonClient | None = None,
    settings: StudioSettings | None = None,
) -> FastAPI:
    resolved_settings = settings or StudioSettings.from_env()
    database = db or StudioDB(resolved_settings.db_path)
    client_holder: dict[str, OctagonClient | None] = {"client": octagon_client}

    def get_client() -> OctagonClient:
        if client_holder["client"] is None:
            client_holder["client"] = OctagonClient(
                resolved_settings.octagon_base_url,
                token=resolved_settings.octagon_token,
                timeout=resolved_settings.octagon_timeout_seconds,
                wait_timeout=resolved_settings.octagon_wait_timeout_seconds,
                poll_interval=resolved_settings.octagon_poll_interval_seconds,
            )
        assert client_holder["client"] is not None
        return client_holder["client"]

    app = FastAPI(
        title="Octagon Skill Studio",
        version=__version__,
        description="独立 Skill Studio：blade-hub 资产快照、对比压测与 SkillPassport 认证",
    )
    app.state.db = database
    app.state.settings = resolved_settings
    app.state.get_octagon_client = get_client

    @app.exception_handler(StudioError)
    async def _studio_error_handler(
        _request: Request, exc: StudioError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = []
        for item in exc.errors():
            location = ".".join(str(part) for part in item.get("loc", ()))
            details.append(f"{location}: {item.get('msg')}")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "; ".join(details) or "request validation failed",
                }
            },
        )

    # ---------- meta ----------

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "octagon-skill-studio", "version": __version__}

    @app.get("/v1/capabilities")
    def capabilities() -> dict[str, Any]:
        return {
            "service": "octagon-skill-studio",
            "version": __version__,
            "supported_agents": list(SUPPORTED_AGENTS),
            "asset_kinds": list(ASSET_KINDS),
            "contracts": {
                "run_spec": RUN_SPEC_SCHEMA_VERSION,
                "evidence_bundle": EVIDENCE_BUNDLE_SCHEMA_VERSION,
                "verdict": VERDICT_SCHEMA_VERSION,
                "provenance": PROVENANCE_SCHEMA_VERSION,
            },
            "passport_schema_version": PASSPORT_SCHEMA_VERSION,
            "passport_generator": {
                "name": GENERATOR_NAME,
                "version": GENERATOR_VERSION,
            },
        }

    # ---------- assets & snapshots ----------

    @app.post("/v1/assets", status_code=201)
    def register_asset(payload: AssetCreate) -> dict[str, Any]:
        return database.register_asset(
            kind=payload.kind,
            asset_id=payload.asset_id,
            name=payload.name,
            source=payload.source,
            source_revision=payload.source_revision,
            metadata=payload.metadata,
        )

    @app.get("/v1/assets")
    def list_assets(
        kind: AssetKind | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        items = database.list_assets(kind=kind, limit=limit)
        return {"items": items, "count": len(items)}

    @app.get("/v1/assets/{asset_pk}")
    def get_asset(asset_pk: str) -> dict[str, Any]:
        asset = database.get_asset(asset_pk)
        snapshots = database.list_asset_snapshots(asset_pk)
        asset["snapshots"] = [
            {
                "snapshot_hash": snapshot["snapshot_hash"],
                "source_revision": snapshot["source_revision"],
                "size_bytes": snapshot["size_bytes"],
                "created_at": snapshot["created_at"],
            }
            for snapshot in snapshots
        ]
        return asset

    @app.post("/v1/assets/{asset_pk}/snapshots", status_code=201)
    def register_snapshot(asset_pk: str, payload: SnapshotCreate) -> dict[str, Any]:
        return database.create_snapshot(
            asset_pk,
            content=payload.content,
            source_revision=payload.source_revision,
            expected_hash=payload.expected_hash,
        )

    @app.get("/v1/assets/{asset_pk}/snapshots")
    def list_snapshots(asset_pk: str) -> dict[str, Any]:
        items = database.list_asset_snapshots(asset_pk)
        return {"items": items, "count": len(items)}

    @app.get("/v1/snapshots/{snapshot_hash}")
    def get_snapshot(snapshot_hash: str) -> dict[str, Any]:
        return database.get_snapshot(snapshot_hash)

    # ---------- benchmarks ----------

    @app.post("/v1/benchmarks", status_code=201)
    def create_benchmark(payload: BenchmarkCreate) -> dict[str, Any]:
        asset = database.get_asset(payload.asset_id)
        snapshot = database.get_asset_snapshot(payload.asset_id, payload.snapshot_hash)

        seen: set[tuple[str, str, str]] = set()
        for target in payload.targets:
            key = (target.agent, target.model, target.policy_mode)
            if key in seen:
                raise StudioError(
                    "duplicate_target",
                    f"重复的矩阵目标：{target.agent}/{target.model}/{target.policy_mode}",
                    422,
                )
            seen.add(key)

        run_spec_hash = _compute_run_spec_hash(snapshot, payload)
        record = database.create_benchmark(
            asset_pk=payload.asset_id,
            snapshot_hash=snapshot["snapshot_hash"],
            request=payload.model_dump(mode="json"),
            run_spec_hash=run_spec_hash,
        )
        benchmark_id = record["benchmark_id"]
        try:
            result = _execute_benchmark(
                get_client(),
                benchmark_id=benchmark_id,
                asset=asset,
                snapshot=snapshot,
                payload=payload,
                created_at=record["created_at"],
            )
        except OctagonError as exc:
            database.fail_benchmark(
                benchmark_id,
                {
                    "code": exc.code or "octagon_error",
                    "message": exc.message,
                    "status_code": exc.status_code,
                },
            )
            raise StudioError(
                "octagon_error",
                f"Octagon 内核调用失败：{exc.message}",
                502,
            ) from exc
        except StudioError as exc:
            database.fail_benchmark(
                benchmark_id,
                {
                    "code": exc.code,
                    "message": exc.message,
                    "status_code": exc.status_code,
                },
            )
            raise
        database.complete_benchmark(benchmark_id, result)
        return result

    @app.get("/v1/benchmarks")
    def list_benchmarks(
        asset_id: str | None = Query(
            default=None, description="Studio 资产 ID（ast_...）"
        ),
        snapshot_hash: str | None = None,
        status: Literal["running", "completed", "failed"] | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        records = database.list_benchmarks(
            asset_pk=asset_id,
            snapshot_hash=snapshot_hash,
            status=status,
            limit=limit,
        )
        items = [
            {
                "benchmark_id": record["benchmark_id"],
                "status": record["status"],
                "studio_asset_id": record["studio_asset_id"],
                "kind": record["kind"],
                "asset_id": record["asset_id"],
                "snapshot_hash": record["snapshot_hash"],
                "run_spec_hash": record["run_spec_hash"],
                "created_at": record["created_at"],
                "completed_at": record["completed_at"],
                "error": record["error"],
            }
            for record in records
        ]
        return {"items": items, "count": len(items)}

    @app.get("/v1/benchmarks/{benchmark_id}")
    def get_benchmark(benchmark_id: str) -> dict[str, Any]:
        record = database.get_benchmark(benchmark_id)
        if record["status"] == "completed" and record.get("result"):
            return record["result"]
        return {
            "benchmark_id": record["benchmark_id"],
            "status": record["status"],
            "studio_asset_id": record["studio_asset_id"],
            "kind": record["kind"],
            "asset_id": record["asset_id"],
            "snapshot_hash": record["snapshot_hash"],
            "run_spec_hash": record["run_spec_hash"],
            "request": record["request"],
            "error": record["error"],
            "created_at": record["created_at"],
            "completed_at": record["completed_at"],
        }

    # ---------- passports ----------

    @app.post("/v1/passports", status_code=201)
    def create_passport(payload: PassportCreate) -> dict[str, Any]:
        record = database.get_benchmark(payload.benchmark_id)
        existing = database.get_passport_by_benchmark(payload.benchmark_id)
        if existing is not None:
            return existing
        if record["status"] != "completed" or not record.get("result"):
            raise StudioError(
                "benchmark_not_completed",
                f"benchmark {payload.benchmark_id!r} 状态为 {record['status']}，无法生成 SkillPassport",
                409,
            )
        asset = database.get_asset(record["studio_asset_id"])
        snapshot = database.get_snapshot(record["snapshot_hash"])
        ttl_days = (
            payload.ttl_days
            if payload.ttl_days is not None
            else resolved_settings.passport_ttl_days
        )
        passport = build_passport(
            benchmark=record["result"],
            asset=asset,
            snapshot=snapshot,
            ttl_days=ttl_days,
            signing_secret=resolved_settings.passport_secret,
            signing_key_id=resolved_settings.passport_key_id,
        )
        stored, _created = database.save_passport(
            passport,
            asset_pk=asset["id"],
            benchmark_id=payload.benchmark_id,
        )
        return stored

    @app.get("/v1/passports/latest")
    def get_latest_passport(
        asset_id: str | None = Query(
            default=None, description="blade-hub 资产 ID（与 snapshot_hash 配合查询）"
        ),
        snapshot_hash: str | None = None,
        kind: AssetKind | None = None,
        studio_asset_id: str | None = Query(
            default=None, description="可选：Studio 资产 ID（ast_...）"
        ),
    ) -> dict[str, Any]:
        if studio_asset_id:
            return database.latest_passport(
                studio_asset_id=studio_asset_id,
                snapshot_hash=snapshot_hash,
                kind=kind,
            )
        if not asset_id or not snapshot_hash:
            raise StudioError(
                "missing_identity",
                "需要提供 asset_id（blade-hub 资产 ID）与 snapshot_hash，或提供 studio_asset_id",
                422,
            )
        return database.latest_passport(
            blade_hub_asset_id=asset_id,
            snapshot_hash=snapshot_hash,
            kind=kind,
        )

    @app.get("/v1/passports")
    def list_passports(
        studio_asset_id: str | None = None,
        asset_id: str | None = Query(
            default=None, description="blade-hub 资产 ID"
        ),
        snapshot_hash: str | None = None,
        kind: AssetKind | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = database.list_passports(
            studio_asset_id=studio_asset_id,
            blade_hub_asset_id=asset_id,
            snapshot_hash=snapshot_hash,
            kind=kind,
            limit=limit,
        )
        return {"items": items, "count": len(items)}

    @app.get("/v1/passports/{passport_id}")
    def get_passport(passport_id: str) -> dict[str, Any]:
        return database.get_passport(passport_id)

    return app


__all__ = [
    "AssetCreate",
    "BenchmarkCreate",
    "PassportCreate",
    "SnapshotCreate",
    "StudioSettings",
    "TargetInput",
    "create_app",
]
