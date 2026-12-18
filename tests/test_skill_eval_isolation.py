"""T1.3: Skill Eval independent SQLite isolation and architecture boundary tests."""

from __future__ import annotations

import ast
import io
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from backend.config import (
    OctagonSection,
    Settings,
    load_settings,
    resolve_skill_eval_db_path,
)
from backend.skill_eval.api import register_routes as register_asset_routes
from backend.skill_eval.bridge import (
    list_bridge_snapshots,
    resolve_skill_snapshots,
)
from backend.skill_eval.run_api import register_routes as register_run_routes
from backend.skill_eval.runs import RunService
from backend.skill_eval.storage import resolve_skill_eval_db_path as storage_resolve


def _zip_skill(
    name: str = "isolated-skill",
    version: str = "0.1.0",
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "SKILL.md",
            f"---\nname: {name}\nmetadata:\n  version: {version}\n---\nDo the work.\n",
        )
        zf.writestr("scripts/run.py", "print('hello')\n")
    return buf.getvalue()


class _FakeCatalog:
    async def discover(self) -> dict[str, Any]:
        return {"models": [{"id": "fixture/model", "label": "Fixture Model"}]}


def _seed_skill(service: RunService) -> dict[str, Any]:
    imported = service.import_package(
        "isolated-skill.zip", _zip_skill("isolated-skill", "0.1.0")
    )
    committed = service.commit_import(imported["id"], "isolated-skill", "0.1.0")
    return {
        "skill": committed["skill"],
        "snapshot": committed["snapshot"],
        "release": committed["release"],
        "draft": committed["draft"],
    }


# ---------------------------------------------------------------------------
# 1. Path resolution and config compatibility
# ---------------------------------------------------------------------------


def test_resolve_skill_eval_db_path_defaults_legacy_and_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OCTAGON_SKILL_EVAL_DB_PATH", raising=False)
    data_path = tmp_path / "data"
    data_path.mkdir()
    cfg = Settings(octagon=OctagonSection(data_path=data_path))

    # New deployment (no legacy octagon.db): independent file by default.
    assert cfg.skill_eval.db_path is None
    assert resolve_skill_eval_db_path(cfg) == data_path / "skill_eval.db"
    assert storage_resolve is resolve_skill_eval_db_path

    # Legacy single-DB deployment: keep reading/writing octagon.db smoothly.
    legacy = data_path / "octagon.db"
    legacy.write_bytes(b"")
    assert resolve_skill_eval_db_path(cfg) == legacy

    # Once the isolated DB exists, it wins over the legacy shared DB.
    isolated = data_path / "skill_eval.db"
    isolated.write_bytes(b"")
    assert resolve_skill_eval_db_path(cfg) == isolated

    # Explicit compatibility option can still point back to octagon.db.
    cfg.skill_eval.db_path = str(legacy)
    assert resolve_skill_eval_db_path(cfg) == legacy


def test_skill_eval_db_path_env_override_and_yaml_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_path = tmp_path / "data"
    data_path.mkdir()
    config_file = tmp_path / "octagon.yaml"
    config_file.write_text(
        f"octagon:\n  data_path: {data_path}\n"
        "skill_eval:\n  db_path: /configured/in-yaml.db\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("OCTAGON_SKILL_EVAL_DB_PATH", raising=False)
    from_yaml = load_settings(config_file)
    assert from_yaml.skill_eval.db_path == "/configured/in-yaml.db"
    assert resolve_skill_eval_db_path(from_yaml) == Path("/configured/in-yaml.db")

    env_path = tmp_path / "env-skill-eval.db"
    monkeypatch.setenv("OCTAGON_SKILL_EVAL_DB_PATH", str(env_path))
    from_env = load_settings(config_file)
    assert from_env.skill_eval.db_path == str(env_path)
    assert resolve_skill_eval_db_path(from_env) == env_path


# ---------------------------------------------------------------------------
# 2. Independent SQLite isolation: no lock contention with core octagon.db
# ---------------------------------------------------------------------------


def test_isolated_skill_eval_writes_do_not_compete_with_octagon_db_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OCTAGON_SKILL_EVAL_DB_PATH", raising=False)
    data_path = tmp_path / "data"
    data_path.mkdir()
    main_db = data_path / "octagon.db"

    # Main Octagon DB with an active exclusive writer lock.
    lock_conn = sqlite3.connect(main_db, timeout=0.1)
    lock_conn.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, title TEXT)")
    lock_conn.execute("INSERT INTO runs(id, title) VALUES ('main-run', 'untouched')")
    lock_conn.commit()
    lock_conn.execute("BEGIN IMMEDIATE")
    lock_conn.execute("INSERT INTO runs(id, title) VALUES ('locked-run', 'pending')")

    cfg = Settings(
        octagon=OctagonSection(data_path=data_path),
        skill_eval={"enabled": True, "db_path": str(data_path / "skill_eval.db")},
    )
    skill_db = resolve_skill_eval_db_path(cfg)
    assert skill_db == data_path / "skill_eval.db"

    try:
        service = RunService(skill_db, data_path, settings=cfg)
        service.repo.initialize()
        started = time.monotonic()
        seeded = _seed_skill(service)
        draft = seeded["draft"]
        updated = service.patch_draft(
            draft["id"],
            draft["revision"],
            [{"op": "write", "path": "scripts/extra.py", "text": "print('extra')\n"}],
        )
        snapshot = service.snapshot_draft(
            updated["id"], updated["revision"], []
        )
        elapsed = time.monotonic() - started
        # If Skill Eval accidentally used octagon.db, BEGIN IMMEDIATE would block
        # against the held lock (Repository busy_timeout is 30s).
        assert elapsed < 5.0
    finally:
        lock_conn.rollback()
        lock_conn.close()

    # Isolated DB owns all Skill Eval tables and seeded rows.
    with sqlite3.connect(skill_db) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "skill_eval_skills" in tables
        assert "skill_eval_versions" in tables
        assert "skill_eval_runs" in tables
        assert (
            conn.execute("SELECT count(*) FROM skill_eval_versions").fetchone()[0]
            == 2
        )

    # Main DB was never touched by Skill Eval schema or data.
    with sqlite3.connect(main_db) as conn:
        main_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert not any(name.startswith("skill_eval_") for name in main_tables)
        rows = conn.execute("SELECT id, title FROM runs ORDER BY id").fetchall()
        assert rows == [("main-run", "untouched")]

    # Bridge reads the isolated DB via path, Settings, and SkillEvalSection.
    by_path = list_bridge_snapshots(skill_db)
    by_cfg = list_bridge_snapshots(cfg)
    by_settings = list_bridge_snapshots(settings=cfg)
    assert [item["snapshot_id"] for item in by_path] == [
        item["snapshot_id"] for item in by_cfg
    ] == [item["snapshot_id"] for item in by_settings]
    ids = {item["snapshot_id"] for item in by_path}
    assert seeded["snapshot"]["id"] in ids
    assert snapshot["id"] in ids

    resolved = resolve_skill_snapshots(cfg, [seeded["snapshot"]["id"]])
    assert resolved[0]["snapshot_id"] == seeded["snapshot"]["id"]


async def test_bridge_http_reads_snapshots_and_telemetry_from_isolated_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OCTAGON_SKILL_EVAL_DB_PATH", raising=False)
    data_path = tmp_path / "data"
    data_path.mkdir()
    skill_db = data_path / "skill_eval.db"
    cfg = Settings(
        octagon=OctagonSection(data_path=data_path),
        skill_eval={"enabled": True, "db_path": str(skill_db)},
    )
    service = RunService(resolve_skill_eval_db_path(cfg), data_path, settings=cfg)
    service.repo.initialize()
    seeded = _seed_skill(service)
    experiment = service.create_experiment(
        seeded["skill"]["id"], "isolated-telemetry"
    )
    created = service.create_run(
        {
            "experiment_id": experiment["id"],
            "snapshot_id": seeded["snapshot"]["id"],
            "release_id": seeded["release"]["id"],
            "model": {"id": "fixture/model"},
            "prompt": "Run the skill",
        },
        idempotency_key="isolated-run-1",
        allowed_models=["fixture/model"],
    )
    run_id = created["run_id"]

    app = FastAPI()
    register_asset_routes(app, service)
    register_run_routes(app, service, _FakeCatalog())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        snapshots = await client.get("/api/skill-eval/bridge/snapshots")
        assert snapshots.status_code == 200, snapshots.text
        items = snapshots.json()["items"]
        assert seeded["snapshot"]["id"] in {
            item["snapshot_id"] for item in items
        }

        telemetry = await client.get(f"/api/skill-eval/runs/{run_id}/telemetry")
        assert telemetry.status_code == 200, telemetry.text
        body = telemetry.json()
        assert body["run_id"] == run_id
        assert body["snapshot_id"] == seeded["snapshot"]["id"]


# ---------------------------------------------------------------------------
# 3. AST architecture boundary guard
# ---------------------------------------------------------------------------

_FORBIDDEN_MODULES = (
    "backend.runner",
    "backend.scoring_queue",
    "backend.rubric_evolution",
    "backend.experiments",
)


def _is_forbidden(module: str) -> bool:
    return any(
        module == forbidden or module.startswith(forbidden + ".")
        for forbidden in _FORBIDDEN_MODULES
    )


def _module_targets_for_file(path: Path, skill_eval_dir: Path) -> tuple[str, str]:
    relative = path.relative_to(skill_eval_dir).with_suffix("")
    parts = ["backend", skill_eval_dir.name, *relative.parts]
    is_package_init = bool(parts) and parts[-1] == "__init__"
    if is_package_init:
        parts = parts[:-1]
    module = ".".join(parts)
    package = module if is_package_init else ".".join(parts[:-1])
    return module, package


def _collect_forbidden_imports(path: Path, skill_eval_dir: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    _, package = _module_targets_for_file(path, skill_eval_dir)
    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden(alias.name):
                    violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                package_parts = package.split(".")
                drop = node.level - 1
                if drop > len(package_parts):
                    continue
                base_parts = package_parts[: len(package_parts) - drop]
                module = ".".join(base_parts)
                if node.module:
                    module = f"{module}.{node.module}" if module else node.module
            else:
                module = node.module or ""
            if not module:
                continue
            if _is_forbidden(module):
                violations.append(f"{path.name}:{node.lineno}: from {module}")
            for alias in node.names:
                if alias.name == "*":
                    continue
                target = f"{module}.{alias.name}" if module else alias.name
                if _is_forbidden(target):
                    violations.append(
                        f"{path.name}:{node.lineno}: from {module} import {alias.name}"
                    )
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            if name in {"import_module", "__import__"}:
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if _is_forbidden(arg.value):
                            violations.append(
                                f"{path.name}:{node.lineno}: dynamic import {arg.value}"
                            )
    return violations


def test_skill_eval_architecture_boundary_no_core_orchestration_imports() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    skill_eval_dir = repo_root / "backend" / "skill_eval"
    files = sorted(skill_eval_dir.rglob("*.py"))
    assert len(files) >= 20

    violations: list[str] = []
    for path in files:
        violations.extend(_collect_forbidden_imports(path, skill_eval_dir))

    assert violations == [], (
        "backend/skill_eval must stay free of direct imports from "
        "backend.runner / backend.scoring_queue / backend.rubric_evolution / "
        "backend.experiments:\n" + "\n".join(violations)
    )
