"""WorkBuddy 适配器与三段双向流量采集（Hop 1 CLI / Hop 2 HTTP 反代 / Hop 3 MCP tap）测试。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from backend import runtime_state
from backend.adapters.base import AdapterRunInput, ConversationTurn, McpServerSpec
from backend.adapters.workbuddy import (
    WorkBuddyAdapter,
    ensure_chat_completions_url,
    resolve_host_workbuddy_cli,
    strip_custom_local_prefix,
)
from backend.atif.emitter import emit_attempt_atif, validate_trajectory
from backend.config import Settings
from backend.cost.estimate import resolve_input_semantics
from backend.db import init_db, _open_sync
from backend.experiments.models import AgentModel
from backend.experiments.protocol import CatalogSnapshotBuilder
from backend.model_providers import ModelProviderSection
from backend.preflight import PreflightRequest
from backend.process.launcher import AttemptSpec, ExecSpec, HostAttemptSandbox
from backend.run_dispatch import KNOWN_AGENTS, _build_wire_sources, build_adapter
from backend.security.toolcalls import reasoning_texts_from_events, tool_calls_from_events
from backend.wire import paths as wire_paths
from backend.wire.lifecycle import WireCaptureSession, capture_capabilities_for
from backend.wire.normalizers.runner import normalizer_for
from backend.wire.policy import EffectivePolicy
from backend.wire.live_tap import build_live_tap_router, reset_live_sessions
from backend.wire.proxy_api import build_proxy_router
from backend.wire.sources import http_proxy
from backend.wire.turn_correlation import HEADER_TURN_ID, HEADER_TURN_INDEX


class _FakeStream:
    def __init__(self, lines: list[str]) -> None:
        self._lines = [f"{line}\n".encode("utf-8") for line in lines]

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        if not self._lines:
            raise StopAsyncIteration
        return self._lines.pop(0)

    async def read(self, _n: int = -1) -> bytes:
        return b""


class _FakeTurnProcess:
    def __init__(self, lines: list[str], *, returncode: int = 0) -> None:
        self.stdout = _FakeStream(lines)
        self.stderr = _FakeStream([])
        self.returncode = returncode
        self.pid = 43210

    async def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        pass


class _WorkBuddyCapturingLauncher:
    """捕获每一轮的 ExecSpec 及该轮落到隔离 HOME 的 models.json 原文。"""

    locus = "host"

    def __init__(
        self,
        outputs: list[list[str]],
        *,
        returncodes: list[int] | None = None,
        cli_path: str | None = "/fake/bin/workbuddy",
    ) -> None:
        self._outputs = outputs
        self._returncodes = returncodes or [0] * len(outputs)
        self._cli_path = cli_path
        self.captured_specs: list[ExecSpec] = []
        self.captured_wb_models: list[dict[str, Any] | None] = []
        self.captured_cb_models: list[dict[str, Any] | None] = []

    @asynccontextmanager
    async def attempt(self, spec: AttemptSpec):
        outer = self

        class _Sandbox(HostAttemptSandbox):
            def resolve_cli(self, name: str) -> str | None:
                if outer._cli_path and name in ("workbuddy", "codebuddy"):
                    return outer._cli_path
                return None

            @asynccontextmanager
            async def exec(self, exec_spec: ExecSpec):
                idx = len(outer.captured_specs)
                outer.captured_specs.append(exec_spec)
                iso_home = (
                    Path(spec.data_path) / "attempts" / spec.attempt_id / ".wb-iso-home"
                )
                wb_file = iso_home / ".workbuddy" / "models.json"
                cb_file = iso_home / ".codebuddy" / "models.json"
                outer.captured_wb_models.append(
                    json.loads(wb_file.read_text(encoding="utf-8"))
                    if wb_file.is_file()
                    else None
                )
                outer.captured_cb_models.append(
                    json.loads(cb_file.read_text(encoding="utf-8"))
                    if cb_file.is_file()
                    else None
                )
                lines = outer._outputs[idx] if idx < len(outer._outputs) else []
                rc = outer._returncodes[idx] if idx < len(outer._returncodes) else 0
                yield _FakeTurnProcess(lines, returncode=rc)

        yield _Sandbox(spec)


def _extract_cli_headers(argv: list[str] | tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    items = list(argv)
    for i, token in enumerate(items):
        if token == "-H" and i + 1 < len(items):
            raw = items[i + 1]
            if ":" in raw:
                k, v = raw.split(":", 1)
                out[k.strip().lower()] = v.strip()
    return out


def test_url_and_model_prefix_helpers() -> None:
    assert (
        ensure_chat_completions_url("https://openrouter.ai/api/v1")
        == "https://openrouter.ai/api/v1/chat/completions"
    )
    assert (
        ensure_chat_completions_url("http://127.0.0.1:8100/internal/wire-proxy/a/p/")
        == "http://127.0.0.1:8100/internal/wire-proxy/a/p/chat/completions"
    )
    assert (
        ensure_chat_completions_url("https://api.example.com/v1/chat/completions")
        == "https://api.example.com/v1/chat/completions"
    )
    assert strip_custom_local_prefix("custom-local:deepseek/deepseek-chat") == "deepseek/deepseek-chat"
    assert strip_custom_local_prefix("glm-5.0") == "glm-5.0"
    assert strip_custom_local_prefix(None) is None


def test_resolve_host_workbuddy_cli_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.adapters.workbuddy as wb_mod

    bundled = tmp_path / "WorkBuddy.app" / "codebuddy"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bundled.chmod(0o755)

    env_cli = tmp_path / "override_wb"
    env_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    env_cli.chmod(0o755)

    monkeypatch.setattr(wb_mod, "_MACOS_BUNDLED_CLI_CANDIDATES", (bundled,))

    # 1. WORKBUDDY_CLI_PATH 显式覆盖最高优先
    monkeypatch.setenv("WORKBUDDY_CLI_PATH", str(env_cli))
    assert resolve_host_workbuddy_cli(which=lambda n: f"/usr/bin/{n}") == str(env_cli)

    # 2. PATH 中的 workbuddy / codebuddy 次之
    monkeypatch.delenv("WORKBUDDY_CLI_PATH", raising=False)
    assert resolve_host_workbuddy_cli(
        which=lambda n: "/usr/local/bin/codebuddy" if n == "codebuddy" else None
    ) == "/usr/local/bin/codebuddy"

    # 3. PATH 未装时回退 macOS WorkBuddy.app 内置 CLI
    assert resolve_host_workbuddy_cli(which=lambda _n: None) == str(bundled)

    # 4. 全部不存在时返回 None
    monkeypatch.setattr(wb_mod, "_MACOS_BUNDLED_CLI_CANDIDATES", (tmp_path / "missing",))
    assert resolve_host_workbuddy_cli(which=lambda _n: None) is None


@pytest.mark.asyncio
async def test_workbuddy_missing_api_key_fails_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISSING_WB_API_KEY", raising=False)
    providers = {
        "or-wb": ModelProviderSection(
            kind="openai-chat-completions",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="MISSING_WB_API_KEY",
            agent="workbuddy",
        )
    }
    launcher = _WorkBuddyCapturingLauncher([[]])
    adapter = WorkBuddyAdapter(
        model="or-wb/deepseek/deepseek-chat",
        providers=providers,
        launcher=launcher,
    )
    task = AdapterRunInput(
        attempt_id="att-wb-nokey",
        task_id="t1",
        task_prompt="hello",
        task_context={},
        timeout_seconds=30,
        env_name="demo",
        env_skill_id="octagon/demo",
        env_token="env-tok",
        env_base_url="http://127.0.0.1:8100",
        run_id="run-1",
    )
    res = await adapter.run(task, None, tmp_path)
    assert res.status == "auth_failed"
    assert res.error_code == "provider_api_key_missing"
    assert len(launcher.captured_specs) == 0


@pytest.mark.asyncio
async def test_workbuddy_wire_injection_multi_turn_and_zero_secrets_on_argv(
    tmp_path: Path,
) -> None:
    """验证路径 1 的核心安全与配置契约：
    - 双写 .workbuddy/models.json 与 .codebuddy/models.json，URL 自动补 /chat/completions；
    - Wire capture_token 通过 models.json apiKey 下发，真实 API key / capture_token / env_token
      均绝不出现在命令行 argv 上；
    - MCP server 被包装为 mcp_tap 并携带 --strict-mcp-config；
    - 多轮首轮 --session-id、次轮 --resume，轮级 X-Octagon-Turn-Id/-Index 无跨轮串扰；
    - 过滤首行 `serve 0` 引导噪音，剥离 `custom-local:` 模型前缀。
    """
    settings = Settings.model_validate({
        "octagon": {
            "data_path": str(tmp_path),
            "public_base_url": "http://127.0.0.1:8100",
            "wire_capture_enabled": True,
            "wire_capture_max_policy": "full",
        },
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": "sk-real-upstream-secret-999",
                "custom_headers": "X-Static-Gateway: gw-1\nAuthorization: Bearer should-not-leak",
                "agent": "workbuddy",
            }
        },
    })

    attempt_id = "att_wb_multi_1"
    sources = _build_wire_sources(
        agent_name="workbuddy",
        model="or-wb/deepseek/deepseek-chat",
        settings=settings,
        attempt_id=attempt_id,
        env_name="demo",
        data_path=tmp_path,
        mcp_server_names=("demo-mcp",),
    )
    assert {s.kind for s in sources} == {"octagon-http", "mcp-stdio"}

    adapter = build_adapter(
        "workbuddy",
        settings,
        model="or-wb/deepseek/deepseek-chat",
    )
    assert isinstance(adapter, WorkBuddyAdapter)
    assert capture_capabilities_for("workbuddy", adapter) == {
        "process_env": True,
        "llm_base_url": True,
        "llm_headers": True,
        "mcp_rewrites": True,
    }

    session = WireCaptureSession(
        attempt_id=attempt_id,
        data_path=tmp_path,
        agent_name="workbuddy",
        policy=EffectivePolicy(
            requested="full",
            effective="full",
        ),
        sources=sources,
        adapter_capabilities=capture_capabilities_for("workbuddy", adapter),
    )
    injection = await session.prepare()
    assert injection.enabled
    assert injection.capture_token

    turns = (
        ConversationTurn(turn_id="wb-t0\r\n", turn_index=0, purpose="task", prompt="first turn"),
        ConversationTurn(turn_id="wb-t1", turn_index=1, purpose="task", prompt="second turn"),
    )
    launcher = _WorkBuddyCapturingLauncher([
        [
            "serve 0",
            json.dumps({
                "type": "system",
                "subtype": "init",
                "session_id": "sess-wb-1",
                "model": "custom-local:deepseek/deepseek-chat",
            }),
            json.dumps({
                "type": "assistant",
                "session_id": "sess-wb-1",
                "message": {
                    "id": "msg_t0",
                    "model": "custom-local:deepseek/deepseek-chat",
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "checking tool"},
                        {"type": "tool_use", "id": "tu_1", "name": "mcp__demo-mcp__ping", "input": {"x": 1}},
                    ],
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                },
            }),
            json.dumps({
                "type": "system",
                "subtype": "usage_update",
                "_meta": {
                    "codebuddy.ai/turnUsage": {
                        "kind": "snapshot",
                        "total": {
                            "usage": {
                                "input_tokens": 110,
                                "output_tokens": 25,
                                "cache_read_input_tokens": 10,
                            }
                        },
                    }
                },
            }),
            json.dumps({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": "sess-wb-1",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }),
        ],
        [
            "serve 0",
            json.dumps({
                "type": "assistant",
                "session_id": "sess-wb-1",
                "message": {
                    "id": "msg_t1",
                    "model": "custom-local:deepseek/deepseek-chat",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "all done"}],
                    "usage": {"input_tokens": 150, "output_tokens": 30},
                },
            }),
            json.dumps({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": "sess-wb-1",
                "usage": {"input_tokens": 150, "output_tokens": 30},
            }),
        ],
    ])
    adapter.launcher = launcher

    task = AdapterRunInput(
        attempt_id=attempt_id,
        task_id="task-wb",
        task_prompt="run demo",
        task_context={},
        timeout_seconds=60,
        env_name="demo",
        env_skill_id="octagon/demo",
        env_token="secret-env-token-777",
        env_base_url="http://127.0.0.1:8100",
        run_id="run-wb-1",
        mcp_servers=(
            McpServerSpec(name="demo-mcp", command="python3", args=("/tmp/mcp_srv.py",)),
        ),
        wire_injection=injection,
        conversation_turns=turns,
    )

    result = await adapter.run(task, None, tmp_path)
    await session.abort_before_or_during_run()

    assert result.status == "completed"
    assert result.external_refs["model_used"] == "deepseek/deepseek-chat"
    assert result.thinking_count == 1
    assert result.tool_call_count == 1
    assert result.token_usage["input_tokens"] == 260
    assert result.token_usage["output_tokens"] == 55
    assert result.token_usage["cache_read_tokens"] == 10

    assert len(launcher.captured_specs) == 2
    spec0, spec1 = launcher.captured_specs

    # 安全门禁：命令行 argv 上绝不出现任何 secret / token。
    for spec in (spec0, spec1):
        joined_argv = " ".join(spec.argv)
        assert "sk-real-upstream-secret-999" not in joined_argv
        assert "secret-env-token-777" not in joined_argv
        assert injection.capture_token not in joined_argv
        assert "should-not-leak" not in joined_argv
        assert spec.env["CODEBUDDY_FORCE_LITE_WB_BUNDLE"] == "1"
        assert spec.env["CODEBUDDY_IS_SANDBOX"] == "1"
        assert "CODEBUDDY_FORCE_LITE_WB_BUNDLE" in spec.env_keep
        assert "CODEBUDDY_IS_SANDBOX" in spec.env_keep
        assert "--strict-mcp-config" in spec.argv

    # 会话隔离：首轮 --session-id，次轮 --resume 同一 UUID。
    sid_idx = list(spec0.argv).index("--session-id")
    res_idx = list(spec1.argv).index("--resume")
    assert spec0.argv[sid_idx + 1] == spec1.argv[res_idx + 1]

    # 轮级关联头校验（argv `-H` 与隔离 HOME models.json 一致）。
    cli_h0 = _extract_cli_headers(spec0.argv)
    cli_h1 = _extract_cli_headers(spec1.argv)
    assert cli_h0[HEADER_TURN_ID] == "wb-t0"
    assert cli_h0[HEADER_TURN_INDEX] == "0"
    assert cli_h0["x-static-gateway"] == "gw-1"
    assert cli_h1[HEADER_TURN_ID] == "wb-t1"
    assert cli_h1[HEADER_TURN_INDEX] == "1"

    assert launcher.captured_wb_models[0] == launcher.captured_cb_models[0]
    m0 = launcher.captured_wb_models[0]["models"][0]
    assert (
        m0["url"]
        == f"http://127.0.0.1:8100/internal/wire-proxy/{attempt_id}/or-wb/chat/completions"
    )
    assert m0["apiKey"] == injection.capture_token
    assert m0["headers"][HEADER_TURN_ID] == "wb-t0"

    # 只读快照中的 apiKey 已脱敏。
    ro_snap = json.loads(
        (tmp_path / "attempts" / attempt_id / "workbuddy_models.json").read_text(encoding="utf-8")
    )
    assert ro_snap["models"][0]["apiKey"] == "[REDACTED]"

    # MCP 配置已被改写为经 backend.wire.mcp_tap 包装。
    mcp_cfg = json.loads(
        (tmp_path / "attempts" / attempt_id / "mcp_config.json").read_text(encoding="utf-8")
    )
    srv = mcp_cfg["mcpServers"]["demo-mcp"]
    assert "backend.wire.mcp_tap" in srv["args"]
    assert "--" in srv["args"]
    sep = srv["args"].index("--")
    assert srv["args"][sep + 1:] == ["python3", "/tmp/mcp_srv.py"]


@pytest.mark.asyncio
async def test_workbuddy_result_error_with_zero_exit_code_is_classified_as_error(
    tmp_path: Path,
) -> None:
    """复现实测行为：连接失败时 CLI 以 returncode=0 退出，错误仅在 result.errors[]。"""
    providers = {
        "or-wb": ModelProviderSection(
            kind="openai-chat-completions",
            base_url="https://openrouter.ai/api/v1",
            api_key="sk-test",
        )
    }
    launcher = _WorkBuddyCapturingLauncher(
        [[
            "serve 0",
            json.dumps({
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "errors": ["502 连接被拒绝：connect ECONNREFUSED 127.0.0.1:9"],
            }),
        ]],
        returncodes=[0],
    )
    adapter = WorkBuddyAdapter(
        model="or-wb/deepseek/deepseek-chat",
        providers=providers,
        launcher=launcher,
    )
    task = AdapterRunInput(
        attempt_id="att-wb-err",
        task_id="t-err",
        task_prompt="hi",
        task_context={},
        timeout_seconds=30,
        env_name="demo",
        env_skill_id="octagon/demo",
        env_token="tok",
        env_base_url="http://127.0.0.1:8100",
        run_id="run-err",
    )
    res = await adapter.run(task, None, tmp_path)
    assert res.status == "cli_error"
    assert res.error_message and "502 连接被拒绝" in res.error_message


@pytest.mark.asyncio
async def test_workbuddy_end_to_end_3_hop_bidirectional_wire_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端闭环验证 WorkBuddy 三段双向流量采集：
    - Hop 2：经真实 `build_proxy_router` + `http_proxy.forward` 携带 models.json 中的
      `Authorization: Bearer <capture_token>` 发送请求并流式接收 OpenAI SSE 响应；
    - Hop 3：拉起真实 `python -m backend.wire.mcp_tap` 子进程双向转发并抓取 JSON-RPC 帧；
    - Hop 1：写入真实形态 `events.jsonl` + `.codebuddy/projects` 会话转录，跑完
      `WireCaptureSession` finalize、native normalizer、ATIF-v1.7 导出与安全/成本提取。
    """
    http_proxy.reset()
    data_path = tmp_path / "data"
    data_path.mkdir(parents=True)
    db_path = data_path / "octagon.db"
    await init_db(db_path)

    run_id = "run_wb_e2e"
    attempt_id = "att_wb_e2e"
    model_full = "or-wb/deepseek/deepseek-chat"
    with _open_sync(db_path) as conn:
        conn.execute(
            "INSERT INTO tasks (id, env_name, prompt, created_at) VALUES (?, ?, ?, ?)",
            ("t1", "demo", "Echo hi", "2026-12-31T10:00:00Z"),
        )
        conn.execute(
            "INSERT INTO runs (id, task_id, env_name, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, "t1", "demo", "running", "2026-12-31T10:00:00Z"),
        )
        conn.execute(
            "INSERT INTO attempts (id, run_id, task_id, env_name, agent_name, model, status, "
            "env_session_id, env_token_hash, created_at, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                attempt_id,
                run_id,
                "t1",
                "demo",
                "workbuddy",
                model_full,
                "running",
                "esess-1",
                "thash-1",
                "2026-12-31T10:00:00Z",
                "2026-12-31T10:00:00Z",
            ),
        )
        conn.commit()

    settings = Settings.model_validate({
        "octagon": {
            "data_path": str(data_path),
            "public_base_url": "http://octagon.local",
            "wire_capture_enabled": True,
            "wire_capture_max_policy": "full",
            "wire_blob_api_enabled": True,
        },
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "https://upstream.example/api/v1",
                "api_key": "sk-upstream-real-key-abc12345",
                "agent": "workbuddy",
            }
        },
    })
    monkeypatch.setattr(
        runtime_state,
        "get",
        lambda: type("State", (), {"data_path": data_path, "db_path": db_path, "sandbox_status": None})(),
    )

    # 构造上游 Mock LLM SSE 服务（同时断言反代剥离了 capture_token 并换上了真实 upstream key）。
    upstream_seen: list[dict[str, Any]] = []

    async def _mock_upstream(request: httpx.Request) -> httpx.Response:
        raw_req = await request.aread()
        body = json.loads(raw_req.decode("utf-8"))
        upstream_seen.append({
            "url": str(request.url),
            "headers": dict(request.headers),
            "body": body,
        })
        sse_payload = (
            'data: {"id":"chatcmpl-wb-1","object":"chat.completion.chunk","model":"deepseek/deepseek-chat",'
            '"choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"need echo tool",'
            '"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"mcp__demo-mcp__echo","arguments":"{\\"msg\\":\\"hi\\"}"}}]},'
            '"finish_reason":"tool_calls"}],'
            '"usage":{"prompt_tokens":120,"completion_tokens":30,"prompt_tokens_details":{"cached_tokens":20}}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=httpx.ByteStream(sse_payload),
        )

    app = FastAPI()
    app.state.settings = settings
    app.state.wire_proxy_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_mock_upstream)
    )
    app.include_router(build_proxy_router())

    # 准备一个最小真实 stdio MCP server 脚本供 mcp_tap 子进程包装执行。
    mcp_server_script = tmp_path / "echo_mcp.py"
    mcp_server_script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    if not line.strip(): continue\n"
        "    req = json.loads(line)\n"
        "    mid = req.get('id')\n"
        "    if req.get('method') == 'initialize':\n"
        "        res = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'demo-mcp', 'version': '1.0'}}\n"
        "    else:\n"
        "        args = req.get('params', {}).get('arguments', {})\n"
        "        res = {'content': [{'type': 'text', 'text': 'ECHO:' + str(args.get('msg', ''))}]}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': res}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )

    sources = _build_wire_sources(
        agent_name="workbuddy",
        model=model_full,
        settings=settings,
        attempt_id=attempt_id,
        env_name="demo",
        data_path=data_path,
        mcp_server_names=("demo-mcp",),
    )
    session = WireCaptureSession(
        attempt_id=attempt_id,
        data_path=data_path,
        agent_name="workbuddy",
        policy=EffectivePolicy(
            requested="full",
            effective="full",
        ),
        sources=sources,
        adapter_capabilities=capture_capabilities_for("workbuddy"),
    )
    injection = await session.prepare()

    # 用自定义 launcher 模拟 WorkBuddy 子进程在运行期内实际发起的 Hop 2 + Hop 3 + Hop 1 双向通信！
    class _LiveTrafficSimLauncher:
        locus = "host"

        @asynccontextmanager
        async def attempt(self, spec: AttemptSpec):
            class _Sandbox(HostAttemptSandbox):
                def resolve_cli(self, name: str) -> str | None:
                    return "/fake/bin/workbuddy" if name == "workbuddy" else None

                @asynccontextmanager
                async def exec(self, exec_spec: ExecSpec):
                    iso_home = Path(spec.data_path) / "attempts" / spec.attempt_id / ".wb-iso-home"
                    models_json = json.loads(
                        (iso_home / ".workbuddy" / "models.json").read_text(encoding="utf-8")
                    )
                    model_cfg = models_json["models"][0]
                    cli_headers = _extract_cli_headers(exec_spec.argv)

                    # --- Hop 2：按 models.json 的 url + apiKey (Bearer capture_token) 打向反代 ---
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://octagon.local",
                    ) as proxy_client:
                        req_headers = {
                            "Authorization": f"Bearer {model_cfg['apiKey']}",
                            "Content-Type": "application/json",
                            **cli_headers,
                        }
                        resp = await proxy_client.post(
                            model_cfg["url"].replace("http://octagon.local", ""),
                            headers=req_headers,
                            json={
                                "model": model_cfg["id"],
                                "stream": True,
                                "messages": [
                                    {"role": "system", "content": "You are WorkBuddy."},
                                    {"role": "user", "content": "Echo hi"},
                                ],
                            },
                        )
                        assert resp.status_code == 200
                        assert "chatcmpl-wb-1" in resp.text

                    # --- Hop 3：按 mcp_config.json 启动真实 mcp_tap 双向字节泵并完成一次工具调用 ---
                    mcp_cfg = json.loads(
                        (Path(spec.data_path) / "attempts" / spec.attempt_id / "mcp_config.json")
                        .read_text(encoding="utf-8")
                    )
                    srv = mcp_cfg["mcpServers"]["demo-mcp"]
                    tap_proc = subprocess.Popen(
                        [srv["command"], *srv["args"]],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env={**os.environ, **srv["env"]},
                        text=True,
                    )
                    assert tap_proc.stdin is not None and tap_proc.stdout is not None
                    tap_proc.stdin.write(
                        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
                    )
                    tap_proc.stdin.flush()
                    init_line = tap_proc.stdout.readline()
                    assert '"demo-mcp"' in init_line

                    tap_proc.stdin.write(
                        json.dumps({
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "echo", "arguments": {"msg": "hi"}},
                        }) + "\n"
                    )
                    tap_proc.stdin.flush()
                    call_line = tap_proc.stdout.readline()
                    assert "ECHO:hi" in call_line
                    tap_proc.stdin.close()
                    tap_proc.wait(timeout=5)

                    # 模拟 WorkBuddy 在 .codebuddy/projects 落盘原始用户 prompt 转录
                    proj_dir = iso_home / ".codebuddy" / "projects" / "ws-slug"
                    proj_dir.mkdir(parents=True, exist_ok=True)
                    (proj_dir / "sess-e2e.jsonl").write_text(
                        json.dumps({
                            "id": "u1",
                            "timestamp": 1798711838803,
                            "type": "message",
                            "role": "user",
                            "sessionId": "sess-e2e",
                            "cwd": exec_spec.cwd,
                            "content": [{"type": "input_text", "text": "Echo hi"}],
                        }) + "\n",
                        encoding="utf-8",
                    )

                    # --- Hop 1：产出真实形态 WorkBuddy stream-json 事件流 ---
                    stream_lines = [
                        "serve 0",
                        json.dumps({
                            "type": "system",
                            "subtype": "init",
                            "session_id": "sess-e2e",
                            "cwd": exec_spec.cwd,
                            "model": "custom-local:deepseek/deepseek-chat",
                        }),
                        json.dumps({
                            "type": "assistant",
                            "session_id": "sess-e2e",
                            "message": {
                                "id": "chatcmpl-wb-1",
                                "model": "custom-local:deepseek/deepseek-chat",
                                "role": "assistant",
                                "content": [
                                    {"type": "thinking", "thinking": "need echo tool"},
                                    {
                                        "type": "tool_use",
                                        "id": "call_1",
                                        "name": "mcp__demo-mcp__echo",
                                        "input": {"msg": "hi"},
                                    },
                                    {"type": "text", "text": "ECHO:hi"},
                                ],
                                "usage": {
                                    "input_tokens": 100,
                                    "output_tokens": 30,
                                    "cache_read_input_tokens": 20,
                                },
                            },
                        }),
                        json.dumps({
                            "type": "user",
                            "session_id": "sess-e2e",
                            "message": {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "tool_result",
                                        "tool_use_id": "call_1",
                                        "content": "ECHO:hi",
                                    }
                                ],
                            },
                        }),
                        json.dumps({
                            "type": "result",
                            "subtype": "success",
                            "is_error": False,
                            "session_id": "sess-e2e",
                            "total_cost_usd": 0.0012,
                            "usage": {
                                "input_tokens": 100,
                                "output_tokens": 30,
                                "cache_read_input_tokens": 20,
                            },
                        }),
                    ]
                    yield _FakeTurnProcess(stream_lines)

            yield _Sandbox(spec)

    adapter = WorkBuddyAdapter(
        model=model_full,
        providers=settings.model_providers,
        launcher=_LiveTrafficSimLauncher(),
    )
    task = AdapterRunInput(
        attempt_id=attempt_id,
        task_id="t1",
        task_prompt="Echo hi",
        task_context={},
        timeout_seconds=60,
        env_name="demo",
        env_skill_id="octagon/demo",
        env_token="env-tok-e2e",
        env_base_url="http://octagon.local",
        run_id=run_id,
        mcp_servers=(
            McpServerSpec(
                name="demo-mcp",
                command="python3",
                args=(str(mcp_server_script),),
            ),
        ),
        wire_injection=injection,
        conversation_turns=(
            ConversationTurn(turn_id="turn-e2e-0", turn_index=0, purpose="task", prompt="Echo hi"),
        ),
    )

    async with session.phase("agent_run"):
        res = await adapter.run(task, None, data_path)
    await session.agent_result(res)
    await session.attempt_end()
    await app.state.wire_proxy_client.aclose()

    assert res.status == "completed", f"error_code={res.error_code!r} msg={res.error_message!r}"

    # 1) 验证上游收到的请求：capture_token 与内部 correlation 头已被反代剥离，注入了真实 upstream key。
    assert len(upstream_seen) == 1
    up_req = upstream_seen[0]
    assert up_req["url"] == "https://upstream.example/api/v1/chat/completions"
    assert up_req["headers"]["authorization"] == "Bearer sk-upstream-real-key-abc12345"
    assert HEADER_TURN_ID not in {k.lower() for k in up_req["headers"]}
    assert up_req["body"]["model"] == "deepseek/deepseek-chat"

    # 2) 验证 canonical wire.jsonl 与 manifest 同时覆盖了三段双向流量，且 0 解析错误。
    wire_file = wire_paths.wire_file(data_path, attempt_id)
    manifest_file = wire_paths.manifest_file(data_path, attempt_id)
    assert wire_file.is_file()
    assert manifest_file.is_file()

    records = [
        json.loads(line)
        for line in wire_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rec_types = {r["record_type"] for r in records}
    assert {"llm_call", "http_exchange", "stream_chunk", "mcp_frame"} <= rec_types

    # 验证反代 hop 与 native llm_call 通过相同 ID `chatcmpl-wb-1` 归并到同一 logical_call_id，且显式关联 turn-e2e-0！
    llm_calls = [r for r in records if r["record_type"] == "llm_call"]
    http_hops = [r for r in records if r["record_type"] == "http_exchange"]
    mcp_frames = [r for r in records if r["record_type"] == "mcp_frame"]
    assert len(llm_calls) == 1
    assert len(http_hops) == 1
    assert len(mcp_frames) >= 2  # initialize + tools/call 双向帧
    assert (
        llm_calls[0]["correlation"]["logical_call_id"]
        == http_hops[0]["correlation"]["logical_call_id"]
    )
    assert http_hops[0]["correlation"]["turn_id"] == "turn-e2e-0"
    assert http_hops[0]["data"]["request_body_ref"] is not None
    assert http_hops[0]["data"]["response_body_ref"] is not None

    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest.get("wire_error_count", 0) == 0

    # 3) 验证 WorkBuddy normalizer 产出的 trajectory.json 与 tool_call ↔ tool_result 配对校验。
    assert normalizer_for("workbuddy") is not None
    traj_json = json.loads(
        (data_path / "attempts" / attempt_id / "trajectory.json").read_text(encoding="utf-8")
    )
    assert [s["kind"] for s in traj_json["steps"]] == ["assistant", "tool_call", "tool_result"]

    # 4) 验证 ATIF-v1.7 轨迹导出（显式指定与自动推断均成功，且融合了首条 user prompt）。
    attempt_dir = data_path / "attempts" / attempt_id
    atif_explicit = emit_attempt_atif(attempt_dir, agent_name="workbuddy", attempt_id=attempt_id)
    atif_inferred = emit_attempt_atif(attempt_dir, attempt_id=attempt_id)
    assert atif_explicit.status == "ready"
    assert atif_inferred.status == "ready"
    assert atif_explicit.trajectory is not None
    validated = validate_trajectory(atif_explicit.trajectory)
    assert validated.agent.name == "workbuddy"
    assert validated.agent.model_name == "deepseek/deepseek-chat"
    assert [s.source for s in validated.steps] == ["user", "agent"]
    assert validated.steps[0].message == "Echo hi"
    assert validated.steps[1].reasoning_content == "need echo tool"
    assert validated.steps[1].tool_calls[0].function_name == "mcp__demo-mcp__echo"
    assert validated.steps[1].observation.results[0].content == "ECHO:hi"

    # 5) 验证安全审计工具提取与成本语义归一。
    raw_events = [
        json.loads(line)
        for line in (attempt_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    extracted_calls = tool_calls_from_events(raw_events)
    assert len(extracted_calls) == 1
    assert extracted_calls[0]["tool_name"] == "mcp__demo-mcp__echo"
    assert extracted_calls[0]["arguments"] == {"msg": "hi"}
    assert extracted_calls[0]["result"] == "ECHO:hi"
    assert reasoning_texts_from_events(raw_events)[0]["content"] == "need echo tool"

    assert resolve_input_semantics("workbuddy", usage_source="adapter") == "disjoint"
    assert resolve_input_semantics("workbuddy", usage_source="wire") == "inclusive"


def test_workbuddy_registered_across_dispatch_api_preflight_and_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.adapters.workbuddy as wb_mod
    import backend.api as api
    import backend.preflight as preflight_mod

    assert "workbuddy" in KNOWN_AGENTS

    monkeypatch.setattr(
        wb_mod,
        "resolve_host_workbuddy_cli",
        lambda which=None: "/Applications/WorkBuddy.app/cli/bin/codebuddy",
    )
    settings = Settings.model_validate({
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": "sk-wb",
                "agent": "workbuddy",
            }
        }
    })

    # 1. /api/agents 列表包含 workbuddy
    monkeypatch.setattr(
        api.runtime_state,
        "get",
        lambda: type("S", (), {"sandbox_status": None})(),
    )
    listing = {item["name"]: item for item in api._list_agents(settings)}
    assert listing["workbuddy"]["status"] == "available"
    assert listing["workbuddy"]["cli_path"] == "/Applications/WorkBuddy.app/cli/bin/codebuddy"

    # 2. preflight 校验通过
    check = preflight_mod._check_agents_and_sandbox(
        PreflightRequest(env_name="demo", agents=["workbuddy"]),
        settings=settings,
        sandbox_status=None,
    )
    assert check["status"] in ("ok", "warning")
    assert check["details"]["agents"]["workbuddy"]["status"] == "ok"

    # 3. 实验协议 CatalogSnapshotBuilder 支持 workbuddy
    snap = CatalogSnapshotBuilder(settings).build(
        (AgentModel(agent="workbuddy", model="or-wb/deepseek/deepseek-chat"),)
    )
    assert snap["selections"][0]["agent"] == "workbuddy"
    assert snap["selections"][0]["availability"] == "available"


@pytest.mark.asyncio
async def test_live_wire_tap_security_gates(tmp_path: Path) -> None:
    reset_live_sessions()
    disabled_app = FastAPI()
    disabled_app.state.settings = Settings.model_validate({
        "octagon": {"data_path": str(tmp_path), "wire_live_tap_enabled": False},
    })
    disabled_app.include_router(build_live_tap_router())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=disabled_app),
        base_url="http://127.0.0.1:8100",
    ) as client:
        r_off = await client.post("/live-wire/or-wb/v1/chat/completions", json={"model": "m"})
        assert r_off.status_code == 404

    enabled_app = FastAPI()
    enabled_app.state.settings = Settings.model_validate({
        "octagon": {
            "data_path": str(tmp_path),
            "wire_live_tap_enabled": True,
            "wire_live_tap_token": "local-tap-secret-xyz",
        },
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "http://upstream.local/v1",
                "api_key": "sk-up",
            }
        },
    })
    enabled_app.include_router(build_live_tap_router())

    # 非回环来源被 403 拒绝
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=enabled_app, client=("192.168.1.88", 55111)),
        base_url="http://127.0.0.1:8100",
    ) as lan_client:
        r_lan = await lan_client.post(
            "/live-wire/or-wb/v1/chat/completions",
            headers={"Authorization": "Bearer local-tap-secret-xyz"},
            json={"model": "m"},
        )
        assert r_lan.status_code == 403

    # token 错误或缺失被 401 拒绝，未知 provider 返回 404
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=enabled_app, client=("127.0.0.1", 55112)),
        base_url="http://127.0.0.1:8100",
    ) as local_client:
        r_bad_tok = await local_client.post(
            "/live-wire/or-wb/v1/chat/completions",
            headers={"Authorization": "Bearer wrong-token"},
            json={"model": "m"},
        )
        assert r_bad_tok.status_code == 401

        r_unknown_prov = await local_client.post(
            "/live-wire/unknown-prov/v1/chat/completions",
            headers={"Authorization": "Bearer local-tap-secret-xyz"},
            json={"model": "m"},
        )
        assert r_unknown_prov.status_code == 404


@pytest.mark.asyncio
async def test_live_wire_desktop_session_grouping_model_alias_and_console_projection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 WorkBuddy 桌面客户端 GUI 实时跟采链路：
    - `wire::<model>` 别名前缀在打向上游前自动剥离，`/v1/chat/completions` 不双拼 `/v1/v1`；
    - 同一桌面端会话的多跳请求（含工具回传）自动归并到同一个 Run + Attempt；
    - 新建桌面端对话（不同首条 user prompt）自动切分出新的 Run；
    - 实时合成 `wire.jsonl`（含 full request/SSE response blobs）、`events.jsonl` 与 `ATIF-v1.7`。
    """
    http_proxy.reset()
    reset_live_sessions()
    data_path = tmp_path / "data"
    data_path.mkdir(parents=True)
    db_path = data_path / "octagon.db"
    await init_db(db_path)

    settings = Settings.model_validate({
        "octagon": {
            "data_path": str(data_path),
            "wire_capture_enabled": True,
            "wire_capture_max_policy": "full",
            "wire_blob_api_enabled": True,
            "wire_live_tap_enabled": True,
            "wire_live_tap_token": "wb-desktop-tap-token",
            "wire_live_tap_policy": "full",
        },
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "http://192.168.130.22:8888/v1",
                "api_key": "sk-vllm-real",
                "agent": "workbuddy",
            }
        },
    })
    monkeypatch.setattr(
        runtime_state,
        "get",
        lambda: type("State", (), {"data_path": data_path, "db_path": db_path, "sandbox_status": None})(),
    )

    upstream_calls: list[dict[str, Any]] = []

    async def _mock_vllm(request: httpx.Request) -> httpx.Response:
        raw = await request.aread()
        body = json.loads(raw.decode("utf-8"))
        call_no = len(upstream_calls) + 1
        upstream_calls.append({
            "url": str(request.url),
            "headers": dict(request.headers),
            "body": body,
        })
        if call_no == 1:
            sse = (
                'data: {"id":"chatcmpl-live-1","object":"chat.completion.chunk","model":"Qwen4-35B-A3B-FP8",'
                '"choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"先查待办",'
                '"tool_calls":[{"index":0,"id":"call_todo_1","type":"function","function":{"name":"list_todos","arguments":"{}"}}]},'
                '"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":100,"completion_tokens":20}}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
        else:
            sse = (
                f'data: {{"id":"chatcmpl-live-{call_no}","object":"chat.completion.chunk","model":"Qwen4-35B-A3B-FP8",'
                f'"choices":[{{"index":0,"delta":{{"role":"assistant","content":"今天待办是写周报"}},"finish_reason":"stop"}}],'
                f'"usage":{{"prompt_tokens":140,"completion_tokens":15}}}}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=httpx.ByteStream(sse),
        )

    app = FastAPI()
    app.state.settings = settings
    app.state.wire_proxy_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_mock_vllm)
    )
    app.include_router(build_live_tap_router())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 51234)),
        base_url="http://127.0.0.1:8100",
    ) as client:
        # 会话 A 第 1 跳（finish_reason="tool_calls" → 状态应保持 running，绝不提前变 completed）
        r1 = await client.post(
            "/live-wire/or-wb/v1/chat/completions",
            headers={"Authorization": "Bearer wb-desktop-tap-token"},
            json={
                "model": "wire::Qwen4-35B-A3B-FP8",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "You are WorkBuddy Desktop."},
                    {"role": "user", "content": "帮我查一下今天待办"},
                ],
            },
        )
        assert r1.status_code == 200
        run_a = r1.headers["x-octagon-run-id"]
        att_a = r1.headers["x-octagon-attempt-id"]
        with _open_sync(db_path) as conn:
            st_after_hop1 = conn.execute("SELECT status FROM runs WHERE id=?", (run_a,)).fetchone()[0]
        assert st_after_hop1 == "running"

        # 模拟重启（清空内存 _SESSIONS），会话 A 第 2 跳仍可从 SQLite 自动续接同一 Run，且 stop 后变为 completed
        reset_live_sessions()
        r2 = await client.post(
            "/live-wire/or-wb/v1/chat/completions",
            headers={"Authorization": "Bearer wb-desktop-tap-token"},
            json={
                "model": "wire::Qwen4-35B-A3B-FP8",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "You are WorkBuddy Desktop."},
                    {"role": "user", "content": "帮我查一下今天待办"},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "call_todo_1", "type": "function", "function": {"name": "list_todos", "arguments": "{}"}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "call_todo_1", "content": "1. 写周报"},
                ],
            },
        )
        assert r2.status_code == 200
        assert r2.headers["x-octagon-run-id"] == run_a
        assert r2.headers["x-octagon-attempt-id"] == att_a

        # 会话 B（用户在桌面端新建了另一个对话）
        r3 = await client.post(
            "/live-wire/or-wb/chat/completions",
            headers={"Authorization": "Bearer wb-desktop-tap-token"},
            json={
                "model": "wire::Qwen4-35B-A3B-FP8",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "You are WorkBuddy Desktop."},
                    {"role": "user", "content": "写一份季度复盘提纲"},
                ],
            },
        )
        assert r3.status_code == 200
        run_b = r3.headers["x-octagon-run-id"]
        assert run_b != run_a

    await app.state.wire_proxy_client.aclose()

    # 上游收到的 URL 与 model 已规范化，且注入了真实 sk-vllm-real
    assert upstream_calls[0]["url"] == "http://192.168.130.22:8888/v1/chat/completions"
    assert upstream_calls[0]["body"]["model"] == "Qwen4-35B-A3B-FP8"
    assert upstream_calls[0]["headers"]["authorization"] == "Bearer sk-vllm-real"

    # 会话 A 的 Wire manifest 完整（2 次 http_exchange + 2 次 llm_call 归并，4 个落盘 blobs）
    manifest_a = json.loads(wire_paths.manifest_file(data_path, att_a).read_text(encoding="utf-8"))
    assert manifest_a["status"] == "complete"
    assert manifest_a["totals"]["hops"] == 2
    assert manifest_a["totals"]["blobs"] == 4

    # 会话 A 的 ATIF-v1.7 轨迹可直接导出供控制台/分析消费
    atif_a = emit_attempt_atif(data_path / "attempts" / att_a, agent_name="workbuddy", attempt_id=att_a)
    assert atif_a.status == "ready"
    assert atif_a.trajectory is not None
    steps_a = atif_a.trajectory["steps"]
    assert [s["source"] for s in steps_a] == ["user", "agent", "agent"]
    assert steps_a[0]["message"] == "帮我查一下今天待办"
    assert steps_a[1]["tool_calls"][0]["function_name"] == "list_todos"
    assert steps_a[1]["observation"]["results"][0]["content"] == "1. 写周报"
    assert steps_a[2]["message"] == "今天待办是写周报"
    reset_live_sessions()


@pytest.mark.asyncio
async def test_live_wire_marks_waiting_for_input_when_workbuddy_asks_question(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当 WorkBuddy 调用 AskUserQuestion 或以提问结尾等待用户回答时，状态应为 waiting_for_input 而非 completed。"""
    http_proxy.reset()
    reset_live_sessions()
    data_path = tmp_path / "data"
    data_path.mkdir(parents=True)
    db_path = data_path / "octagon.db"
    await init_db(db_path)

    settings = Settings.model_validate({
        "octagon": {
            "data_path": str(data_path),
            "wire_capture_enabled": True,
            "wire_capture_max_policy": "full",
            "wire_live_tap_enabled": True,
            "wire_live_tap_token": "wb-q-tok",
        },
        "model_providers": {
            "or-wb": {
                "kind": "openai-chat-completions",
                "base_url": "http://192.168.130.22:8888/v1",
                "api_key": "sk-vllm",
            }
        },
    })
    monkeypatch.setattr(
        runtime_state,
        "get",
        lambda: type("State", (), {"data_path": data_path, "db_path": db_path, "sandbox_status": None})(),
    )

    async def _mock_ask(request: httpx.Request) -> httpx.Response:
        await request.aread()
        sse = (
            'data: {"id":"chatcmpl-ask-1","object":"chat.completion.chunk","model":"Qwen4-35B-A3B-FP8",'
            '"choices":[{"index":0,"delta":{"role":"assistant",'
            '"tool_calls":[{"index":0,"id":"call_ask_1","type":"function","function":{"name":"AskUserQuestion","arguments":"{\\"question\\":\\"请问次卡需要分几种档位？\\"}"}}]},'
            '"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":80,"completion_tokens":25}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(sse))

    app = FastAPI()
    app.state.settings = settings
    app.state.wire_proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ask))
    app.include_router(build_live_tap_router())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 52222)),
        base_url="http://127.0.0.1:8100",
    ) as client:
        resp = await client.post(
            "/live-wire/or-wb/v1/chat/completions",
            headers={"Authorization": "Bearer wb-q-tok"},
            json={
                "model": "wire::Qwen4-35B-A3B-FP8",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "You are WorkBuddy."},
                    {"role": "user", "content": "<system-reminder>ctx</system-reminder>\n帮我做个次卡系统"},
                ],
            },
        )
        assert resp.status_code == 200
        run_id = resp.headers["x-octagon-run-id"]
        att_id = resp.headers["x-octagon-attempt-id"]

    await app.state.wire_proxy_client.aclose()

    with _open_sync(db_path) as conn:
        run_status = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
        att_status = conn.execute("SELECT status FROM attempts WHERE id=?", (att_id,)).fetchone()[0]
        task_prompt = conn.execute(
            "SELECT prompt FROM tasks t JOIN runs r ON r.task_id=t.id WHERE r.id=?",
            (run_id,),
        ).fetchone()[0]
    assert run_status == "waiting_for_input"
    assert att_status == "waiting_for_input"
    assert task_prompt == "帮我做个次卡系统"
    reset_live_sessions()

