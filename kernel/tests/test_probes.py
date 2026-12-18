"""T1.2 Probe 探针认证框架测试。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from backend.probes import (
    ProbeManifestError,
    ProbeSpec,
    load_manifest,
    verify_env_probes,
)

KERNEL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
ENVS_DIR = REPO_ROOT / "envs"
CLI_SCRIPT = KERNEL_ROOT / "scripts" / "verify_probes.py"


def test_builtin_example_coding_probes_all_green() -> None:
    report = verify_env_probes(ENVS_DIR / "example-coding")

    assert report.ok is True
    assert len(report.probes) == 3
    assert sum(1 for p in report.probes if p.expected_pass) == 1
    assert sum(1 for p in report.probes if not p.expected_pass) == 2

    good = next(p for p in report.probes if p.id == "good_answer")
    assert good.actual_passed is True
    assert good.actual_failed_dims == []
    assert good.score_total == 100

    for bad_id in ("wrong_answer", "missing_answer"):
        bad = next(p for p in report.probes if p.id == bad_id)
        assert bad.ok is True
        assert bad.actual_passed is False
        assert "answer_correctness" in bad.actual_failed_dims

    cert = report.dimensions["answer_correctness"]
    assert cert.probe_certified is True
    assert cert.positive_probes == 1
    assert cert.matched_negative_probes == 2


def test_builtin_example_tool_use_probes_all_green() -> None:
    report = verify_env_probes(ENVS_DIR / "example-tool-use")

    assert report.ok is True
    assert len(report.probes) == 3
    assert sum(1 for p in report.probes if p.expected_pass) == 1
    assert sum(1 for p in report.probes if not p.expected_pass) == 2

    good = next(p for p in report.probes if p.id == "good_three_notes")
    assert good.actual_passed is True
    assert good.score_total == 100

    two = next(p for p in report.probes if p.id == "two_notes")
    assert two.ok is True
    assert two.actual_passed is False
    assert two.actual_failed_dims == ["task_completion"]
    assert two.scores[0]["value"] == 66

    none = next(p for p in report.probes if p.id == "no_notes")
    assert none.ok is True
    assert none.actual_passed is False
    assert none.scores[0]["value"] == 0

    cert = report.dimensions["task_completion"]
    assert cert.probe_certified is True
    assert cert.matched_negative_probes == 2


def test_report_is_json_serializable_and_deterministic() -> None:
    first = verify_env_probes(ENVS_DIR / "example-coding").to_dict()
    second = verify_env_probes(ENVS_DIR / "example-coding").to_dict()
    encoded = json.dumps(first, ensure_ascii=False)
    decoded = json.loads(encoded)

    assert decoded["env_name"] == "example-coding"
    assert decoded["ok"] is True
    assert decoded["dimensions"]["answer_correctness"]["probe_certified"] is True
    assert [p["id"] for p in decoded["probes"]] == [
        p["id"] for p in second["probes"]
    ]
    assert [p["actual_passed"] for p in decoded["probes"]] == [
        p["actual_passed"] for p in second["probes"]
    ]


def test_probe_spec_fields() -> None:
    spec = ProbeSpec(
        id="demo",
        expected_pass=False,
        expected_failed_dims=["d1"],
        workspace_dir=Path("envs/example-coding/probes/bad_missing_answer"),
        description="demo",
    )
    assert spec.id == "demo"
    assert spec.expected_pass is False
    assert spec.expected_failed_dims == ["d1"]
    assert spec.description == "demo"


def test_manifest_validation_rejects_bad_shape(tmp_path: Path) -> None:
    probes_dir = tmp_path / "probes"
    probes_dir.mkdir()
    (probes_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "probes": [
                    {
                        "id": "bad",
                        "expected_pass": False,
                        "expected_failed_dims": [],
                        "workspace_dir": "sample",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ProbeManifestError, match="expected_failed_dims"):
        load_manifest(probes_dir)


def test_cli_success_on_repo_envs() -> None:
    proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "--envs-path", str(ENVS_DIR)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["schema_version"] == "octagon-probe-report-v1"
    assert payload["ok"] is True
    assert payload["summary"]["envs"] == 2
    assert payload["summary"]["probes"] == 6
    assert payload["summary"]["probes_failed"] == 0
    assert payload["failures"] == []
    assert {r["env_name"] for r in payload["reports"]} == {
        "example-coding",
        "example-tool-use",
    }


def _make_cli_env(tmp_path: Path, *, bad_expectation: bool) -> Path:
    env_dir = tmp_path / "demo"
    (env_dir / "tasks").mkdir(parents=True)
    (env_dir / "probes" / "good" / "workspace").mkdir(parents=True)
    (env_dir / "probes" / "bad" / "workspace").mkdir(parents=True)
    (env_dir / "meta.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "demo",
                "pass_threshold": 100,
                "dimensions": [{"name": "exact", "weight": 100}],
            }
        ),
        encoding="utf-8",
    )
    (env_dir / "tasks" / "t1.json").write_text(
        json.dumps({"id": "t1", "prompt": "write ok"}),
        encoding="utf-8",
    )
    (env_dir / "scorer.py").write_text(
        "from pathlib import Path\n"
        "def score(*, attempt_id, task, env_db=None, **_kwargs):\n"
        "    base = Path(env_db).parent if env_db else Path('.')\n"
        "    text = (base / 'skill_workspace' / 'out.txt').read_text().strip()\n"
        "    ok = text == 'ok'\n"
        "    return [{'dimension': 'exact', 'value': 100 if ok else 0, 'detail': text}]\n",
        encoding="utf-8",
    )
    (env_dir / "probes" / "good" / "workspace" / "out.txt").write_text(
        "ok\n", encoding="utf-8"
    )
    (env_dir / "probes" / "bad" / "workspace" / "out.txt").write_text(
        "nope\n", encoding="utf-8"
    )
    manifest = {
        "env": "demo",
        "task_id": "t1",
        "probes": [
            {
                "id": "good",
                "expected_pass": True,
                "expected_failed_dims": [],
                "workspace_dir": "good",
                "description": "good",
            },
            {
                "id": "bad",
                "expected_pass": False,
                "expected_failed_dims": ["wrong_dim" if bad_expectation else "exact"],
                "workspace_dir": "bad",
                "description": "bad",
            },
        ],
    }
    (env_dir / "probes" / "manifest.yaml").write_text(
        yaml.safe_dump(manifest), encoding="utf-8"
    )
    return env_dir


def test_cli_failure_exit_1_and_prints_details(tmp_path: Path) -> None:
    _make_cli_env(tmp_path, bad_expectation=True)
    envs_root = tmp_path
    proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--envs-path",
            str(envs_root),
            "--env",
            "demo",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["failures"]
    assert "wrong_dim" in proc.stderr
    assert "Probe verification failed" in proc.stderr


def test_verify_env_probes_reports_uncertified_dimension(tmp_path: Path) -> None:
    env_dir = _make_cli_env(tmp_path, bad_expectation=True)
    report = verify_env_probes(env_dir)
    assert report.ok is False
    assert report.dimensions["exact"].probe_certified is False
    assert report.probes[1].ok is False
