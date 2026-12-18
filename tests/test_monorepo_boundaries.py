"""Monorepo 跨包架构边界守护测试。

确保 packages/ 下的独立上层消费包（release-gate / skill-studio）
严禁直接 import 主仓 backend.* 内部实现，只能通过 HTTP v1 契约交互。
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ISOLATED_PACKAGES = (
    REPO_ROOT / "packages" / "release-gate" / "release_gate",
    REPO_ROOT / "packages" / "skill-studio" / "skill_studio",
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
    for pkg_dir in (
        REPO_ROOT / "packages" / "release-gate",
        REPO_ROOT / "packages" / "skill-studio",
        REPO_ROOT / "packages" / "octagon-go",
        REPO_ROOT / "packages" / "evals",
    ):
        assert pkg_dir.is_dir(), f"missing monorepo package: {pkg_dir}"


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
