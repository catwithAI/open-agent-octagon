"""Guardrails for detaching frozen rubric_evolution runtime hooks (T1.4).

The `backend/rubric_evolution/` package is frozen by audit decision D1 and its
runtime hooks were removed from the execution/scoring/startup paths. Legacy
configuration keys and historical SQLite tables must remain readable so old
deployments and databases keep working.
"""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest
import yaml

from backend.config import OctagonSection, Settings
from backend.db import _init_db_sync

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
DETACHED_MODULES = ("runner.py", "scoring_queue.py", "main.py")

LEGACY_RUBRIC_EVOLUTION_FIELDS = {
    "rubric_evolution_enabled": True,
    "rubric_evolution_scan_interval_seconds": 45,
    "rubric_evolution_environment_threshold": 3,
    "rubric_evolution_cross_environment_threshold": 30,
    "rubric_evolution_process_threshold": 4,
    "rubric_evolution_association_threshold": 40,
    "rubric_evolution_overlap_ratio": 0.4,
}

HISTORICAL_RUBRIC_EVOLUTION_TABLES = {
    "rubric_versions",
    "active_rubrics",
    "rubric_score_revisions",
    "rubric_judge_records",
    "rubric_evolution_batch_members",
    "evolution_contract_versions",
    "evolution_active_contracts",
    "process_judge_records",
    "process_evolution_batch_members",
    "association_cases",
    "association_evolution_batch_members",
    "association_hypotheses",
}


def _rubric_evolution_references(source: str) -> list[str]:
    """Return source locations that reference `rubric_evolution` in the AST."""
    tree = ast.parse(source)
    references: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "rubric_evolution" in alias.name:
                    references.append(f"{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            imported = ", ".join(alias.name for alias in node.names)
            if "rubric_evolution" in module or any(
                "rubric_evolution" in alias.name for alias in node.names
            ):
                references.append(
                    f"{node.lineno}: from {module} import {imported}"
                )
        elif isinstance(node, ast.Name) and "rubric_evolution" in node.id:
            references.append(f"{node.lineno}: name {node.id}")
        elif isinstance(node, ast.Attribute) and "rubric_evolution" in node.attr:
            references.append(f"{node.lineno}: attribute {node.attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "rubric_evolution" in node.value:
                references.append(f"{node.lineno}: string {node.value!r}")
    return references


@pytest.mark.parametrize("filename", DETACHED_MODULES)
def test_runtime_module_has_no_rubric_evolution_references(filename: str) -> None:
    path = BACKEND_DIR / filename
    references = _rubric_evolution_references(path.read_text(encoding="utf-8"))
    assert references == [], (
        f"{path.relative_to(BACKEND_DIR.parent)} still references "
        f"rubric_evolution: {references}"
    )


def test_legacy_octagon_yaml_rubric_evolution_fields_still_parse(
    tmp_path: Path,
) -> None:
    legacy = {
        "octagon": {
            "data_path": str(tmp_path / "data"),
            **LEGACY_RUBRIC_EVOLUTION_FIELDS,
        }
    }
    yaml_path = tmp_path / "octagon.yaml"
    yaml_path.write_text(yaml.safe_dump(legacy), encoding="utf-8")

    loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    settings = Settings.model_validate(loaded)

    dumped = settings.octagon.model_dump()
    for key, expected in LEGACY_RUBRIC_EVOLUTION_FIELDS.items():
        assert key in OctagonSection.model_fields
        assert OctagonSection.model_fields[key].deprecated
        assert dumped[key] == expected


def test_historical_rubric_evolution_tables_remain_in_schema(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "octagon.db"
    _init_db_sync(db_path)

    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        runs_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        attempts_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(attempts)").fetchall()
        }
    finally:
        conn.close()

    assert HISTORICAL_RUBRIC_EVOLUTION_TABLES <= tables
    assert "rubric_version" in runs_columns
    assert "rubric_version" in attempts_columns
