"""Exercise the pinned SDK at HTTP/event boundaries used by Octagon."""

import json
from pathlib import Path

import httpx
import pytest
import respx

pytest.importorskip("blade_agent_kit")

from blade_agent_kit import RawEvent

from backend.adapters.blade_service import BladeAdapterConfig, BladeServiceAdapter
from backend.wire.normalizers.blade import BladeNormalizer


@pytest.mark.asyncio
async def test_sdk_client_uploads_skill_and_reads_correlated_history(tmp_path: Path) -> None:
    config = BladeAdapterConfig(
        base_url="https://blade.test", skills_path=tmp_path, api_key="test-token",
        reconnect_timeout_seconds=7,
    )
    files = [
        {"path": "SKILL.md", "content": "---\nname: local/demo\n---\nWrite a report."},
        {"path": "assets/input.bin", "content": "AP8=", "encoding": "base64"},
    ]
    with respx.mock as router:
        create = router.post("https://blade.test/api/sessions").mock(
            return_value=httpx.Response(200, json={"session_id": "s1"}),
        )
        router.get("https://blade.test/api/sessions/s1").mock(
            return_value=httpx.Response(200, json={"id": "s1"}),
        )
        upload = router.post("https://blade.test/api/sessions/s1/skills:upload").mock(
            return_value=httpx.Response(200, json={
                "name": "local/demo", "skill_dir": ".agents/skills/local/demo", "file_count": 2,
            }),
        )
        history = router.get("https://blade.test/api/sessions/s1/history").mock(
            return_value=httpx.Response(200, json={"nodes": [
                {"id": "tool-1", "role": "tool", "tool_call_id": "call-1", "content": "done"},
            ]}),
        )
        async with BladeServiceAdapter(config)._new_client() as client:
            session = await client.create_session(intent="Write a report", model="test-model")
            uploaded = await client.upload_session_skill(session.id, name="local/demo", files=files)
            result = await client.get_history(session.id)

    assert json.loads(create.calls[0].request.content)["model"] == "test-model"
    assert json.loads(upload.calls[0].request.content) == {"name": "local/demo", "files": files}
    assert upload.calls[0].request.headers["Authorization"] == "Bearer test-token"
    assert uploaded.file_count == 2
    assert history.called
    assert result.nodes[0]["tool_call_id"] == "call-1"


def test_pinned_sdk_raw_event_round_trips_into_normalizer(tmp_path: Path) -> None:
    wire = {
        "type": "llm:response:done", "stream_sequence": 5,
        "payload": {
            "loop_name": "root", "content": "Read the input first",
            "tool_calls": [{"id": "call-1", "function": {"name": "read_file", "arguments": "{}"}}],
        },
    }
    event = RawEvent.from_wire("session-1", wire)
    assert event is not None
    row = {"source": "socket", "timestamp": "2026-10-21T10:00:00Z", "raw": event.raw}
    (tmp_path / "events.jsonl").write_text(json.dumps(row) + "\n")
    result = BladeNormalizer().normalize(attempt_id="attempt-1", attempt_dir=tmp_path)
    assert result.parse_errors == 0
    assert any(s.get("tool_call_id") == "call-1" for s in result.trajectory["steps"])


@pytest.mark.asyncio
async def test_recover_workspace_artifacts_handles_absolute_sandbox_paths(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from backend.adapters.base import AdapterRunInput
    from backend.adapters.blade.artifacts import recover_workspace_artifacts

    assert BladeAdapterConfig(base_url="https://blade.test", skills_path=tmp_path).keep_blade_session is True

    class FakeClient:
        async def list_dir(self, session_id: str, dir_path: str = "."):
            if dir_path == ".":
                return [
                    SimpleNamespace(
                        name="new_content.txt",
                        path="/root/智能助手工作空间/2026-1218-0616-7f79992c/new_content.txt",
                        is_dir=False,
                    ),
                    SimpleNamespace(
                        name="output",
                        path="/root/智能助手工作空间/2026-1218-0616-7f79992c/output",
                        is_dir=True,
                    ),
                ]
            if dir_path.endswith("/output"):
                return [
                    SimpleNamespace(
                        name="deck.pptx",
                        path="/root/智能助手工作空间/2026-1218-0616-7f79992c/output/deck.pptx",
                        is_dir=False,
                    ),
                ]
            return []

        async def download_file(self, session_id: str, file_path: str) -> bytes:
            if file_path.endswith("new_content.txt"):
                return b"hello"
            if file_path.endswith("deck.pptx"):
                return b"PK\x03\x04pptx"
            raise FileNotFoundError(file_path)

    attempt_dir = tmp_path / "attempt"
    attempt_dir.mkdir()
    task = SimpleNamespace(task_context={})
    sync = await recover_workspace_artifacts(FakeClient(), "2026-1218-0616-7f79992c", attempt_dir, task)
    assert sync["errors"] == []
    assert sorted(sync["downloaded"]) == ["new_content.txt", "output/deck.pptx"]
    assert (attempt_dir / "skill_workspace" / "new_content.txt").read_bytes() == b"hello"
    assert (attempt_dir / "skill_workspace" / "output" / "deck.pptx").read_bytes() == b"PK\x03\x04pptx"


def test_blade_normalizer_emits_llm_calls_from_turn_snapshot(tmp_path: Path) -> None:
    """blade-agent-kit 2702+ emits turn:snapshot instead of llm:response:done.

    Repeated completed snapshots for the same turn_id must deduplicate to one
    NativeLlmCallEvidence preserving chronological order, model, usage, and started_at.
    """
    rows = [
        {
            "source": "socket",
            "timestamp": "2026-12-18T09:52:05.178Z",
            "raw": {
                "type": "turn:snapshot",
                "payload": {
                    "turn": {
                        "id": "ctx:1",
                        "turn_id": "ctx:1",
                        "loop_id": "root",
                        "kind": "context",
                        "role": "system",
                        "status": "completed",
                    }
                },
            },
        },
        {
            "source": "socket",
            "timestamp": "2026-12-18T09:52:06.100Z",
            "raw": {
                "type": "turn:snapshot",
                "payload": {
                    "turn": {
                        "id": "turn:a",
                        "turn_id": "turn:a",
                        "loop_id": "root",
                        "kind": "message",
                        "role": "assistant",
                        "status": "completed",
                        "model": "qwen/deepseek-v4.1-flash-1214",
                        "started_at": "2026-12-18T09:52:05.000Z",
                        "usage": {
                            "prompt_tokens": 12000,
                            "completion_tokens": 140,
                            "prompt_tokens_details": {"cached_tokens": 9000},
                        },
                        "blocks": [
                            {
                                "type": "tool_use",
                                "tool_call_id": "call-bash-1",
                                "tool_name": "Bash",
                                "content": '{"command":"ls"}',
                            }
                        ],
                    }
                },
            },
        },
        # Duplicate snapshot for turn:a with updated blocks — must deduplicate
        {
            "source": "socket",
            "timestamp": "2026-12-18T09:52:06.500Z",
            "raw": {
                "type": "turn:snapshot",
                "payload": {
                    "turn": {
                        "id": "turn:a",
                        "turn_id": "turn:a",
                        "loop_id": "root",
                        "kind": "message",
                        "role": "assistant",
                        "status": "completed",
                        "model": "qwen/deepseek-v4.1-flash-1214",
                        "started_at": "2026-12-18T09:52:05.000Z",
                        "usage": {
                            "prompt_tokens": 12000,
                            "completion_tokens": 140,
                            "prompt_tokens_details": {"cached_tokens": 9000},
                        },
                        "blocks": [
                            {
                                "type": "tool_use",
                                "tool_call_id": "call-bash-1",
                                "tool_name": "Bash",
                                "content": '{"command":"ls"}',
                            },
                            {"type": "tool_result", "tool_call_id": "call-bash-1", "content": "ok"},
                        ],
                    }
                },
            },
        },
        {
            "source": "socket",
            "timestamp": "2026-12-18T09:52:10.000Z",
            "raw": {
                "type": "turn:snapshot",
                "payload": {
                    "turn": {
                        "id": "turn:b",
                        "turn_id": "turn:b",
                        "loop_id": "root",
                        "kind": "message",
                        "role": "assistant",
                        "status": "completed",
                        "model": "qwen/deepseek-v4.1-flash-1214",
                        "started_at": "2026-12-18T09:52:07.000Z",
                        "usage": {"prompt_tokens": 15000, "completion_tokens": 220},
                        "blocks": [{"type": "text", "content": "Done!"}],
                    }
                },
            },
        },
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    result = BladeNormalizer().normalize(attempt_id="attempt-snap", attempt_dir=tmp_path)
    assert result.parse_errors == 0
    calls = [e for e in result.evidence if getattr(e, "evidence_type", None) == "native_llm_call"]
    assert len(calls) == 2
    assert calls[0].payload.model == "qwen/deepseek-v4.1-flash-1214"
    assert calls[0].payload.usage.input_tokens == 12000
    assert calls[0].payload.usage.output_tokens == 140
    assert calls[0].payload.usage.cache_read_tokens == 9000
    assert calls[0].time.started_at == "2026-12-18T09:52:05.000Z"
    assert calls[1].payload.usage.input_tokens == 15000
    assert calls[1].payload.usage.output_tokens == 220
    assert any(s.get("tool_call_id") == "call-bash-1" for s in result.trajectory["steps"])


