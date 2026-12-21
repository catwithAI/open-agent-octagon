"""Lightweight virtual environment for ad-hoc prompt runs.

``POST /api/v1/runs`` may target ``env_ref.name == "__adhoc__"`` together with
``metadata["adhoc_prompt"]``.  Such requests execute a prompt directly instead
of replaying a benchmark task, so there is no pre-existing env directory on
disk.  This module materializes a minimal in-memory env object that satisfies
the attribute surface consumed by :mod:`backend.run_service`,
:mod:`backend.run_dispatch`, :mod:`backend.scoring_queue`,
:mod:`backend.verdict` and the Blade adapter wiring.

The virtual env intentionally has:

* no tasks (the prompt itself is the ad-hoc task),
* no scorer (``scorer_module = None`` / ``has_scorer = False``) so scoring
  degrades to the documented "env missing scorer" path instead of crashing,
* no skill / solution id, so the Blade session is created without a primary
  skill or solution — only ``RunSpec.assets`` snapshots are mounted,
* a non-web-chat surface so ``memory_enabled=False`` keeps repeated ad-hoc
  attempts isolated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ADHOC_ENV_NAME = "__adhoc__"
ADHOC_ENV_DIRNAME = "_adhoc_env"
ADHOC_PASS_THRESHOLD = 60


@dataclass
class AdhocEnv:
    """Minimal stand-in for :class:`backend.env_loader.LoadedEnv`."""

    name: str = ADHOC_ENV_NAME
    env_dir: Path = field(default_factory=Path)
    skill_id: str = ""
    primary_skill_id: str | None = None
    effective_primary_skill_id: str | None = None
    solution_id: str | None = None
    biz_role_id: str | None = None
    surface: str | None = None
    tasks: list[Any] = field(default_factory=list)
    tasks_by_id: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(
        default_factory=lambda: {
            "name": ADHOC_ENV_NAME,
            "version": "v1",
            "pass_threshold": ADHOC_PASS_THRESHOLD,
        }
    )
    has_scorer: bool = False
    # Consumed by run_dispatch._resolve_scorer / scoring_queue: None means the
    # env has no scorer.py and scoring fails closed as scorer_unavailable
    # instead of raising on a missing attribute.
    scorer_module: Any = None
    tools: dict[str, Any] = field(default_factory=dict)
    load_error: Any = None
    prerequisite_warnings: list[str] = field(default_factory=list)
    isolated: bool = False


def build_adhoc_env(data_path: Path) -> AdhocEnv:
    """Return the virtual ``__adhoc__`` env rooted at ``data_path``.

    ``env_dir`` is created on demand: verdict/env-dir resolution looks it up on
    disk, and an existing empty directory simply means "no probes/no scorer"
    rather than an unknown env.
    """
    env_dir = Path(data_path) / ADHOC_ENV_DIRNAME
    env_dir.mkdir(parents=True, exist_ok=True)
    return AdhocEnv(env_dir=env_dir)


__all__ = [
    "ADHOC_ENV_DIRNAME",
    "ADHOC_ENV_NAME",
    "ADHOC_PASS_THRESHOLD",
    "AdhocEnv",
    "build_adhoc_env",
]