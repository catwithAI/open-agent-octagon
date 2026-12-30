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
