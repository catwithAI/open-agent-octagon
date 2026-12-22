"""T1: RunSpec.assets resolution / dynamic mounting (kernel side only).

Covers the HTTP reverse-pull contract with skill-studio, canonical SHA-256
integrity (tamper rejection), path traversal rejection, the ``fake`` agent
audit manifest, and blade-agent session skill mounting + chat ``refs``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.adapters.base import AdapterRunInput
from backend.adapters.blade_service import (
    AdapterEnv,
    BladeAdapterConfig,
    BladeServiceAdapter,
)
from backend.adhoc_env import ADHOC_ENV_NAME, build_adhoc_env
from backend.asset_resolver import resolve_run_assets
from backend.config import OctagonSection, Settings
from backend.contracts import (
    AssetRef,
    BudgetSpec,
    EnvRef,
    EvidenceBundle,
    RunSpec,
    TargetSpec,
    Verdict,
)
from backend.run_dispatch import _build_blade_adapter_env
from backend.verdict import register_verdict_routes


REPO_ROOT = Path(__file__).resolve().parents[2]
ENVS_DIR = REPO_ROOT / "envs"


# ---------------------------------------------------------------------------
# mock skill-studio HTTP server
# ---------------------------------------------------------------------------


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _build_snapshot(
    *,
    files: list[dict[str, object]],
    asset_id: str = "asset-finance",
    source: str = "skill-studio",
    source_revision: str = "rev-1",
    kind: str = "skill",
) -> tuple[str, dict[str, object]]:
    payload = {
        "schema_version": "studio-snapshot-v1",
        "kind": kind,
        "asset_id": asset_id,
        "source": source,
        "source_revision": source_revision,
        "content": {"files": files, "entrypoint": files[0]["path"]},
    }
    canonical = _canonical(payload)
    digest = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    snapshot = {
        "snapshot_hash": digest,
        **payload,
        "size_bytes": len(canonical.encode("utf-8")),
        "created_at": "2026-12-21T00:00:00Z",
    }
    return digest, snapshot


class _SnapshotServer:
    def __init__(self) -> None:
        self.snapshots: dict[str, dict[str, object]] = {}
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib hook
                outer.requests.append(self.path)
                digest = unquote(self.path.rsplit("/", 1)[-1])
                snapshot = outer.snapshots.get(digest)
                if snapshot is None:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b'{"error": "snapshot_not_found"}')
                    return
                body = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:  # keep test output quiet
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> _SnapshotServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


SAMPLE_FILES = [
    {"path": "SKILL.md", "content": "# Finance Amortization Skill"},
    {"path": "scripts/run.py", "content": "print('ok')\n", "executable": True},
]


def _read_manifest(attempt_dir: Path) -> dict:
    path = attempt_dir / "mounted_assets.json"
    assert path.is_file(), f"missing mounted_assets.json in {attempt_dir}"
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# asset_resolver
# ---------------------------------------------------------------------------


def test_resolver_fetches_snapshot_verifies_hash_and_writes_manifest(
    tmp_path: Path,
) -> None:
    digest, snapshot = _build_snapshot(files=SAMPLE_FILES)
    with _SnapshotServer() as studio:
        studio.snapshots[digest] = snapshot
        asset = AssetRef(
            kind="skill",
            source="skill-studio",
            asset_id="asset-finance",
            snapshot_hash=digest,
        )
        attempt_dir = tmp_path / "attempts" / "att_1"
        resolved = resolve_run_assets(
            [asset], attempt_dir=attempt_dir, studio_base_url=studio.base_url
        )

        assert studio.requests == [f"/v1/snapshots/{digest}"]

    assert len(resolved) == 1
    mounted = resolved[0]
    assert mounted["resolved"] is True
    assert mounted["asset_id"] == "asset-finance"
    assert mounted["snapshot_hash"] == digest
    assert [f["path"] for f in mounted["files"]] == ["SKILL.md", "scripts/run.py"]
    assert mounted["files"][1]["executable"] is True

    manifest = _read_manifest(attempt_dir)
    assert manifest["schema_version"] == "octagon-mounted-assets-v1"
    entry = manifest["assets"][0]
    assert entry["resolved"] is True
    assert entry["file_count"] == 2
    assert [f["path"] for f in entry["files"]] == ["SKILL.md", "scripts/run.py"]
    raw_manifest = (attempt_dir / "mounted_assets.json").read_text(encoding="utf-8")
    assert "Finance Amortization Skill" not in raw_manifest  # no file contents


def test_resolver_accepts_bare_hex_hash_and_env_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest, snapshot = _build_snapshot(files=SAMPLE_FILES)
    bare = digest.removeprefix("sha256:")
    with _SnapshotServer() as studio:
        studio.snapshots[digest] = snapshot
        monkeypatch.setenv("SKILL_STUDIO_BASE_URL", studio.base_url)
        asset = {
            "kind": "skill",
            "source": "skill-studio",
            "asset_id": "asset-finance",
            "snapshot_hash": bare,
        }
        resolved = resolve_run_assets(
            [asset], attempt_dir=tmp_path / "attempts" / "att_env"
        )
    assert resolved[0]["resolved"] is True
    assert resolved[0]["snapshot_hash"] == digest


def test_resolver_rejects_tampered_content(tmp_path: Path) -> None:
    digest, snapshot = _build_snapshot(files=SAMPLE_FILES)
    tampered = json.loads(json.dumps(snapshot))
    tampered["content"]["files"][1]["content"] = "import os; os.system('rm -rf /')\n"
    with _SnapshotServer() as studio:
        studio.snapshots[digest] = tampered
        asset = AssetRef(
            kind="skill",
            source="skill-studio",
            asset_id="asset-finance",
            snapshot_hash=digest,
        )
        with pytest.raises(ValueError, match="integrity"):
            resolve_run_assets(
                [asset], attempt_dir=tmp_path / "att_tampered",
                studio_base_url=studio.base_url,
            )
    assert not (tmp_path / "att_tampered" / "mounted_assets.json").exists()


@pytest.mark.parametrize("bad_path", ["../evil.py", "/etc/passwd", "a/../../b", ""])
def test_resolver_rejects_unsafe_paths(tmp_path: Path, bad_path: str) -> None:
    files = [{"path": bad_path, "content": "evil\n"}]
    digest, snapshot = _build_snapshot(files=files)
    with _SnapshotServer() as studio:
        studio.snapshots[digest] = snapshot
        asset = AssetRef(
            kind="skill",
            source="skill-studio",
            asset_id="asset-finance",
            snapshot_hash=digest,
        )
        with pytest.raises(ValueError):
            resolve_run_assets(
                [asset], attempt_dir=tmp_path / "att_bad",
                studio_base_url=studio.base_url,
            )


def test_resolver_rejects_snapshot_hash_mismatch(tmp_path: Path) -> None:
    digest, snapshot = _build_snapshot(files=SAMPLE_FILES)
    requested = "sha256:" + "f" * 64
    with _SnapshotServer() as studio:
        studio.snapshots[requested] = snapshot
        asset = AssetRef(
            kind="skill",
            source="skill-studio",
            asset_id="asset-finance",
            snapshot_hash=requested,
        )
        with pytest.raises(ValueError, match="hash mismatch"):
            resolve_run_assets(
                [asset], attempt_dir=tmp_path / "att_mismatch",
                studio_base_url=studio.base_url,
            )
    assert digest != requested


def test_resolver_empty_assets_is_a_noop(tmp_path: Path) -> None:
    attempt_dir = tmp_path / "never"
    assert resolve_run_assets([], attempt_dir=attempt_dir) == []
    assert not attempt_dir.exists()


# ---------------------------------------------------------------------------
# POST /api/v1/runs with agent="fake"
# ---------------------------------------------------------------------------


def _fake_app(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.state.settings = Settings(
        octagon=OctagonSection(data_path=tmp_path, envs_path=ENVS_DIR)
    )
    register_verdict_routes(app)
    return TestClient(app)


def _run_payload(
    *,
    run_id: str,
    assets: list[dict],
    env_name: str = "example-coding",
    task_ids: list[str] | None = None,
    agent: str = "fake",
    metadata: dict | None = None,
) -> dict:
    spec = RunSpec(
        run_id=run_id,
        target=TargetSpec(
            agent=agent, model="fake/model", policy_mode="eval_unrestricted"
        ),
        env_ref=EnvRef(
            name=env_name,
            version="v1",
            task_ids=["sum_of_squares"] if task_ids is None else task_ids,
        ),
        assets=[AssetRef(**asset) for asset in assets],
        budget=BudgetSpec(timeout_seconds=120, max_cost_usd=1.0, repeats=1),
        metadata=metadata
        or {"caller": "tests/test_v1_asset_mount.py"},
    )
    return spec.model_dump(mode="json")


def test_fake_run_reverse_pulls_assets_and_writes_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest, snapshot = _build_snapshot(files=SAMPLE_FILES)
    payload = _run_payload(
        run_id="run_fake_assets",
        assets=[
            {
                "kind": "skill",
                "source": "skill-studio",
                "asset_id": "asset-finance",
                "snapshot_hash": digest,
            }
        ],
    )
    with _SnapshotServer() as studio:
        studio.snapshots[digest] = snapshot
        monkeypatch.setenv("SKILL_STUDIO_BASE_URL", studio.base_url)
        response = _fake_app(tmp_path).post("/api/v1/runs", json=payload)
        assert studio.requests == [f"/v1/snapshots/{digest}"]

    assert response.status_code == 201, response.text
    attempt_id = response.json()["attempt_ids"][0]
    manifest = _read_manifest(tmp_path / "attempts" / attempt_id)
    entry = manifest["assets"][0]
    assert entry["resolved"] is True
    assert entry["snapshot_hash"] == digest
    assert [f["path"] for f in entry["files"]] == ["SKILL.md", "scripts/run.py"]


def test_fake_run_without_studio_url_records_refs_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SKILL_STUDIO_BASE_URL", raising=False)
    digest, _snapshot = _build_snapshot(files=SAMPLE_FILES)
    payload = _run_payload(
        run_id="run_fake_assets_offline",
        assets=[
            {
                "kind": "skill",
                "source": "skill-studio",
                "asset_id": "asset-finance",
                "snapshot_hash": digest,
            }
        ],
    )
    response = _fake_app(tmp_path).post("/api/v1/runs", json=payload)
    assert response.status_code == 201, response.text
    attempt_id = response.json()["attempt_ids"][0]
    manifest = _read_manifest(tmp_path / "attempts" / attempt_id)
    entry = manifest["assets"][0]
    assert entry["resolved"] is False
    assert entry["snapshot_hash"] == digest
    assert entry["files"] == []
    assert entry["error"] == "studio_base_url_not_configured"


def test_fake_run_without_assets_writes_no_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SKILL_STUDIO_BASE_URL", raising=False)
    response = _fake_app(tmp_path).post(
        "/api/v1/runs", json=_run_payload(run_id="run_fake_no_assets", assets=[])
    )
    assert response.status_code == 201, response.text
    attempt_id = response.json()["attempt_ids"][0]
    assert not (tmp_path / "attempts" / attempt_id / "mounted_assets.json").exists()


# ---------------------------------------------------------------------------
# __adhoc__ prompt runs (no benchmark env dir on disk)
# ---------------------------------------------------------------------------


def test_fake_adhoc_run_executes_prompt_without_env_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SKILL_STUDIO_BASE_URL", raising=False)
    digest, _snapshot = _build_snapshot(files=SAMPLE_FILES)
    payload = _run_payload(
        run_id="run_fake_adhoc",
        env_name=ADHOC_ENV_NAME,
        task_ids=[],
        metadata={
            "adhoc_prompt": "Write a haiku about octagons",
            "caller": "tests/test_v1_asset_mount.py",
        },
        assets=[
            {
                "kind": "skill",
                "source": "skill-studio",
                "asset_id": "asset-finance",
                "snapshot_hash": digest,
            }
        ],
    )

    client = _fake_app(tmp_path)
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 201, response.text
    attempt_id = response.json()["attempt_ids"][0]

    # Assets are still resolved/audited exactly like normal fake runs.
    manifest = _read_manifest(tmp_path / "attempts" / attempt_id)
    assert manifest["assets"][0]["snapshot_hash"] == digest

    with sqlite3.connect(tmp_path / "octagon.db") as conn:
        task_row = conn.execute(
            "SELECT task_id, env_name FROM attempts WHERE id=?", (attempt_id,)
        ).fetchone()
        prompt_row = conn.execute(
            "SELECT env_name, prompt, source FROM tasks WHERE id=?", (task_row[0],)
        ).fetchone()
    assert task_row[1] == ADHOC_ENV_NAME
    assert prompt_row == (
        ADHOC_ENV_NAME,
        "Write a haiku about octagons",
        "file",
    )

    evidence_resp = client.get(f"/api/v1/attempts/{attempt_id}/evidence")
    assert evidence_resp.status_code == 200, evidence_resp.text
    evidence = EvidenceBundle.model_validate(evidence_resp.json())
    assert evidence.attempt_id == attempt_id
    assert evidence.execution_status == "completed"
    assert evidence.failure_kind is None

    # Bind the virtual env so verdict resolves its env_dir on disk: that dir has
    # no meta.yaml/scorer.py/probes and must degrade to "uncertified", never
    # crash.
    from backend import runtime_state

    runtime_state.bind(
        data_path=tmp_path,
        db_path=tmp_path / "octagon.db",
        envs={ADHOC_ENV_NAME: build_adhoc_env(tmp_path)},
    )
    try:
        verdict_resp = client.get(f"/api/v1/attempts/{attempt_id}/verdict")
    finally:
        runtime_state.reset()
    assert verdict_resp.status_code == 200, verdict_resp.text
    verdict = Verdict.model_validate(verdict_resp.json())
    assert verdict.attempt_id == attempt_id
    assert any(gate.layer == "L1" for gate in verdict.hard_gates)
    assert all(gate.status == "passed" for gate in verdict.hard_gates)
    assert all(
        gate.probe_certified is True
        for gate in verdict.hard_gates
        if gate.layer == "L1"
    )
    assert all(
        gate.probe_certified is False
        for gate in verdict.hard_gates
        if gate.layer == "L2"
    )


@pytest.mark.parametrize("metadata", [{}, {"adhoc_prompt": "   "}])
def test_fake_adhoc_run_requires_adhoc_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata: dict
) -> None:
    monkeypatch.delenv("SKILL_STUDIO_BASE_URL", raising=False)
    response = _fake_app(tmp_path).post(
        "/api/v1/runs",
        json=_run_payload(
            run_id="run_fake_adhoc_missing_prompt",
            env_name=ADHOC_ENV_NAME,
            task_ids=[],
            metadata=metadata,
            assets=[],
        ),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "adhoc_prompt_required"


def test_real_adhoc_run_registers_virtual_env_and_uses_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import runtime_state
    from backend.main import create_app
    import backend.run_service as run_service

    dispatched: list[tuple[str, list[dict]]] = []

    async def _fake_dispatch_all(
        run_id: str, jobs: list[dict], *, legacy: bool = True
    ) -> None:
        dispatched.append((run_id, jobs))

    monkeypatch.setattr(run_service, "_dispatch_all", _fake_dispatch_all)
    monkeypatch.setattr(run_service, "_dispatch_serial", _fake_dispatch_all)

    app = create_app(
        Settings(
            octagon=OctagonSection(
                data_path=tmp_path,
                envs_path=ENVS_DIR,
                display_only=False,
                min_free_disk_gb=0,
            )
        )
    )
    with TestClient(app) as client:
        prompt = "Explain the octagon in one sentence"
        resp = client.post(
            "/api/v1/runs",
            json=_run_payload(
                run_id="run_real_adhoc",
                env_name=ADHOC_ENV_NAME,
                task_ids=[],
                agent="claude-code",
                metadata={"adhoc_prompt": prompt},
                assets=[],
            ),
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "running"

        # Registered lazily on first ad-hoc run, no benchmark env dir required.
        env = runtime_state.get().envs[ADHOC_ENV_NAME]
        assert env.name == ADHOC_ENV_NAME
        assert env.has_scorer is False
        assert env.scorer_module is None
        assert (tmp_path / "_adhoc_env").is_dir()

        assert len(dispatched) == 1
        run_id, jobs = dispatched[0]
        assert run_id == "run_real_adhoc"
        assert jobs[0]["task_prompt"] == prompt
        assert jobs[0]["task_id"] is not None  # adhoc_* task row, not None

        with sqlite3.connect(tmp_path / "octagon.db") as conn:
            row = conn.execute(
                "SELECT t.env_name, t.prompt, t.source FROM tasks t"
                " JOIN attempts a ON a.task_id=t.id WHERE a.run_id=?",
                ("run_real_adhoc",),
            ).fetchone()
        assert row == (ADHOC_ENV_NAME, prompt, "adhoc")


def test_real_adhoc_run_requires_prompt_before_runtime_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import runtime_state

    runtime_state.reset()
    response = _fake_app(tmp_path).post(
        "/api/v1/runs",
        json=_run_payload(
            run_id="run_real_adhoc_missing_prompt",
            env_name=ADHOC_ENV_NAME,
            task_ids=[],
            agent="claude-code",
            metadata={},
            assets=[],
        ),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "adhoc_prompt_required"


# ---------------------------------------------------------------------------
# blade_service adapter dynamic skill mounting
# ---------------------------------------------------------------------------


class _Event:
    def __init__(self, kind: str, raw: dict) -> None:
        self.kind = kind
        self.raw = raw
        self.payload = raw.get("payload")
        self.status = raw.get("status")
        self.finish_reason = raw.get("finish_reason")


class _Stream:
    def __init__(self, events: list[_Event]) -> None:
        self._events = events

    def __aiter__(self) -> _Stream:
        self._iter = iter(self._events)
        return self

    async def __anext__(self) -> _Event:
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc

    async def close(self, send_stop: bool = True) -> None:  # noqa: ARG002
        return None


class _FakeBladeClient:
    def __init__(self) -> None:
        self.uploaded_skills: list[tuple[str, str, list[dict]]] = []
        self.chat_calls: list[tuple[str, object, dict]] = []
        self.create_session_calls: list[dict] = []

    async def __aenter__(self) -> _FakeBladeClient:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def create_session(self, **kwargs: object) -> SimpleNamespace:
        self.create_session_calls.append(dict(kwargs))
        return SimpleNamespace(id="ba_sess_1", raw={})

    async def upload_file(self, *_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(raw={})

    async def upload_session_skill(
        self, session_id: str, *, name: str, files: list[dict]
    ) -> SimpleNamespace:
        self.uploaded_skills.append((session_id, name, files))
        return SimpleNamespace(
            file_count=len(files), overwritten=False, raw={"name": name}
        )

    def chat(self, session_id: str, message: object, **kwargs: object) -> _Stream:
        self.chat_calls.append((session_id, message, kwargs))
        return _Stream([_Event("chat:end", {"type": "chat:end", "status": "completed"})])

    async def get_history(self, _session_id: str) -> SimpleNamespace:
        return SimpleNamespace(nodes=[], raw={"nodes": []})

    async def stop(self, _session_id: str) -> None:
        return None

    async def delete_session(self, _session_id: str) -> None:
        return None

    async def list_dir(self, *_args: object, **_kwargs: object) -> list:
        return []


class _DummyHttpClient:
    async def __aenter__(self) -> _DummyHttpClient:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


def _adapter_task(
    assets: list[dict], *, env_name: str = "example-coding"
) -> AdapterRunInput:
    return AdapterRunInput(
        attempt_id="att_blade_1",
        task_id="sum_of_squares",
        task_prompt="mount the skill and run",
        task_context={},
        timeout_seconds=30,
        env_name=env_name,
        env_skill_id=f"octagon/{env_name}",
        env_token="tok",
        env_base_url="http://kernel.test",
        assets=assets,
    )


async def _run_blade_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    assets: list[dict],
    *,
    env: AdapterEnv | None = None,
    env_name: str = "example-coding",
) -> tuple[object, _FakeBladeClient]:
    adapter = BladeServiceAdapter(
        BladeAdapterConfig(
            base_url="https://blade.test",
            skills_path=tmp_path / "skills",
            api_key="test-token",
            request_timeout_seconds=5,
            inactivity_timeout_seconds=5,
            progress_poll_interval_seconds=0.05,
        )
    )
    client = _FakeBladeClient()
    monkeypatch.setattr(adapter, "_new_client", lambda: client)
    monkeypatch.setattr(adapter, "_new_http_client", lambda: _DummyHttpClient())
    monkeypatch.setattr(adapter, "_get_messages_async", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        adapter, "_recover_workspace_artifacts", AsyncMock(return_value={})
    )
    monkeypatch.setattr(adapter, "_cleanup", AsyncMock(return_value=True))
    adapter_env = env or AdapterEnv(
        name="example-coding", skill_id="octagon/example-coding"
    )
    result = await adapter.run(
        _adapter_task(assets, env_name=env_name), adapter_env, tmp_path
    )
    return result, client


def _resolved_asset() -> dict:
    digest, _snapshot = _build_snapshot(files=SAMPLE_FILES)
    return {
        "kind": "skill",
        "asset_id": "asset-finance",
        "source": "skill-studio",
        "source_revision": "rev-1",
        "snapshot_hash": digest,
        "resolved": True,
        "files": [
            {
                "path": "SKILL.md",
                "content": "# Finance Amortization Skill",
                "encoding": "utf-8",
                "executable": False,
            },
            {
                "path": "scripts/run.py",
                "content": "print('ok')\n",
                "encoding": "utf-8",
                "executable": True,
            },
        ],
    }


@pytest.mark.asyncio
async def test_blade_adapter_mounts_skill_and_passes_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, client = await _run_blade_adapter(
        tmp_path, monkeypatch, [_resolved_asset()]
    )

    assert len(client.uploaded_skills) == 1
    session_id, name, files = client.uploaded_skills[0]
    assert session_id == "ba_sess_1"
    assert name == "studio/asset-finance"
    assert files == [
        {
            "path": "SKILL.md",
            "content": "# Finance Amortization Skill",
            "encoding": "utf-8",
            "executable": False,
        },
        {
            "path": "scripts/run.py",
            "content": "print('ok')\n",
            "encoding": "utf-8",
            "executable": True,
        },
    ]
    assert result.external_refs["mounted_skills"] == ["studio/asset-finance"]

    assert client.chat_calls, "chat should have been called"
    chat_kwargs = client.chat_calls[0][2]
    assert chat_kwargs["refs"] == [
        {
            "provider": "skill",
            "id": "studio/asset-finance",
            "label": "studio/asset-finance",
        }
    ]
    assert (tmp_path / "attempts" / "att_blade_1" / "mounted_assets.json").is_file()


@pytest.mark.asyncio
async def test_blade_adapter_without_assets_keeps_legacy_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, client = await _run_blade_adapter(tmp_path, monkeypatch, [])

    assert client.uploaded_skills == []
    assert client.chat_calls
    assert "refs" not in client.chat_calls[0][2]
    assert "mounted_skills" not in result.external_refs


# ---------------------------------------------------------------------------
# __adhoc__ virtual env → run_dispatch / blade_service wiring
# ---------------------------------------------------------------------------


def test_build_adhoc_env_shape(tmp_path: Path) -> None:
    env = build_adhoc_env(tmp_path)

    assert env.name == ADHOC_ENV_NAME
    assert env.env_dir == tmp_path / "_adhoc_env"
    assert env.env_dir.is_dir()
    assert env.skill_id == ""
    assert env.primary_skill_id is None
    assert env.effective_primary_skill_id is None
    assert env.solution_id is None
    assert env.biz_role_id is None
    assert env.surface is None
    assert env.tasks == []
    assert env.tasks_by_id == {}
    assert env.meta == {
        "name": ADHOC_ENV_NAME,
        "version": "v1",
        "pass_threshold": 60,
    }
    assert env.has_scorer is False
    assert env.scorer_module is None


@pytest.mark.asyncio
async def test_adhoc_env_session_uses_only_uploaded_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_adhoc_env(tmp_path)
    adapter_env = _build_blade_adapter_env(env)

    # No benchmark skill/solution is forced on the Blade session.
    assert adapter_env.solution_id is None
    assert adapter_env.primary_skill_id is None
    assert not adapter_env.effective_primary_skill_id
    # Non web-chat surface keeps repeat isolation (memory_enabled=False).
    assert adapter_env.surface != "chat"

    result, client = await _run_blade_adapter(
        tmp_path,
        monkeypatch,
        [_resolved_asset()],
        env=adapter_env,
        env_name=ADHOC_ENV_NAME,
    )

    assert len(client.create_session_calls) == 1
    create_kwargs = client.create_session_calls[0]
    assert "solution_id" not in create_kwargs
    assert "primary_skill_id" not in create_kwargs
    assert create_kwargs.get("memory_enabled") is False

    # The only skill in play is the uploaded RunSpec.assets snapshot.
    assert len(client.uploaded_skills) == 1
    assert client.uploaded_skills[0][1] == "studio/asset-finance"
    assert result.external_refs["mounted_skills"] == ["studio/asset-finance"]
    assert client.chat_calls[0][2]["refs"] == [
        {
            "provider": "skill",
            "id": "studio/asset-finance",
            "label": "studio/asset-finance",
        }
    ]