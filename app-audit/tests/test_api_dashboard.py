"""Tests for dashboard summary, credentials API, resolver API, screenshots, and SPA serving."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app_audit import api as api_module
from app_audit.api import create_app
from app_audit.db import AuditStore
from app_audit.models import AuditTarget, Finding, TokenUsage
from app_audit.resolvers.blade_agent import ResolveResult
from app_audit.scoring import evaluate_findings

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _finding(
    id_: str,
    severity: str,
    title: str,
    *,
    dimension: str = "core_flow",
    deduction: int = 10,
    root_cause: str = "model_impl",
) -> Finding:
    return Finding(
        id=id_,
        probe="manual_or_scenario",
        severity=severity,  # type: ignore[arg-type]
        dimension=dimension,  # type: ignore[arg-type]
        title=title,
        detail="detail",
        deduction=deduction,
        root_cause=root_cause,  # type: ignore[arg-type]
    )


def _seed_store(tmp_path: Path) -> AuditStore:
    store = AuditStore(tmp_path / "audit.db")
    reports = [
        evaluate_findings(
            audit_id="a-pass",
            target_name="洗车行",
            base_url="http://127.0.0.1:21000",
            findings=[],
            agent="blade-agent",
            model="m-strong",
            mode="enterprise",
        ),
        evaluate_findings(
            audit_id="a-b",
            target_name="CRM",
            base_url="http://127.0.0.1:21001",
            findings=[
                _finding(
                    "UX-01",
                    "P1",
                    "低频非核心瑕疵",
                    dimension="no_overbuilding",
                    deduction=10,
                    root_cause="model_impl",
                )
            ],
            agent="blade-agent",
            model="m-strong",
            mode="agile",
        ),
        evaluate_findings(
            audit_id="a-c",
            target_name="洗车行",
            base_url="http://127.0.0.1:21002",
            findings=[
                _finding("UI-01", "P1", "对账漏算", deduction=10, root_cause="model_impl"),
                _finding(
                    "UI-02",
                    "P1",
                    "前端绕过客户端",
                    deduction=5,
                    dimension="zero_basic_errors",
                    root_cause="self_test_gap",
                ),
            ],
            agent="blade-agent",
            model="m-weak",
            mode="enterprise",
        ),
        evaluate_findings(
            audit_id="a-d",
            target_name="CRM",
            base_url="http://127.0.0.1:21003",
            findings=[
                _finding(
                    "SEC-01",
                    "P0",
                    "跨角色越权改店长",
                    deduction=15,
                    dimension="no_critical_bugs",
                    root_cause="blueprint_compiler",
                ),
                _finding(
                    "UI-01",
                    "P1",
                    "对账漏算",
                    deduction=10,
                    root_cause="model_impl",
                ),
            ],
            agent="blade-agent",
            model="m-weak",
            mode="enterprise",
        ),
    ]
    for r in reports:
        store.save(r)
    return store


def _write_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>SPA SHELL</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('spa')", encoding="utf-8")
    return dist


def test_dashboard_kpis_filters_top_defects_and_root_cause_distribution(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    summary = store.get_dashboard_summary()

    kpis = summary["kpis"]
    assert kpis["total"] == 4
    assert kpis["grade_a_count"] == 1
    assert kpis["grade_b_count"] == 1
    assert kpis["p0_block_count"] == 1
    assert kpis["grade_a_rate"] == 25.0
    assert kpis["scenario_count"] == 2
    assert kpis["model_count"] == 2
    assert kpis["avg_score"] == round(
        sum(item["total_score"] for item in summary["items"]) / 4, 1
    )
    assert summary["scenarios"] == ["CRM", "洗车行"]
    assert summary["models"] == ["m-strong", "m-weak"]

    # Every dashboard item carries grade_reason and Chinese conclusion fields.
    for item in summary["items"]:
        assert item["grade_reason"]
        assert item["conclusion"]
        assert item["conclusion_label"]
        assert "Verdict" not in item["conclusion_label"]
    d_item = next(item for item in summary["items"] if item["grade"] == "D")
    assert d_item["conclusion"] == "block"
    assert d_item["conclusion_label"] == "不通过 · 建议拦截"
    b_item = next(item for item in summary["items"] if item["grade"] == "B")
    assert b_item["conclusion"] == "warn"
    assert b_item["conclusion_label"] == "准生产 · 建议小范围试用"

    # Top defects grouped by title.
    top = summary["top_defects"]
    assert top[0]["title"] == "对账漏算"
    assert top[0]["hit_count"] == 2
    assert top[0]["audit_count"] == 2
    assert top[0]["severity"] == "P1"
    assert top[0]["root_cause"] == "model_impl"
    assert len(top) <= 8

    dist = summary["root_cause_distribution"]
    dist_map = {d["root_cause"]: d for d in dist}
    assert dist_map["model_impl"]["count"] == 3
    assert dist_map["model_impl"]["pct"] == round(3 / 5 * 100, 1)
    assert sum(d["count"] for d in dist) == 5

    # Filters
    filtered = store.get_dashboard_summary(grade="D")
    assert [i["audit_id"] for i in filtered["items"]] == ["a-d"]
    assert filtered["kpis"]["total"] == 1
    assert filtered["kpis"]["p0_block_count"] == 1
    # Filter option lists stay global.
    assert filtered["scenarios"] == ["CRM", "洗车行"]

    by_scenario = store.get_dashboard_summary(scenario="CRM")
    assert {i["audit_id"] for i in by_scenario["items"]} == {"a-b", "a-d"}

    by_model = store.get_dashboard_summary(model="m-weak")
    assert {i["audit_id"] for i in by_model["items"]} == {"a-c", "a-d"}

    by_q = store.get_dashboard_summary(q="对账漏算")
    assert {i["audit_id"] for i in by_q["items"]} == {"a-c", "a-d"}

    assert len(store.list_recent(limit=2)) == 2
    assert len(store.list_recent(limit=200, scenario="洗车行", model="m-weak")) == 1


def test_dashboard_api_endpoint(tmp_path: Path) -> None:
    _seed_store(tmp_path)
    app = create_app(db_path=tmp_path / "audit.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)
    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.json()
    assert data["kpis"]["total"] == 4
    assert "items" in data and "top_defects" in data
    assert client.get("/api/dashboard", params={"grade": "A"}).json()["kpis"]["total"] == 1
    assert client.get("/api/dashboard", params={"limit": 1}).json()["items"].__len__() == 1
    assert client.get("/health").status_code == 200
    # CORS header is present for local dev.
    cors = client.options(
        "/api/dashboard",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert cors.headers.get("access-control-allow-origin") == "*"


def test_credentials_store_and_api_masked_only(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    raw = "blade_token=super_secret_token_value_123456"
    saved = store.save_credential("Agent-ZT.Alpha.BladeAI.com.cn", raw, label="测试环境")
    assert saved["host"] == "agent-zt.alpha.bladeai.com.cn"
    assert raw not in str(saved)

    cred = store.get_credential("agent-zt.alpha.bladeai.com.cn")
    assert cred is not None and cred["auth_value"] == raw

    listed = store.list_credentials()
    assert len(listed) == 1
    assert set(listed[0]) == {"host", "label", "masked_preview", "updated_at"}
    assert raw not in str(listed)
    assert listed[0]["masked_preview"] != raw
    assert listed[0]["host"] == "agent-zt.alpha.bladeai.com.cn"

    app = create_app(db_path=tmp_path / "api.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)
    post = client.post(
        "/api/credentials",
        json={"host": "agent.example.com", "auth_value": raw, "label": "demo"},
    )
    assert post.status_code == 200
    assert raw not in post.text
    assert post.json()["masked_preview"]

    get_list = client.get("/api/credentials")
    assert get_list.status_code == 200
    assert raw not in get_list.text
    assert get_list.json()["items"][0]["host"] == "agent.example.com"
    assert "auth_value" not in get_list.json()["items"][0]

    delete = client.delete("/api/credentials/agent.example.com")
    assert delete.status_code == 200
    assert delete.json()["deleted"] is True
    assert client.get("/api/credentials").json()["items"] == []


def test_resolver_api_uses_saved_credential_and_saves_inline_auth(
    tmp_path: Path, monkeypatch
) -> None:
    store = AuditStore(tmp_path / "audit.db")
    raw = "blade_token=saved_token_abcdef"
    store.save_credential("agent-zt.alpha.bladeai.com.cn", raw, label="zt")
    captured: list[tuple[str, str]] = []

    def fake_resolve(chat_url: str, auth: str = "", *, snapshots_root=None, client=None):
        captured.append((chat_url, auth))
        return ResolveResult(
            target=AuditTarget(
                name="解析目标",
                base_url="https://21000-abc.bladeai.site",
                agent="blade-agent",
                model="m1",
                mode="enterprise",
                session_id="sess-1",
                gateway_cookie="blade_token=saved_token_abcdef",
            ),
            host="agent-zt.alpha.bladeai.com.cn",
            session_id="sess-1",
            candidate_urls=["https://21000-abc.bladeai.site"],
            snapshot_file_count=0,
            steps=[{"name": "parse_url", "status": "ok", "detail": "ok"}],
            warnings=[],
        )

    monkeypatch.setattr(api_module, "resolve_blade_agent_chat", fake_resolve)
    app = create_app(db_path=tmp_path / "audit.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)

    resp = client.post(
        "/api/resolvers/blade-agent",
        json={
            "chat_url": "https://agent-zt.alpha.bladeai.com.cn/p/3/chat/sess-1",
            "credential_host": "agent-zt.alpha.bladeai.com.cn",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["target"]["name"] == "解析目标"
    assert captured[-1][1] == raw

    # Inline auth + save_credential persists under the chat host.
    inline = "Bearer inline_pat_token"
    resp2 = client.post(
        "/api/resolvers/blade-agent",
        json={
            "chat_url": "https://new-host.example.com/chat/sess-2",
            "auth": inline,
            "save_credential": True,
            "credential_label": "inline",
        },
    )
    assert resp2.status_code == 200
    assert captured[-1][1] == inline
    saved = store.get_credential("new-host.example.com")
    assert saved is not None and saved["auth_value"] == inline

    # Unknown saved credential host is a clean 404; invalid URL is 400.
    assert (
        client.post(
            "/api/resolvers/blade-agent",
            json={
                "chat_url": "https://agent-zt.alpha.bladeai.com.cn/chat/sess-1",
                "credential_host": "missing.example.com",
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/resolvers/blade-agent",
            json={"chat_url": "not-a-chat-url"},
        ).status_code
        == 400
    )


def test_audit_uses_saved_credential_and_writes_to_audit_id_dir(
    tmp_path: Path, monkeypatch
) -> None:
    store = AuditStore(tmp_path / "audit.db")
    raw = "blade_token=fallback_cookie_token"
    store.save_credential("preview.example.com", raw)
    captured_targets: list[AuditTarget] = []

    def fake_run(target: AuditTarget, *, out_root=None, audit_id=None, **kwargs):
        captured_targets.append(target)
        out_dir = Path(out_root) / str(audit_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        return evaluate_findings(
            audit_id=str(audit_id),
            target_name=target.name,
            base_url=target.base_url,
            findings=[],
            agent=target.agent,
            model=target.model,
            mode=target.mode,
            session_id=target.session_id,
        )

    monkeypatch.setattr(api_module, "run_audit", fake_run)
    app = create_app(db_path=tmp_path / "audit.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)
    resp = client.post(
        "/api/audits",
        json={
            "name": "target",
            "base_url": "https://preview.example.com",
            "agent": "blade-agent",
            "model": "m",
            "mode": "enterprise",
            "run_browser": False,
            "run_api_redteam": False,
            "run_static": False,
        },
    )
    assert resp.status_code == 200, resp.text
    aid = resp.json()["audit_id"]
    assert captured_targets[0].gateway_cookie == "blade_token=fallback_cookie_token"
    assert (tmp_path / "reports" / aid).is_dir()
    assert not (tmp_path / "reports" / "target").exists()


def test_token_usage_persists_through_audit_and_dashboard_apis(
    tmp_path: Path, monkeypatch
) -> None:
    def fake_run(target: AuditTarget, *, out_root=None, audit_id=None, **kwargs):
        return evaluate_findings(
            audit_id=str(audit_id),
            target_name=target.name,
            base_url=target.base_url,
            findings=[],
            agent=target.agent,
            model=target.model,
            mode=target.mode,
            session_id=target.session_id,
            token_usage=target.token_usage,
        )

    monkeypatch.setattr(api_module, "run_audit", fake_run)
    app = create_app(db_path=tmp_path / "audit.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)

    created: list[tuple[str, int]] = []
    for idx, total in enumerate((100000, 200000), 1):
        resp = client.post(
            "/api/audits",
            json={
                "name": f"target-{idx}",
                "base_url": f"https://target-{idx}.example.com",
                "agent": "blade-agent",
                "model": "m",
                "mode": "enterprise",
                "run_browser": False,
                "run_api_redteam": False,
                "run_static": False,
                "token_usage": TokenUsage(
                    prompt_tokens=total - 40000,
                    completion_tokens=40000,
                    total_tokens=total,
                    complete=idx == 1,
                    cache_hit_ratio=0.5,
                    model_requests=5,
                    subagent_runs=1,
                    duration_ms=1234,
                    main_total_tokens=total - 10000,
                    subagent_total_tokens=10000,
                ).model_dump(),
            },
        )
        assert resp.status_code == 200, resp.text
        created.append((resp.json()["audit_id"], total))

    for aid, total in created:
        detail = client.get(f"/api/audits/{aid}")
        assert detail.status_code == 200
        payload = detail.json()
        assert payload["token_usage"]["total_tokens"] == total
        assert payload["token_usage"]["prompt_tokens"] == total - 40000
        assert payload["token_usage"]["completion_tokens"] == 40000
        assert payload["token_usage"]["cache_hit_ratio"] == 0.5

    listed = client.get("/api/audits").json()["items"]
    assert len(listed) == 2
    by_id = {item["audit_id"]: item for item in listed}
    for aid, total in created:
        assert by_id[aid]["token_usage"]["total_tokens"] == total
        assert by_id[aid]["total_tokens"] == total

    dashboard = client.get("/api/dashboard").json()
    assert dashboard["kpis"]["token_audit_count"] == 2
    assert dashboard["kpis"]["total_tokens_sum"] == 300000
    assert dashboard["kpis"]["avg_tokens"] == 150000
    dash_by_id = {item["audit_id"]: item for item in dashboard["items"]}
    for aid, total in created:
        assert dash_by_id[aid]["token_usage"]["total_tokens"] == total
        assert dash_by_id[aid]["total_tokens"] == total


def test_screenshot_endpoint_serving_and_traversal_rejection(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    audit_id = "a-pass"
    assert store.get(audit_id) is not None
    screens = tmp_path / "reports" / audit_id / "screens"
    screens.mkdir(parents=True)
    (screens / "step-1.png").write_bytes(PNG_1X1)
    outside = tmp_path / "reports" / "secret.png"
    outside.write_bytes(PNG_1X1)

    app = create_app(db_path=tmp_path / "audit.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)

    ok = client.get(f"/api/audits/{audit_id}/screens/step-1.png")
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("image/png")
    assert ok.content == PNG_1X1

    assert client.get(f"/api/audits/{audit_id}/screens/missing.png").status_code == 404
    assert client.get(f"/api/audits/{audit_id}/screens/evil.txt").status_code in (400, 404)
    assert (
        client.get(f"/api/audits/{audit_id}/screens/..%2Fsecret.png").status_code
        in (400, 404)
    )
    assert (
        client.get(f"/api/audits/{audit_id}/screens/%2e%2e%2fsecret.png").status_code
        in (400, 404)
    )
    assert (
        client.get(f"/api/audits/{audit_id}/screens/..%5Csecret.png").status_code
        in (400, 404)
    )
    # Nonexistent audit still returns 404, not arbitrary file access.
    assert client.get("/api/audits/nope/screens/step-1.png").status_code == 404


def test_spa_static_assets_and_history_fallback(tmp_path: Path) -> None:
    dist = _write_dist(tmp_path)
    app = create_app(
        db_path=tmp_path / "audit.db",
        artifacts_root=tmp_path / "reports",
        web_dist_dir=dist,
    )
    client = TestClient(app)

    root = client.get("/")
    assert root.status_code == 200
    assert "SPA SHELL" in root.text

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text

    spa_route = client.get("/dashboard/audits/abc")
    assert spa_route.status_code == 200
    assert "SPA SHELL" in spa_route.text

    assert client.get("/api/does-not-exist").status_code == 404
    assert client.get("/health").json()["status"] == "ok"
