"""``POST /api/v1/runs`` RunSpec intake and deterministic fake execution.

The v1 run contract accepts a strict ``octagon-run-spec-v1`` payload.  For
``target.agent == "fake"`` this module materializes a complete, deterministic
run/attempt directly (SQLite rows + minimal ATIF/workspace artifacts + score
records) so local CI and external contract-conformance suites can exercise the
read-only evidence/verdict endpoints without external credentials or network.

Real agents are not silently faked: known non-fake agents return a clear 501
error code, unknown agents return 400.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request

from . import runtime_state
from .adhoc_env import ADHOC_ENV_NAME, build_adhoc_env
from .asset_resolver import (
    STUDIO_BASE_URL_ENV,
    resolve_run_assets,
    write_asset_refs_manifest,
)
from .contracts import RUN_SPEC_SCHEMA_VERSION, RunSpec
from .db import _init_db_sync, _now_iso, _open_sync, resolve_db_path
from .provenance import PROVENANCE_SCHEMA_VERSION, hash_env_dir, hash_task


class V1RunError(Exception):
    """Transport-neutral error raised by the v1 run intake."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _resolve_paths(
    request: Request,
    explicit_data_path: Path | None,
    explicit_db_path: Path | None,
) -> tuple[Path, Path]:
    if explicit_data_path is not None:
        data_path = Path(explicit_data_path)
        db_path = (
            Path(explicit_db_path)
            if explicit_db_path is not None
            else resolve_db_path(data_path)
        )
        return db_path, data_path
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        octagon = getattr(settings, "octagon", None)
        data_path_raw = getattr(octagon, "data_path", None)
        if data_path_raw is not None:
            data_path = Path(data_path_raw)
            return resolve_db_path(data_path), data_path
    try:
        state = runtime_state.get()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=500, detail="data path is not configured"
        ) from exc
    return Path(state.db_path), Path(state.data_path)


def _resolve_envs_root(
    request: Request,
    explicit_envs_path: Path | None,
    data_path: Path,
) -> Path | None:
    if explicit_envs_path is not None:
        return Path(explicit_envs_path)
    data_envs = Path(data_path) / "envs"
    if data_envs.is_dir():
        return data_envs
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        octagon = getattr(settings, "octagon", None)
        raw = getattr(octagon, "envs_path", None)
        if raw is not None and Path(raw).is_dir():
            return Path(raw)
    try:
        state = runtime_state.get()
    except RuntimeError:
        state = None
    if state is not None:
        state_settings = getattr(state, "settings", None)
        octagon = getattr(state_settings, "octagon", None)
        raw = getattr(octagon, "envs_path", None)
        if raw is not None and Path(raw).is_dir():
            return Path(raw)
    for default_envs in (Path("envs"), Path("../envs")):
        if default_envs.is_dir():
            return default_envs
    return None


def _find_env_dir(envs_root: Path | None, env_name: str) -> Path | None:
    if envs_root is None:
        return None
    candidates = [envs_root / env_name, envs_root]
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        if (
            (candidate / "meta.yaml").is_file()
            or (candidate / "tasks").is_dir()
            or (candidate / "scorer.py").is_file()
        ):
            return candidate.resolve()
    return None


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _require_adhoc_prompt(spec: RunSpec) -> str:
    """Return ``metadata.adhoc_prompt`` for ``__adhoc__`` runs or fail 422.

    Ad-hoc runs have no benchmark task on disk, so the prompt is the task.  An
    empty/blank prompt would silently create an empty attempt; reject it at the
    boundary instead.
    """
    if spec.env_ref.name != ADHOC_ENV_NAME:
        return ""
    prompt = str(spec.metadata.get("adhoc_prompt") or "").strip()
    if not prompt:
        raise V1RunError(
            422,
            "adhoc_prompt_required",
            (
                "env_ref.name == '__adhoc__' requires a non-empty "
                "metadata['adhoc_prompt']"
            ),
        )
    return prompt


def _adhoc_task_id(prompt: str) -> str:
    """Deterministic task id so repeated identical ad-hoc specs collide cleanly."""
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
    return f"adhoc_{digest}"


def _load_env_tasks(env_dir: Path, requested_task_ids: list[str]) -> list[dict[str, Any]]:
    tasks_by_id: dict[str, dict[str, Any]] = {}
    tasks_dir = env_dir / "tasks"
    if tasks_dir.is_dir():
        for path in sorted(tasks_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            task_id = str(raw.get("id") or raw.get("task_id") or path.stem)
            tasks_by_id[task_id] = raw
    if requested_task_ids:
        missing = [tid for tid in requested_task_ids if tid not in tasks_by_id]
        if missing:
            raise V1RunError(
                404,
                "task_not_found",
                f"task not found in env: {', '.join(missing)}",
            )
        raw_tasks = [tasks_by_id[tid] for tid in requested_task_ids]
    else:
        if not tasks_by_id:
            raise V1RunError(400, "env_has_no_tasks", "env has no tasks to run")
        raw_tasks = [tasks_by_id[tid] for tid in sorted(tasks_by_id)]
    return raw_tasks


def _normalize_task(
    raw: dict[str, Any],
    *,
    env_name: str,
    fallback_task_id: str | None = None,
    default_timeout: int = 600,
) -> dict[str, Any]:
    task_id = str(raw.get("id") or raw.get("task_id") or fallback_task_id or "")
    if not task_id:
        task_id = f"task_{uuid.uuid4().hex[:12]}"
    context = raw.get("context")
    constraints = raw.get("constraints")
    try:
        timeout_seconds = int(raw.get("timeout_seconds") or default_timeout)
    except (TypeError, ValueError):
        timeout_seconds = default_timeout
    return {
        "id": task_id,
        "env_name": env_name,
        "prompt": str(raw.get("prompt") or ""),
        "context": context if isinstance(context, dict) else {},
        "constraints": constraints if isinstance(constraints, dict) else {},
        "timeout_seconds": timeout_seconds,
    }


def _declared_dimensions(
    meta: dict[str, Any],
) -> tuple[list[str], dict[str, int], int]:
    dims = meta.get("dimensions") or (
        ((meta.get("eval") or {}).get("plan") or {}).get("dimensions") or []
    )
    names: list[str] = []
    weights: dict[str, int] = {}
    if isinstance(dims, list):
        for item in dims:
            if isinstance(item, dict):
                name = item.get("name") or item.get("id")
            elif isinstance(item, str):
                name = item
            else:
                name = None
            if not name:
                continue
            name = str(name)
            if name in names:
                continue
            names.append(name)
            try:
                weights[name] = int(item.get("weight", 0) or 0)
            except (AttributeError, TypeError, ValueError):
                weights[name] = 0
    if not names:
        names = ["task_completion"]
        weights = {"task_completion": 100}
    try:
        pass_threshold = int(meta.get("pass_threshold", 60))
    except (TypeError, ValueError):
        pass_threshold = 60
    return names, weights, pass_threshold


def _sha256_json(value: Any) -> str:
    canonical = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _safe_rel_path(raw: str) -> Path | None:
    try:
        path = Path(str(raw))
    except (TypeError, ValueError):
        return None
    if not str(raw).strip() or path.is_absolute():
        return None
    if any(part in {"", ".", ".."} for part in path.parts):
        return None
    return path


def _write_fake_artifacts(
    data_path: Path,
    *,
    attempt_id: str,
    task: dict[str, Any],
    model: str,
    now: str,
) -> None:
    attempt_dir = Path(data_path) / "attempts" / attempt_id
    workspace = attempt_dir / "workspace_frozen"
    workspace.mkdir(parents=True, exist_ok=True)

    fake_spec = task.get("context", {}).get("fake_agent")
    files = fake_spec.get("files") if isinstance(fake_spec, dict) else None
    wrote_file = False
    if isinstance(files, dict):
        for raw_path, content in files.items():
            rel = _safe_rel_path(raw_path)
            if rel is None:
                continue
            dest = workspace / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(content), encoding="utf-8")
            wrote_file = True
    if not wrote_file:
        (workspace / "fake_result.json").write_text(
            json.dumps(
                {
                    "task_id": task["id"],
                    "env_name": task["env_name"],
                    "agent": "fake",
                    "model": model,
                    "status": "completed",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    atif_path = attempt_dir / "atif" / "trajectory.json"
    atif_path.parent.mkdir(parents=True, exist_ok=True)
    atif_path.write_text(
        json.dumps(
            {
                "schema_version": "ATIF-v1.7",
                "session_id": f"sess_{attempt_id}",
                "agent": {"name": "fake", "version": "1.0.0"},
                "created_at": now,
                "steps": [
                    {
                        "step_id": 1,
                        "source": "agent",
                        "message": f"fake agent completed task {task['id']}",
                        "tool_calls": [],
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (attempt_dir / "events.jsonl").write_text(
        json.dumps(
            {
                "type": "task_completed",
                "ts": now,
                "payload": {"status": "ok", "agent": "fake"},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _mount_fake_assets(
    spec: RunSpec,
    attempt_records: list[dict[str, Any]],
    data_path: Path,
) -> dict[str, list[dict[str, Any]]]:
    """Resolve ``spec.assets`` for deterministic fake attempts.

    With ``SKILL_STUDIO_BASE_URL`` configured this performs the real HTTP
    reverse-pull + canonical SHA-256 verification so end-to-end suites exercise
    the mount path.  Without it, only the immutable refs are audited, keeping
    fake contract runs usable with no studio server.
    """
    studio_base_url = (os.environ.get(STUDIO_BASE_URL_ENV) or "").strip() or None
    mounted: dict[str, list[dict[str, Any]]] = {}
    for record in attempt_records:
        attempt_dir = Path(data_path) / "attempts" / record["id"]
        try:
            if studio_base_url:
                mounted[record["id"]] = resolve_run_assets(
                    list(spec.assets),
                    attempt_dir=attempt_dir,
                    studio_base_url=studio_base_url,
                )
            else:
                mounted[record["id"]] = write_asset_refs_manifest(
                    list(spec.assets), attempt_dir=attempt_dir
                )
        except ValueError as exc:
            raise V1RunError(
                422, "asset_resolution_failed", str(exc)
            ) from exc
    return mounted


def _create_fake_run(
    spec: RunSpec,
    *,
    db_path: Path,
    data_path: Path,
    envs_root: Path | None,
) -> dict[str, Any]:
    env_name = spec.env_ref.name
    if env_name == ADHOC_ENV_NAME:
        # Ad-hoc prompt runs execute a caller-supplied prompt directly; there is
        # no benchmark env directory on disk.  Use the virtual env only for its
        # env_dir/meta anchors so the rest of the fake pipeline (assets, ATIF,
        # provenance, scores) stays byte-identical.
        adhoc_prompt = _require_adhoc_prompt(spec)
        adhoc_env = build_adhoc_env(data_path)
        env_dir = adhoc_env.env_dir
        meta = dict(adhoc_env.meta)
        raw_tasks = [{"id": _adhoc_task_id(adhoc_prompt), "prompt": adhoc_prompt}]
    else:
        env_dir = _find_env_dir(envs_root, env_name)
        if env_dir is None:
            raise V1RunError(
                404,
                "env_not_found",
                f"env not found: {env_name}",
            )
        meta = _load_yaml_mapping(env_dir / "meta.yaml")
        raw_tasks = _load_env_tasks(env_dir, list(spec.env_ref.task_ids))
    tasks = [
        _normalize_task(
            raw,
            env_name=env_name,
            fallback_task_id=str(raw.get("id") or raw.get("task_id") or ""),
            default_timeout=int(spec.budget.timeout_seconds or 600),
        )
        for raw in raw_tasks
    ]
    dimension_names, weights, pass_threshold = _declared_dimensions(meta)
    # Deterministic fake output: every declared dimension gets a passing
    # score, weighted exactly like the env rubric/probe aggregator.
    dimension_scores = [
        {
            "dimension": name,
            "value": 100,
            "detail": f"fake agent deterministic pass for {name}",
        }
        for name in dimension_names
    ]
    weight_total = sum(weights.get(name, 0) for name in dimension_names)
    if weight_total > 0:
        score_total = round(
            sum(weights.get(name, 0) * 100 for name in dimension_names)
            / weight_total
        )
    else:
        score_total = 100
    if score_total < pass_threshold:
        score_total = pass_threshold
    manifest_ref = _sha256_json(
        {
            "scorer_version": "fake-v1",
            "dimensions": dimension_names,
            "pass_threshold": pass_threshold,
        }
    )
    rubric_hash = _sha256_json(meta or {"env": env_name})

    _init_db_sync(db_path)
    now = _now_iso()
    env_dir_hash = hash_env_dir(env_dir) or _sha256_json(
        {"env": env_name, "version": spec.env_ref.version}
    )
    with _open_sync(db_path) as conn:
        if conn.execute("SELECT id FROM runs WHERE id=?", (spec.run_id,)).fetchone():
            raise V1RunError(
                409,
                "run_id_conflict",
                f"run already exists: {spec.run_id}",
            )

    attempt_records: list[dict[str, Any]] = []
    for task in tasks:
        for _ in range(int(spec.budget.repeats)):
            attempt_id = f"att_{uuid.uuid4().hex[:12]}"
            attempt_records.append(
                {
                    "id": attempt_id,
                    "task": task,
                }
            )

    for record in attempt_records:
        _write_fake_artifacts(
            data_path,
            attempt_id=record["id"],
            task=record["task"],
            model=spec.target.model,
            now=now,
        )

    mounted_assets_by_attempt: dict[str, list[dict[str, Any]]] = {}
    if spec.assets:
        mounted_assets_by_attempt = _mount_fake_assets(spec, attempt_records, data_path)

    first_task_id = tasks[0]["id"]
    try:
        with _open_sync(db_path, immediate=True) as conn:
            existing = conn.execute(
                "SELECT id FROM runs WHERE id=?", (spec.run_id,)
            ).fetchone()
            if existing is not None:
                raise V1RunError(
                    409,
                    "run_id_conflict",
                    f"run already exists: {spec.run_id}",
                )

            for task in tasks:
                conn.execute(
                    "INSERT INTO tasks(id, env_name, prompt, context_json,"
                    " constraints_json, timeout_seconds, source, created_at)"
                    " VALUES(?, ?, ?, ?, ?, ?, 'file', ?)"
                    " ON CONFLICT(id) DO UPDATE SET"
                    " env_name=excluded.env_name, prompt=excluded.prompt,"
                    " context_json=excluded.context_json,"
                    " constraints_json=excluded.constraints_json,"
                    " timeout_seconds=excluded.timeout_seconds",
                    (
                        task["id"],
                        task["env_name"],
                        task["prompt"],
                        json.dumps(task["context"], ensure_ascii=False),
                        json.dumps(task["constraints"], ensure_ascii=False),
                        task["timeout_seconds"],
                        now,
                    ),
                )

            conn.execute(
                "INSERT INTO runs(id, task_id, env_name, status, compare_mode,"
                " model, execution, rubric_version, created_at, started_at, ended_at)"
                " VALUES(?, ?, ?, 'completed', 'multi-agent', ?, 'parallel',"
                " ?, ?, ?, ?)",
                (
                    spec.run_id,
                    first_task_id,
                    env_name,
                    spec.target.model,
                    "fake-v1",
                    now,
                    now,
                    now,
                ),
            )

            for record in attempt_records:
                attempt_id = record["id"]
                task = record["task"]
                external_refs = {
                    "cli_version": "fake-1.0.0",
                    "model_used": spec.target.model,
                    "policy_mode": spec.target.policy_mode,
                    "run_spec_schema_version": RUN_SPEC_SCHEMA_VERSION,
                    "env_version": spec.env_ref.version,
                    "metadata": spec.metadata,
                }
                mounted_assets = mounted_assets_by_attempt.get(attempt_id)
                if mounted_assets:
                    external_refs["mounted_assets"] = [
                        {
                            "kind": asset.get("kind"),
                            "asset_id": asset.get("asset_id"),
                            "snapshot_hash": asset.get("snapshot_hash"),
                            "resolved": bool(asset.get("resolved")),
                            "file_count": len(asset.get("files") or []),
                        }
                        for asset in mounted_assets
                    ]
                conn.execute(
                    "INSERT INTO attempts("
                    " id, run_id, task_id, env_name, agent_name, model,"
                    " rubric_version, status, transport_status, env_session_id,"
                    " env_token_hash, external_refs_json, event_count,"
                    " last_event_at, token_usage_json, cost_estimate, duration_ms,"
                    " score_total, created_at, started_at, ended_at,"
                    " execution_status, execution_started_at, execution_ended_at,"
                    " scoring_status, scoring_started_at, scoring_ended_at,"
                    " model_integrity_status"
                    ") VALUES(?, ?, ?, ?, 'fake', ?, 'fake-v1', 'completed', 'ok',"
                    " ?, ?, ?, 1, ?, '{}', 0.0, 0, ?, ?, ?, ?, 'completed', ?, ?,"
                    " 'completed', ?, ?, 'verified')",
                    (
                        attempt_id,
                        spec.run_id,
                        task["id"],
                        env_name,
                        spec.target.model,
                        f"env_{attempt_id[4:]}",
                        _sha256_json({"attempt_id": attempt_id, "token": "fake"}),
                        json.dumps(external_refs, ensure_ascii=False, sort_keys=True),
                        now,
                        score_total,
                        now,
                        now,
                        now,
                        now,
                        now,
                        now,
                        now,
                    ),
                )

                task_hash = hash_task(
                    {
                        "id": task["id"],
                        "env_name": env_name,
                        "prompt": task["prompt"],
                        "context": task["context"],
                        "constraints": task["constraints"],
                        "timeout_seconds": task["timeout_seconds"],
                    }
                )
                input_snapshot_ref = _sha256_json(
                    {
                        "prompt": task["prompt"],
                        "context": task["context"],
                        "constraints": task["constraints"],
                        "timeout_seconds": task["timeout_seconds"],
                    }
                )
                conn.execute(
                    "INSERT INTO attempt_provenance("
                    " attempt_id, schema_version, env_dir_hash, task_id,"
                    " task_content_hash, agent_name, agent_cli_version,"
                    " model_canonical, judge_model, judge_prompt_version,"
                    " rubric_hash, rubric_version, input_snapshot_ref,"
                    " manifest_ref, provenance_complete, created_at"
                    ") VALUES(?, ?, ?, ?, ?, 'fake', 'fake-1.0.0', ?,"
                    " 'fake-scorer', 'fake-v1', ?, 'fake-v1', ?, ?, 1, ?)",
                    (
                        attempt_id,
                        PROVENANCE_SCHEMA_VERSION,
                        env_dir_hash,
                        task["id"],
                        task_hash,
                        spec.target.model,
                        rubric_hash,
                        input_snapshot_ref,
                        manifest_ref,
                        now,
                    ),
                )

                for row in dimension_scores:
                    conn.execute(
                        "INSERT INTO scores("
                        " attempt_id, dimension, value, detail, scored_at,"
                        " evaluation_manifest_ref"
                        ") VALUES(?, ?, ?, ?, ?, ?)",
                        (
                            attempt_id,
                            row["dimension"],
                            int(row["value"]),
                            row["detail"],
                            now,
                            manifest_ref,
                        ),
                    )

                conn.execute(
                    "INSERT INTO cost_key_ledgers("
                    " id, run_id, scope, scope_id, agent_name, provider,"
                    " attribution_mode, status, cost_usd, started_at, finalized_at"
                    ") VALUES(?, ?, 'attempt', ?, 'fake', 'fake',"
                    " 'ephemeral_run_key', 'final', 0.0, ?, ?)",
                    (
                        f"ck_{attempt_id}",
                        spec.run_id,
                        attempt_id,
                        now,
                        now,
                    ),
                )
            conn.commit()
    except V1RunError:
        raise
    except Exception as exc:  # noqa: BLE001 - map to clear HTTP error
        raise V1RunError(
            500,
            "run_creation_failed",
            f"failed to persist fake run: {exc}",
        ) from exc

    return {
        "run_id": spec.run_id,
        "attempt_ids": [record["id"] for record in attempt_records],
        "status": "completed",
    }


def _list_v1_runs_sync(
    db_path: Path, *, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    if not db_path.is_file():
        return {"items": [], "total": 0}
    with _open_sync(db_path) as conn:
        conn.row_factory = sqlite3.Row
        total_row = conn.execute("SELECT COUNT(*) FROM runs").fetchone()
        total = int(total_row[0]) if total_row else 0
        run_rows = conn.execute(
            "SELECT id, task_id, env_name, status, created_at "
            "FROM runs ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        if not run_rows:
            return {"items": [], "total": total}
        run_ids = [r["id"] for r in run_rows]
        placeholders = ",".join("?" for _ in run_ids)
        attempt_rows = conn.execute(
            f"SELECT id, run_id, task_id, env_name, agent_name, model, status, "
            f"score_total, duration_ms, cost_estimate, created_at, ended_at "
            f"FROM attempts WHERE run_id IN ({placeholders}) "
            f"ORDER BY created_at ASC",
            run_ids,
        ).fetchall()
    attempts_by_run: dict[str, list[dict[str, Any]]] = {rid: [] for rid in run_ids}
    for row in attempt_rows:
        attempts_by_run.setdefault(row["run_id"], []).append(dict(row))
    items = []
    for row in run_rows:
        item = dict(row)
        item["attempts"] = attempts_by_run.get(row["id"], [])
        items.append(item)
    return {"items": items, "total": total}


def _get_v1_run_sync(db_path: Path, run_id: str) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    with _open_sync(db_path) as conn:
        conn.row_factory = sqlite3.Row
        run_row = conn.execute(
            "SELECT id, task_id, env_name, status, created_at "
            "FROM runs WHERE id=?",
            (run_id,),
        ).fetchone()
        if run_row is None:
            return None
        attempt_rows = conn.execute(
            "SELECT id, run_id, task_id, env_name, agent_name, model, status, "
            "score_total, duration_ms, cost_estimate, created_at, ended_at "
            "FROM attempts WHERE run_id=? ORDER BY created_at ASC",
            (run_id,),
        ).fetchall()
    item = dict(run_row)
    item["attempts"] = [dict(r) for r in attempt_rows]
    return item


def _run_exists_in_db(db_path: Path, run_id: str) -> bool:
    if not db_path.is_file():
        return False
    with _open_sync(db_path) as conn:
        row = conn.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone()
    return row is not None


async def _create_real_run(
    spec: RunSpec,
    *,
    request: Request,
    background_tasks: BackgroundTasks,
    db_path: Path,
) -> dict[str, Any]:
    is_adhoc = spec.env_ref.name == ADHOC_ENV_NAME
    # Validate the prompt before runtime lookup: an __adhoc__ spec without a
    # prompt is a caller error (422), not "runtime not initialized" (501).
    adhoc_prompt = _require_adhoc_prompt(spec)
    try:
        state = runtime_state.get()
    except RuntimeError as exc:
        raise V1RunError(
            501,
            "agent_not_supported",
            (
                f"agent {spec.target.agent!r} requires an initialized kernel runtime; "
                "only target.agent='fake' is supported without lifespan runtime_state"
            ),
        ) from exc

    if is_adhoc:
        # No on-disk benchmark env exists for ad-hoc prompts. Register the
        # virtual env lazily so run_service / run_dispatch / blade_service /
        # scoring_queue / verdict all resolve the same env object.
        env = state.envs.get(ADHOC_ENV_NAME)
        if env is None:
            env = build_adhoc_env(state.data_path)
            state.envs[ADHOC_ENV_NAME] = env
    else:
        env = state.envs.get(spec.env_ref.name)
        if env is None:
            raise V1RunError(
                404, "env_not_found", f"env not found: {spec.env_ref.name}"
            )

    if await asyncio.to_thread(_run_exists_in_db, db_path, spec.run_id):
        raise V1RunError(409, "run_id_conflict", f"run already exists: {spec.run_id}")

    if is_adhoc:
        # The prompt is the task; env_ref.task_ids is irrelevant (there are no
        # benchmark tasks) and must not trigger env_has_no_tasks.
        selected_task_id: str | None = None
    else:
        available_tasks = {t.id: t for t in (getattr(env, "tasks", None) or [])}
        if spec.env_ref.task_ids:
            missing = [
                tid for tid in spec.env_ref.task_ids if tid not in available_tasks
            ]
            if missing:
                raise V1RunError(
                    404,
                    "task_not_found",
                    f"task not found in env: {', '.join(missing)}",
                )
            selected_task_id = spec.env_ref.task_ids[0]
        else:
            if not available_tasks:
                raise V1RunError(400, "env_has_no_tasks", "env has no tasks to run")
            selected_task_id = sorted(available_tasks)[0]

    from .run_service import (
        NormalizedRunRequest,
        RunServiceError,
        _dispatch_all,
        _dispatch_serial,
        create_run_plan,
    )

    agent = spec.target.agent
    repeats = max(1, int(spec.budget.repeats or 1))
    model = spec.target.model.strip() if spec.target.model else None
    timeout_override = spec.budget.timeout_seconds
    assets = [asset.model_dump(mode="json") for asset in spec.assets]
    if repeats > 1:
        service_request = NormalizedRunRequest(
            env_name=spec.env_ref.name,
            task_id=selected_task_id,
            prompt=adhoc_prompt or None,
            timeout_seconds=timeout_override,
            timeout_seconds_explicit=timeout_override is not None,
            agents=[agent],
            compare_mode="multi-model",
            model=model,
            models=[model] * repeats if model else None,
            blade_model=model if agent == "blade-agent" else None,
            assets=assets,
        )
    else:
        service_request = NormalizedRunRequest(
            env_name=spec.env_ref.name,
            task_id=selected_task_id,
            prompt=adhoc_prompt or None,
            timeout_seconds=timeout_override,
            timeout_seconds_explicit=timeout_override is not None,
            agents=[agent],
            compare_mode="multi-agent",
            model=model,
            blade_model=model if agent == "blade-agent" else None,
            assets=assets,
        )

    settings = getattr(request.app.state, "settings", None) or state.settings
    try:
        created = await create_run_plan(
            service_request,
            settings=settings,
            explicit_run_id=spec.run_id,
        )
    except RunServiceError as exc:
        raise V1RunError(
            exc.status_code,
            exc.code or "run_create_failed",
            exc.detail,
        ) from exc

    if created.dispatch_jobs:
        dispatcher = (
            _dispatch_serial if created.execution == "serial" else _dispatch_all
        )
        background_tasks.add_task(dispatcher, created.run_id, created.dispatch_jobs)

    return {
        "run_id": created.run_id,
        "attempt_ids": [str(a.get("attempt_id") or a.get("id")) for a in created.attempts],
        "status": "running",
    }


def _create_run_sync(
    spec: RunSpec,
    *,
    db_path: Path,
    data_path: Path,
    envs_root: Path | None,
) -> dict[str, Any]:
    agent = spec.target.agent
    if agent == "fake":
        return _create_fake_run(
            spec,
            db_path=db_path,
            data_path=data_path,
            envs_root=envs_root,
        )
    from .run_dispatch import KNOWN_AGENTS

    if agent not in KNOWN_AGENTS:
        raise V1RunError(
            400,
            "unknown_agent",
            f"unknown agent: {agent!r}, known: {KNOWN_AGENTS}",
        )
    raise V1RunError(
        501,
        "agent_not_supported",
        (
            f"agent {agent!r} is not wired to sync fake intake; "
            "use async create_v1_run with initialized runtime_state"
        ),
    )


def build_router(
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
    envs_path: Path | None = None,
) -> APIRouter:
    router = APIRouter(tags=["runs"])

    @router.get("/v1/runs")
    async def list_v1_runs(
        request: Request, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        resolved_db, _resolved_data = _resolve_paths(request, data_path, db_path)
        clamped_limit = max(1, min(limit, 500))
        clamped_offset = max(0, offset)
        return await asyncio.to_thread(
            _list_v1_runs_sync,
            resolved_db,
            limit=clamped_limit,
            offset=clamped_offset,
        )

    @router.get("/v1/runs/{run_id}")
    async def get_v1_run(run_id: str, request: Request) -> dict[str, Any]:
        resolved_db, _resolved_data = _resolve_paths(request, data_path, db_path)
        run = await asyncio.to_thread(_get_v1_run_sync, resolved_db, run_id)
        if run is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "run_not_found", "message": f"run not found: {run_id}"},
            )
        return run

    @router.post("/v1/runs/{run_id}/stop")
    async def stop_v1_run(run_id: str, request: Request) -> dict[str, Any]:
        resolved_db, _resolved_data = _resolve_paths(request, data_path, db_path)
        if not await asyncio.to_thread(_run_exists_in_db, resolved_db, run_id):
            raise HTTPException(
                status_code=404,
                detail={"code": "run_not_found", "message": f"run not found: {run_id}"},
            )
        from .convergence import (
            cancel_attempts_for_runs,
            cancel_dispatch_tasks,
            kill_orphaned_agent_processes,
        )
        from .scoring_queue import cancel_scoring_for_runs

        cancelled_tasks = 0
        try:
            cancelled_tasks = cancel_dispatch_tasks([run_id])
        except RuntimeError:
            cancelled_tasks = 0
        killed_orphans = 0
        try:
            killed_orphans = await asyncio.to_thread(
                kill_orphaned_agent_processes, resolved_db, [run_id]
            )
        except RuntimeError:
            killed_orphans = 0
        cancelled_scoring = 0
        try:
            cancelled_scoring = cancel_scoring_for_runs([run_id])
        except Exception:  # noqa: BLE001
            cancelled_scoring = 0
        converged = await asyncio.to_thread(
            cancel_attempts_for_runs, resolved_db, [run_id]
        )
        return {
            "run_id": run_id,
            "stopped": cancelled_tasks,
            "cancelled_scoring_jobs": cancelled_scoring,
            "killed_orphan_processes": killed_orphans,
            "converged_attempts": converged,
        }

    @router.post("/v1/runs", status_code=201)
    async def create_v1_run(
        spec: RunSpec,
        background_tasks: BackgroundTasks,
        request: Request,
    ) -> dict[str, Any]:
        resolved_db, resolved_data = _resolve_paths(request, data_path, db_path)
        envs_root = _resolve_envs_root(request, envs_path, resolved_data)
        try:
            if spec.target.agent == "fake":
                return await asyncio.to_thread(
                    _create_fake_run,
                    spec,
                    db_path=resolved_db,
                    data_path=resolved_data,
                    envs_root=envs_root,
                )
            from .run_dispatch import KNOWN_AGENTS

            if spec.target.agent not in KNOWN_AGENTS:
                raise V1RunError(
                    400,
                    "unknown_agent",
                    f"unknown agent: {spec.target.agent!r}, known: {KNOWN_AGENTS}",
                )
            return await _create_real_run(
                spec,
                request=request,
                background_tasks=background_tasks,
                db_path=resolved_db,
            )
        except V1RunError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    return router


def register_routes(
    app: FastAPI,
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
    envs_path: Path | None = None,
) -> None:
    app.include_router(
        build_router(data_path=data_path, db_path=db_path, envs_path=envs_path),
        prefix="/api",
    )


__all__ = [
    "ADHOC_ENV_NAME",
    "V1RunError",
    "build_adhoc_env",
    "build_router",
    "register_routes",
]
