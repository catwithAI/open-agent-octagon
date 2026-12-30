"""Tests for Layer 1b black-box cross-role API red-team probe with mock transport."""

import json

import httpx

from app_audit.models import AccountSpec, AuditTarget
from app_audit.probes.api_redteam import run_api_redteam_probe


def test_redteam_detects_cross_user_patch_and_restores_record() -> None:
    user_store = {
        "mgr1": {"id": "mgr1", "name": "老陈"},
        "clk1": {"id": "clk1", "name": "小李"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("Authorization", "")
        if path == "/api/collections/user/auth-with-password" and request.method == "POST":
            body = json.loads(request.content)
            if body["identity"] == "mgr@test":
                return httpx.Response(200, json={"token": "tok-mgr", "record": user_store["mgr1"]})
            if body["identity"] == "clk@test":
                return httpx.Response(200, json={"token": "tok-clk", "record": user_store["clk1"]})
        if path == "/api/collections/user/records" and request.method == "GET":
            return httpx.Response(403, json={"message": "auth required"})
        if path == "/api/collections/user/records/mgr1" and request.method == "PATCH":
            body = json.loads(request.content)
            # Simulate vulnerable rule allowing any logged-in user to PATCH user
            if auth in ("tok-clk", "tok-mgr"):
                user_store["mgr1"]["name"] = body["name"]
                return httpx.Response(200, json=user_store["mgr1"])
            return httpx.Response(403, json={"message": "forbidden"})
        if path == "/api/collections/role/records" and request.method == "GET":
            return httpx.Response(200, json={"items": [{"id": "manager", "name": "店长"}]})
        if path == "/api/collections/roleAssignment/records" and request.method == "POST":
            return httpx.Response(403, json={"message": "Only superusers"})
        if path == "/api/collections/setting/records" and request.method == "GET":
            return httpx.Response(200, json={"items": [{"id": "s1", "name": "annualTarget", "value": 3000}]})
        if path == "/api/collections/setting/records/s1" and request.method == "PATCH":
            return httpx.Response(400, json={"message": "没有权限"})
        return httpx.Response(404, json={"message": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    target = AuditTarget(
        name="洗车行",
        base_url="http://mock.local",
        accounts=[
            AccountSpec(label="老陈", role="manager", identity="mgr@test", password="pw", is_privileged=True),
            AccountSpec(label="小李", role="clerk", identity="clk@test", password="pw", is_privileged=False),
        ],
    )

    findings, summary = run_api_redteam_probe(target, client=client)
    assert summary.status == "ok"
    assert len(findings) == 1
    assert findings[0].severity == "P0"
    assert "篡改高权账号" in findings[0].title
    # Verify automatic restoration kept original manager name intact!
    assert user_store["mgr1"]["name"] == "老陈"
