"""Monorepo 跨包架构边界守护测试。

确保根目录并列的独立上层服务（release-gate / skill-studio）
严禁直接 import 主内核 kernel/backend.* 内部实现，只能通过 HTTP v1 契约交互。
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ISOLATED_PACKAGES = (
    REPO_ROOT / "release-gate" / "release_gate",
    REPO_ROOT / "skill-studio" / "skill_studio",
    REPO_ROOT / "app-audit" / "app_audit",
)


def _iter_imports(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def test_monorepo_packages_exist() -> None:
    for svc_dir in (
        REPO_ROOT / "kernel",
        REPO_ROOT / "release-gate",
        REPO_ROOT / "skill-studio",
        REPO_ROOT / "evals",
        REPO_ROOT / "app-audit",
    ):
        assert svc_dir.is_dir(), f"missing monorepo service dir: {svc_dir}"
    assert not (REPO_ROOT / "packages").exists(), (
        "legacy packages/ wrapper directory should not exist; services must live at repo root"
    )


def test_isolated_packages_do_not_import_backend() -> None:
    violations: list[str] = []
    for root in ISOLATED_PACKAGES:
        assert root.is_dir(), f"missing isolated package source dir: {root}"
        for py_file in sorted(root.rglob("*.py")):
            for mod in _iter_imports(py_file):
                if mod == "backend" or mod.startswith("backend."):
                    rel = py_file.relative_to(REPO_ROOT)
                    violations.append(f"{rel}: forbidden import '{mod}'")
    assert not violations, "Monorepo boundary violations:\n" + "\n".join(violations)
