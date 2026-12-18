"""Regression tests for Blade workspace artifact recovery."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from backend.adapters.base import AdapterRunInput
from backend.adapters.blade.artifacts import recover_workspace_artifacts


@dataclass
class _Entry:
    name: str
    path: str
    is_dir: bool = False


class _AbsPathBladeClient:
    """Simulates blade-agent-kit 2702+ returning sandbox absolute paths."""

    def __init__(self, session_id: str) -> None:
        self.root = f"/root/智能助手工作空间/{session_id}"
        self.downloaded_remote_paths: list[str] = []

    async def list_dir(self, session_id: str, dir_path: str) -> list[_Entry]:
        if dir_path == ".":
            return [
                _Entry(name="deck.pptx", path=f"{self.root}/deck.pptx", is_dir=False),
                _Entry(name="work", path=f"{self.root}/work", is_dir=True),
            ]
        if dir_path == f"{self.root}/work":
            return [
                _Entry(
                    name="build_deck.py",
                    path=f"{self.root}/work/build_deck.py",
                    is_dir=False,
                ),
            ]
        return []

    async def download_file(self, session_id: str, remote_path: str) -> bytes:
        self.downloaded_remote_paths.append(remote_path)
        if remote_path.endswith("deck.pptx"):
            return b"PK\x03\x04fake-pptx"
        if remote_path.endswith("build_deck.py"):
            return b"print('ok')\n"
        raise FileNotFoundError(remote_path)


@pytest.mark.asyncio
async def test_recover_workspace_artifacts_handles_absolute_sandbox_paths(
    tmp_path: Path,
) -> None:
    session_id = "2026-1218-0814-9651c2ad"
    attempt_dir = tmp_path / "att_abs"
    attempt_dir.mkdir()
    client = _AbsPathBladeClient(session_id)
    task = AdapterRunInput(
        attempt_id="att_abs",
        task_id="task_1",
        task_prompt="build a deck",
        task_context={},
        timeout_seconds=120,
        env_name="ppt-from-zero-10-slide",
        env_skill_id="octagon/ppt-from-zero-10-slide",
        env_token="tok",
        env_base_url="http://127.0.0.1:8100",
    )

    result = await recover_workspace_artifacts(client, session_id, attempt_dir, task)

    assert result["errors"] == []
    assert sorted(result["downloaded"]) == ["deck.pptx", "work/build_deck.py"]
    ws = attempt_dir / "skill_workspace"
    assert (ws / "deck.pptx").read_bytes() == b"PK\x03\x04fake-pptx"
    assert (ws / "work" / "build_deck.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert f"/root/智能助手工作空间/{session_id}/deck.pptx" in client.downloaded_remote_paths
