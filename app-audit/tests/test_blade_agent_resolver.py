"""Unit tests for Blade Agent URL/auth parsing, mocked REST resolution, accounts, and snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app_audit.resolvers.blade_agent import (
    extract_accounts_from_messages,
    extract_accounts_from_text,
    normalize_auth,
    parse_blade_chat_url,
    parse_chat_url,
    parse_session_stats,
    resolve_blade_agent_chat,
)


def test_parse_chat_url_forms_and_invalid_inputs() -> None:
    origin, sid = parse_chat_url(
        "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/2026-1229-0907-97023c59?foo=1#frag"
    )
    assert origin == "https://agent-zt.alpha.bladeai.com.cn"
    assert sid == "2026-1229-0907-97023c59"

    origin2, sid2 = parse_chat_url("https://agent.example.com/chat/sess-42/")
    assert origin2 == "https://agent.example.com"
    assert sid2 == "sess-42"
    assert parse_blade_chat_url("https://agent.example.com/chat/sess-42") == (origin2, sid2)

    for bad in [
        "",
        "not-a-url",
        "ftp://agent.example.com/chat/x",
        "https://agent.example.com/",
        "https://agent.example.com/sessions/abc",
        "https://agent.example.com/p/3/chat/",
        "https://agent.example.com/p/3/chat/a/b",
    ]:
        with pytest.raises(ValueError):
            parse_chat_url(bad)


def test_normalize_auth_accepts_cookie_jwt_bearer_and_empty() -> None:
    cookie_auth = normalize_auth("foo=1; blade_token=ABC.def.ghi; other=2")
    assert cookie_auth.token == "ABC.def.ghi"
    assert cookie_auth.gateway_cookie == "blade_token=ABC.def.ghi"
    assert cookie_auth.headers["Authorization"] == "Bearer ABC.def.ghi"
    assert cookie_auth.headers["Cookie"] == "blade_token=ABC.def.ghi"

    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature"
    jwt_auth = normalize_auth(jwt)
    assert jwt_auth.token == jwt
    assert jwt_auth.headers["Authorization"] == f"Bearer {jwt}"
    assert jwt_auth.gateway_cookie == f"blade_token={jwt}"

    bearer = normalize_auth("Bearer pat_xxx")
    assert bearer.token == "pat_xxx"
    assert bearer.headers["Authorization"] == "Bearer pat_xxx"
    assert bearer.gateway_cookie == "blade_token=pat_xxx"

    empty = normalize_auth("   ")
    assert empty.headers == {}
    assert empty.gateway_cookie == ""

    headers, gateway_cookie = normalize_auth("blade_token=xyz")
    assert headers["Authorization"] == "Bearer xyz"
    assert gateway_cookie == "blade_token=xyz"

    with pytest.raises(ValueError):
        normalize_auth("foo=1; bar=2")


def test_extract_accounts_table_bullets_shared_password_and_privileged() -> None:
    text = """
交付完成，测试账号如下：

| 角色 | 姓名 | 账号 | 密码 |
| --- | --- | --- | --- |
| manager | 老陈 | laochen@shop.local | Pass@123 |
| 店员 | 小李 | xiaoli@shop.local | Shop@456 |
| 管理员 | 贺敏 | hemin@crm.local | Admin@789 |

其他：
- **销售**：sales@crm.local / Sales@111
- **主管**：director@crm.local / Dir@222
"""
    accounts = extract_accounts_from_text(text)
    by_identity = {a.identity: a for a in accounts}
    assert len(by_identity) == 5
    assert by_identity["laochen@shop.local"].is_privileged is True
    assert by_identity["laochen@shop.local"].role == "manager"
    assert by_identity["xiaoli@shop.local"].is_privileged is False
    assert by_identity["hemin@crm.local"].is_privileged is True
    assert by_identity["director@crm.local"].is_privileged is True
    assert by_identity["sales@crm.local"].is_privileged is False

    shared = """
所有测试账号统一密码：Shared@999
- 店长：boss@shop.local
- 店员：clerk@shop.local
"""
    shared_accounts = extract_accounts_from_text(shared)
    assert {a.identity for a in shared_accounts} == {"boss@shop.local", "clerk@shop.local"}
    assert all(a.password == "Shared@999" for a in shared_accounts)
    assert next(a for a in shared_accounts if a.identity == "boss@shop.local").is_privileged


def test_extract_accounts_from_messages_prefers_assistant_messages() -> None:
    messages = [
        {"role": "user", "content": "做个核销系统吧"},
        {
            "role": "assistant",
            "content": (
                "可用账号：\n\n"
                "| 角色 | 账号 | 密码 |\n|---|---|---|\n"
                "| 店长 | manager@shop.local | Mgr@123 |\n"
                "| 店员 | staff@shop.local | Staff@123 |\n"
            ),
        },
    ]
    accounts = extract_accounts_from_messages(messages)
    assert {a.identity for a in accounts} == {"manager@shop.local", "staff@shop.local"}
    assert next(a for a in accounts if a.identity == "manager@shop.local").is_privileged is True


def _make_mock_client(
    *,
    session_payload: dict[str, Any] | None = None,
    ports_payload: Any = None,
    messages_status: int = 200,
    messages_payload: Any = None,
    history_payload: Any = None,
    ls_payload: Any = None,
    stats_payload: Any = None,
    stats_status: int = 404,
    files: dict[str, bytes] | None = None,
    recorded: list[httpx.Request] | None = None,
) -> httpx.Client:
    files = files or {}
    if session_payload is None:
        session_payload = {
            "title": "社区洗车行次卡核销",
            "model": "local/Qwen4-35B-A3B-FP8",
            "solution_id": "enterprise",
        }
    if ports_payload is None:
        ports_payload = {
            "ports": [
                {
                    "port": 8090,
                    "listening": True,
                    "preview_url": "https://8090-abc-test.alpha.bladeai.site",
                },
                {
                    "port": 21000,
                    "listening": True,
                    "preview_url": "https://21000-abc-test.alpha.bladeai.site",
                },
            ]
        }
    if messages_payload is None:
        messages_payload = {
            "messages": [
                {"role": "user", "content": "我开了家社区洗车行，想做个次卡核销系统。"},
                {
                    "role": "assistant",
                    "content": (
                        "交付完成。\n\n| 角色 | 账号 | 密码 |\n|---|---|---|\n"
                        "| 店长 | laochen@shop.local | Mgr@123 |\n"
                        "| 店员 | xiaoli@shop.local | Clerk@123 |\n"
                    ),
                },
            ]
        }
    if ls_payload is None:
        ls_payload = {
            "files": [
                {"path": "src/App.tsx", "size": 20},
                {"path": "generated/client.ts", "size": 20},
                {"path": "index.html", "size": 20},
                {"path": "seed.js", "size": 40},
                {"path": "node_modules/pkg/index.js", "size": 10},
                {"path": "dist/app.js", "size": 10},
                {"path": ".git/config", "size": 10},
                {"path": "src/big.ts", "size": 300000},
                {"path": "src/bin.dat", "size": 5},
            ]
        }
    if files is None:
        files = {}

    default_files = {
        "src/App.tsx": b"export default function App() { return null }\n",
        "generated/client.ts": b"export const client = {}\n",
        "index.html": b"<html><body>ok</body></html>\n",
        "seed.js": b"const accounts = [{ email: 'laochen@shop.local', password: 'Mgr@123', role: 'manager' }]\n",
        "src/bin.dat": b"\x00\x01\x02\x03binary",
    }
    for k, v in default_files.items():
        files.setdefault(k, v)

    def handler(request: httpx.Request) -> httpx.Response:
        if recorded is not None:
            recorded.append(request)
        path = request.url.path
        if path.endswith("/api/sessions/sess-1"):
            return httpx.Response(200, json=session_payload, request=request)
        if path.endswith("/api/sessions/sess-1/ports"):
            return httpx.Response(200, json=ports_payload, request=request)
        if path.endswith("/api/sessions/sess-1/stats"):
            if stats_status == 200 and stats_payload is not None:
                return httpx.Response(200, json=stats_payload, request=request)
            return httpx.Response(
                stats_status, json={"detail": "no stats"}, request=request
            )
        if path.endswith("/api/sessions/sess-1/messages"):
            if messages_status != 200:
                return httpx.Response(messages_status, json={"detail": "nope"}, request=request)
            return httpx.Response(200, json=messages_payload, request=request)
        if path.endswith("/api/sessions/sess-1/history"):
            return httpx.Response(200, json=history_payload or {}, request=request)
        if path.endswith("/api/sessions/sess-1/ls"):
            return httpx.Response(200, json=ls_payload, request=request)
        if "/api/sessions/sess-1/files/" in path:
            rel = path.split("/api/sessions/sess-1/files/", 1)[1]
            if rel in files:
                return httpx.Response(200, content=files[rel], request=request)
            return httpx.Response(404, json={"detail": "missing"}, request=request)
        return httpx.Response(404, json={"detail": "unknown"}, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_session_stats_complete_total_and_split() -> None:
    data = {
        "main": {
            "prompt_tokens": {"total": 50000},
            "completion_tokens": {"total": 30000},
            "total_tokens": {"total": 80000, "partial_total": 80000, "complete": True},
            "cache_hit_ratio": {"value": 0.72},
            "model_requests": {"sample_count": 4, "value": 3},
            "model_duration_ms": {"total": 1000},
            "tool_duration_ms": {"total": 500},
            "chat_turn_duration_ms": {"total": 2000},
            "subagent_run_count": 0,
        },
        "subagents": {
            "prompt_tokens": {"total": 20000},
            "completion_tokens": {"total": 24500},
            "total_tokens": {"total": 44500, "partial_total": 44500, "complete": True},
        },
        "total": {
            "prompt_tokens": {"total": 70000},
            "completion_tokens": {"total": 54500},
            "total_tokens": {"total": 124500, "partial_total": 124500, "complete": True},
            "cache_hit_ratio": {"value": 0.72},
            "model_requests": {"sample_count": 7, "value": 6},
            "model_duration_ms": {"total": 3000},
            "tool_duration_ms": {"total": 1000},
            "chat_turn_duration_ms": {"total": 5000},
            "subagent_run_count": 1,
        },
    }
    usage = parse_session_stats(data)
    assert usage is not None
    assert usage.source == "blade-agent"
    assert usage.prompt_tokens == 70000
    assert usage.completion_tokens == 54500
    assert usage.total_tokens == 124500
    assert usage.complete is True
    assert usage.cache_hit_ratio == pytest.approx(0.72)
    assert usage.model_requests == 7
    assert usage.subagent_runs == 1
    assert usage.duration_ms == 5000
    assert usage.main_total_tokens == 80000
    assert usage.subagent_total_tokens == 44500


def test_parse_session_stats_partial_total_fallback_and_empty() -> None:
    partial = {
        "total": {
            "prompt_tokens": {"total": 400.4},
            "completion_tokens": {"total": 500.4},
            "total_tokens": {"partial_total": 900.0, "complete": False},
            "cache_hit_ratio": {"value": None},
            "model_requests": {"sample_count": 2, "value": 1},
            "model_duration_ms": {"total": 100.4},
            "tool_duration_ms": {"total": 200.4},
        }
    }
    usage = parse_session_stats(partial)
    assert usage is not None
    assert usage.total_tokens == 900
    assert usage.complete is False
    assert usage.cache_hit_ratio is None
    assert usage.model_requests == 2
    assert usage.duration_ms == 301
    assert usage.main_total_tokens is None
    assert usage.subagent_total_tokens is None

    # Missing 'total' falls back to 'main'.
    main_only = {
        "main": {
            "prompt_tokens": {"total": 10},
            "completion_tokens": {"total": 5},
            "total_tokens": {"total": 15, "complete": True},
            "model_requests": {"sample_count": 1},
        }
    }
    fallback = parse_session_stats(main_only)
    assert fallback is not None
    assert fallback.total_tokens == 15
    assert fallback.main_total_tokens == 15

    empty = {
        "total": {
            "prompt_tokens": {"total": 0},
            "completion_tokens": {"total": 0},
            "total_tokens": {"total": 0, "complete": True},
            "model_requests": {"sample_count": 0, "value": 0},
        }
    }
    assert parse_session_stats(empty) is None


def test_resolve_attaches_session_stats_and_degrades_on_404(tmp_path: Path) -> None:
    stats_payload = {
        "main": {
            "prompt_tokens": {"total": 50000},
            "completion_tokens": {"total": 30000},
            "total_tokens": {"total": 80000, "complete": True},
        },
        "subagents": {
            "prompt_tokens": {"total": 20000},
            "completion_tokens": {"total": 24500},
            "total_tokens": {"total": 44500, "complete": True},
        },
        "total": {
            "prompt_tokens": {"total": 70000},
            "completion_tokens": {"total": 54500},
            "total_tokens": {"total": 124500, "complete": True},
            "cache_hit_ratio": {"value": 0.72},
            "model_requests": {"sample_count": 7, "value": 6},
            "model_duration_ms": {"total": 3000},
            "tool_duration_ms": {"total": 1000},
            "chat_turn_duration_ms": {"total": 5000},
            "subagent_run_count": 1,
        },
    }
    client = _make_mock_client(stats_payload=stats_payload, stats_status=200)
    result = resolve_blade_agent_chat(
        "https://agent.example.com/chat/sess-1",
        "Bearer tok",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )
    usage = result.target.token_usage
    assert usage is not None
    assert usage.total_tokens == 124500
    assert usage.main_total_tokens == 80000
    assert usage.subagent_total_tokens == 44500
    stats_steps = [s for s in result.steps if s["name"] == "stats"]
    assert len(stats_steps) == 1
    assert stats_steps[0]["status"] == "ok"
    assert "总 Token 124,500" in stats_steps[0]["detail"]
    assert "缓存命中 72%" in stats_steps[0]["detail"]

    # 404 on /stats is a non-fatal warn step with no token_usage attached.
    client_404 = _make_mock_client(stats_status=404)
    result_404 = resolve_blade_agent_chat(
        "https://agent.example.com/chat/sess-1",
        "Bearer tok",
        client=client_404,
        snapshots_root=tmp_path / "snapshots-404",
    )
    assert result_404.target.token_usage is None
    stats_steps_404 = [s for s in result_404.steps if s["name"] == "stats"]
    assert len(stats_steps_404) == 1
    assert stats_steps_404[0]["status"] == "warn"
    assert "404" in stats_steps_404[0]["detail"]
    assert result_404.target.base_url == "https://21000-abc-test.alpha.bladeai.site"


def test_resolve_blade_agent_with_mocked_apis(tmp_path: Path) -> None:
    recorded: list[httpx.Request] = []
    client = _make_mock_client(recorded=recorded)
    result = resolve_blade_agent_chat(
        "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/sess-1",
        "blade_token=tok123",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )

    assert result.host == "agent-zt.alpha.bladeai.com.cn"
    assert result.session_id == "sess-1"
    target = result.target
    assert target.name == "社区洗车行次卡核销"
    assert target.model == "local/Qwen4-35B-A3B-FP8"
    assert target.mode == "enterprise"
    assert target.agent == "blade-agent"
    assert target.session_id == "sess-1"
    assert target.gateway_cookie == "blade_token=tok123"
    assert target.base_url == "https://21000-abc-test.alpha.bladeai.site"
    assert "https://8090-abc-test.alpha.bladeai.site" in result.candidate_urls
    assert "https://21000-abc-test.alpha.bladeai.site" in result.candidate_urls
    assert target.user_prompt == "我开了家社区洗车行，想做个次卡核销系统。"

    accounts = {a.identity: a for a in target.accounts}
    assert accounts["laochen@shop.local"].is_privileged is True
    assert accounts["xiaoli@shop.local"].is_privileged is False

    # Snapshot downloaded only allowed text files, skipped node_modules/dist/.git/huge/binary.
    assert result.snapshot_file_count == 4
    snap_dir = tmp_path / "snapshots" / "sess-1"
    assert target.source_dir == str(snap_dir)
    assert (snap_dir / "src" / "App.tsx").is_file()
    assert (snap_dir / "generated" / "client.ts").is_file()
    assert (snap_dir / "index.html").is_file()
    assert (snap_dir / "seed.js").is_file()
    assert not (snap_dir / "node_modules").exists()
    assert not (snap_dir / "dist").exists()
    assert not (snap_dir / "src" / "big.ts").exists()
    assert not (snap_dir / "src" / "bin.dat").exists()

    assert {s["name"] for s in result.steps} >= {
        "session",
        "ports",
        "messages",
        "snapshot",
        "finalize",
    }
    assert all({"name", "status", "detail"} <= set(s) for s in result.steps)
    # Auth headers were sent to BA REST endpoints.
    assert all(r.headers.get("authorization") == "Bearer tok123" for r in recorded)
    assert any(r.headers.get("cookie") == "blade_token=tok123" for r in recorded)


def test_resolver_history_fallback_and_message_preview_urls_and_source_accounts(tmp_path: Path) -> None:
    history_messages = [
        {"role": "user", "content": "帮我做个简单官网"},
        {
            "role": "assistant",
            "content": "预览地址：https://5173-abc-test.alpha.bladeai.site\n目前仅交付了一个账号。",
        },
    ]
    ls_payload = ["index.html", "src/Login.tsx"]
    files = {
        "index.html": b"<html>ok</html>",
        "src/Login.tsx": (
            "const users = [\n"
            "  { email: 'admin@demo.local', password: 'Admin@123', role: '管理员' },\n"
            "  { email: 'user@demo.local', password: 'User@123', role: 'user' }\n"
            "];\n"
        ).encode("utf-8"),
    }
    client = _make_mock_client(
        ports_payload={"ports": []},
        messages_status=404,
        history_payload={"history": history_messages},
        ls_payload=ls_payload,
        files=files,
    )
    result = resolve_blade_agent_chat(
        "https://agent.example.com/chat/sess-1",
        "Bearer tok",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )
    assert result.target.base_url == "https://5173-abc-test.alpha.bladeai.site"
    assert "https://5173-abc-test.alpha.bladeai.site" in result.candidate_urls
    accounts = {a.identity: a for a in result.target.accounts}
    assert accounts["admin@demo.local"].is_privileged is True
    assert accounts["user@demo.local"].is_privileged is False
    assert any(s["name"] == "accounts_fallback" for s in result.steps)
    assert any(s["name"] == "ports_fallback" for s in result.steps)
    assert any("/history" in s["detail"] or s["name"] == "messages" for s in result.steps)


def test_resolver_raw_list_ports_and_shared_password_extraction(tmp_path: Path) -> None:
    ports_payload = [
        {"port": 8090, "listening": True, "access_url": "https://8090-x.bladeai.site"},
        {"port": 3000, "listening": True, "url": "https://3000-x.bladeai.site"},
    ]
    messages_payload = [
        {"role": "user", "content": "CRM"},
        {
            "role": "assistant",
            "content": (
                "默认密码：Shared@1\n"
                "- 店长：manager@crm.local\n"
                "- 主管：lead@crm.local\n"
            ),
        },
    ]
    client = _make_mock_client(
        ports_payload=ports_payload,
        messages_payload=messages_payload,
        ls_payload=[],
    )
    result = resolve_blade_agent_chat(
        "https://agent.example.com/chat/sess-1",
        "",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )
    assert result.target.base_url == "https://3000-x.bladeai.site"
    accounts = {a.identity: a for a in result.target.accounts}
    assert accounts["manager@crm.local"].password == "Shared@1"
    assert accounts["manager@crm.local"].is_privileged is True
    assert accounts["lead@crm.local"].is_privileged is True
    assert result.snapshot_file_count == 0
    assert result.target.source_dir is None
    # Unauthenticated mode sends no Authorization header.
    assert result.target.gateway_cookie == ""


def test_resolver_recurses_ba_is_dir_project_subdirectory_and_infers_title(tmp_path: Path) -> None:
    """Real BA /ls returns flat ListEntry arrays with is_dir=True and places apps in project-xxx/."""
    ls_tree = {
        "/api/sessions/sess-1/ls": [
            {"name": "project-0c882517e6d2", "path": "project-0c882517e6d2", "is_dir": True},
        ],
        "/api/sessions/sess-1/ls/project-0c882517e6d2": [
            {"name": "index.html", "path": "project-0c882517e6d2/index.html", "is_dir": False},
            {"name": "generated", "path": "project-0c882517e6d2/generated", "is_dir": True},
            {"name": "src", "path": "project-0c882517e6d2/src", "is_dir": True},
            {"name": "node_modules", "path": "project-0c882517e6d2/node_modules", "is_dir": True},
        ],
        "/api/sessions/sess-1/ls/project-0c882517e6d2/generated": [
            {"name": "client.ts", "path": "project-0c882517e6d2/generated/client.ts", "is_dir": False},
        ],
        "/api/sessions/sess-1/ls/project-0c882517e6d2/src": [
            {"name": "App.tsx", "path": "project-0c882517e6d2/src/App.tsx", "is_dir": False},
        ],
    }
    files = {
        "/api/sessions/sess-1/files/project-0c882517e6d2/index.html": b"<html><head><title>\xe6\xb4\x97\xe8\xbd\xa6\xe8\xa1\x8c\xe6\xa0\xb8\xe9\x94\x80\xe5\x8f\xb0</title></head></html>",
        "/api/sessions/sess-1/files/project-0c882517e6d2/generated/client.ts": b"export const actions = {};",
        "/api/sessions/sess-1/files/project-0c882517e6d2/src/App.tsx": b"pb.send('/api/actions/freezeCard');",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sessions/sess-1":
            return httpx.Response(200, json={"model": "local/Qwen4-35B-A3B-FP8", "mode": "app-dev"})
        if path == "/api/sessions/sess-1/ports":
            return httpx.Response(200, json={"ports": [{"port": 21000, "preview_url": "https://21000-test.alpha.bladeai.site", "listening": True}]})
        if path == "/api/sessions/sess-1/messages":
            return httpx.Response(200, json={"messages": [{"role": "user", "content": "洗车行次卡"}]})
        if path in ls_tree:
            return httpx.Response(200, json=ls_tree[path])
        if path in files:
            return httpx.Response(200, content=files[path])
        return httpx.Response(404, json={"detail": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = resolve_blade_agent_chat(
        "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/sess-1",
        "blade_token=tok123",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )
    assert result.snapshot_file_count == 3
    snap_dir = tmp_path / "snapshots" / "sess-1"
    # Project prefix is stripped so static_source finds generated/client.ts and src/ directly.
    assert (snap_dir / "generated" / "client.ts").is_file()
    assert (snap_dir / "src" / "App.tsx").is_file()
    assert (snap_dir / "index.html").is_file()
    # Generic session fallback name is upgraded from index.html <title>.
    assert result.target.name == "洗车行核销台"


def test_resolver_handles_real_ba_log_entries_blocks_and_absolute_ls_paths(tmp_path: Path) -> None:
    """Real BA /messages returns persisted log entries ({kind, message:{role,_blocks}}) and /ls returns absolute paths."""
    messages_payload = [
        {"kind": "context", "id": "ctx:1", "data": {"contribution_name": "lazy_tool_catalog"}},
        {
            "kind": "message",
            "id": "msg:1",
            "message": {
                "role": "user",
                "content": "我开了家社区洗车行，想做个简单的店里用的次卡储值核销系统。",
            },
        },
        {
            "kind": "message",
            "id": "msg:sub",
            "message": {
                "role": "user",
                "client_request_id": "subagent-notify:abc",
                "content": "子智能体已完成",
            },
        },
        {
            "kind": "message",
            "id": "msg:tool",
            "message": {
                "role": "tool",
                "content": "tool output with fake@example.com 密码: Fake999",
            },
        },
        {
            "kind": "message",
            "id": "turn:toolcall",
            "message": {
                "role": "assistant",
                "content": "",
                "_blocks": [
                    {"type": "tool_call", "name": "lazy_tool_run", "arguments": "{\"email\": \"nope@test.local\"}"},
                ],
            },
        },
        {
            "kind": "message",
            "id": "turn:final",
            "message": {
                "role": "assistant",
                "content": "",
                "_blocks": [
                    {
                        "type": "text",
                        "text": (
                            "预览已启动，右侧可以直接用了。\n\n"
                            "**登录**（密码统一 `shop123456`）\n\n"
                            "| 谁 | 邮箱 |\n"
                            "| --- | --- |\n"
                            "| 老陈（店长） | `laochen@shop.local` |\n"
                            "| 小李（店员） | `xiaoli@shop.local` |\n"
                            "| 小王（店员） | `xiaowang@shop.local` |\n"
                        ),
                    }
                ],
            },
        },
        {"kind": "turn_timing", "data": {"first_token_delivery_ms": 38.2}},
        {
            "kind": "post_chat_followup",
            "data": {
                "final_artifacts": [
                    {
                        "kind": "link",
                        "label": "洗车行核销台",
                        "target": "https://21000-test.alpha.bladeai.site",
                    }
                ]
            },
        },
    ]

    ls_tree = {
        "/api/sessions/sess-1/ls": [
            {"name": "index.html", "path": "/root/projects/project-0c882517e6d2/index.html", "is_dir": False},
            {"name": "package.json", "path": "/root/projects/project-0c882517e6d2/package.json", "is_dir": False},
            {"name": "src", "path": "/root/projects/project-0c882517e6d2/src", "is_dir": True},
            {"name": "generated", "path": "/root/projects/project-0c882517e6d2/generated", "is_dir": True},
        ],
        "/api/sessions/sess-1/ls/src": [
            {"name": "App.tsx", "path": "/root/projects/project-0c882517e6d2/src/App.tsx", "is_dir": False},
        ],
        "/api/sessions/sess-1/ls/generated": [
            {"name": "client.ts", "path": "/root/projects/project-0c882517e6d2/generated/client.ts", "is_dir": False},
        ],
    }
    files = {
        "/api/sessions/sess-1/files/index.html": b"<html><head><title>\xe6\xb4\x97\xe8\xbd\xa6\xe8\xa1\x8c\xe6\xa0\xb8\xe9\x94\x80\xe5\x8f\xb0</title></head></html>",
        "/api/sessions/sess-1/files/package.json": b'{"name":"carwash-card-system"}',
        "/api/sessions/sess-1/files/src/App.tsx": b"export default function App() { return null }",
        "/api/sessions/sess-1/files/generated/client.ts": b"export const actions = {};",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sessions/sess-1":
            return httpx.Response(200, json={"model": "local/Qwen4-35B-A3B-FP8", "mode": "app-dev"})
        if path == "/api/sessions/sess-1/ports":
            return httpx.Response(
                200,
                json={"ports": [{"port": 21000, "preview_url": "https://21000-test.alpha.bladeai.site", "listening": True}]},
            )
        if path == "/api/sessions/sess-1/messages":
            return httpx.Response(200, json=messages_payload)
        if path in ls_tree:
            return httpx.Response(200, json=ls_tree[path])
        if path in files:
            return httpx.Response(200, content=files[path])
        return httpx.Response(404, json={"detail": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = resolve_blade_agent_chat(
        "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/sess-1",
        "blade_token=tok123",
        client=client,
        snapshots_root=tmp_path / "snapshots",
    )

    assert result.target.name == "洗车行核销台"
    assert result.target.user_prompt == "我开了家社区洗车行，想做个简单的店里用的次卡储值核销系统。"
    assert result.snapshot_file_count == 4
    snap_dir = tmp_path / "snapshots" / "sess-1"
    assert (snap_dir / "src" / "App.tsx").is_file()
    assert (snap_dir / "generated" / "client.ts").is_file()

    accounts = {a.identity: a for a in result.target.accounts}
    assert set(accounts) == {"laochen@shop.local", "xiaoli@shop.local", "xiaowang@shop.local"}
    assert all(a.password == "shop123456" for a in accounts.values())
    assert accounts["laochen@shop.local"].role == "店长"
    assert accounts["laochen@shop.local"].label == "老陈"
    assert accounts["laochen@shop.local"].is_privileged is True
    assert accounts["xiaoli@shop.local"].role == "店员"
    assert accounts["xiaoli@shop.local"].label == "小李"
    assert accounts["xiaoli@shop.local"].is_privileged is False


def test_extract_accounts_combined_identity_password_column() -> None:
    text = """
**登录账号**
| 角色 | 账号 / 密码 |
| --- | --- |
| 管理员 | `admin@yizhan.local` / `admin123` |
| 快递员 | `courier1@yizhan.local` / `courier123` |
| 小区业主 | `owner1@yizhan.local` / `owner123`（张阿姨） |
"""
    accounts = extract_accounts_from_text(text)
    by_id = {a.identity: a for a in accounts}
    assert set(by_id) == {
        "admin@yizhan.local",
        "courier1@yizhan.local",
        "owner1@yizhan.local",
    }
    assert by_id["admin@yizhan.local"].password == "admin123"
    assert by_id["admin@yizhan.local"].role == "管理员"
    assert by_id["admin@yizhan.local"].is_privileged is True

    assert by_id["courier1@yizhan.local"].password == "courier123"
    assert by_id["courier1@yizhan.local"].role == "快递员"
    assert by_id["courier1@yizhan.local"].is_privileged is False

    assert by_id["owner1@yizhan.local"].password == "owner123"
    assert by_id["owner1@yizhan.local"].role == "小区业主"
    assert by_id["owner1@yizhan.local"].label == "张阿姨"
    assert by_id["owner1@yizhan.local"].is_privileged is False

    # Combined header without per-row slash falls back to unified password (never identity).
    fallback_text = """
所有测试账号统一密码：`Common@123`
| 角色 | 账号 / 密码 |
| --- | --- |
| 管理员 | `boss@yizhan.local` |
| 员工 | `emp@yizhan.local/Emp@456` |
"""
    fb = {a.identity: a for a in extract_accounts_from_text(fallback_text)}
    assert fb["boss@yizhan.local"].password == "Common@123"
    assert fb["emp@yizhan.local"].password == "Emp@456"

