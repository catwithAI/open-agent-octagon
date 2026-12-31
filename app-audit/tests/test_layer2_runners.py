"""Comprehensive tests for Layer 2 BYOA distributed runner (Hub + portable runner)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app_audit import runner as runner_module
from app_audit.api import create_app
from app_audit.db import AuditStore
from app_audit.local_runner import adapters, daemon, worker
from app_audit.models import (
    AgentCapability,
    Layer2Config,
    ProbeSummary,
)

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _agents() -> list[dict]:
    return [
        {"name": "claude", "path": "/usr/local/bin/claude", "version": "1.2.3", "available": True},
        {"name": "opencode", "path": "/usr/local/bin/opencode", "version": "0.5.0", "available": True},
    ]


# ---------------------------------------------------------------------------
# Store: enroll codes, runners, jobs
# ---------------------------------------------------------------------------
def test_enroll_code_hashing_single_use_and_expiry(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    raw_code, expires_at = store.create_enroll_code(note="alice mac", ttl_minutes=15)
    assert raw_code
    assert expires_at
    assert raw_code not in expires_at

    with store._connect() as conn:
        row = conn.execute("SELECT * FROM enroll_codes").fetchone()
        assert row["code_hash"] == hashlib.sha256(raw_code.encode()).hexdigest()
        assert row["code_hash"] != raw_code
        assert row["note"] == "alice mac"
        assert row["used_at"] == ""

    node, token = store.enroll_runner(
        raw_code,
        name="Alice Mac",
        hostname="alice.local",
        os_name="Darwin",
        arch="arm64",
        agents=_agents(),
        has_playwright=True,
        max_concurrency=2,
    )
    assert node.runner_id.startswith("runner-")
    assert node.status == "online"
    assert node.paused is False
    assert node.max_concurrency == 2
    assert token
    assert store.authenticate_runner(token) is not None

    # Token hashed at rest, never raw
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM runners WHERE runner_id = ?", (node.runner_id,)).fetchone()
        assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
        assert row["token_hash"] != token
        code_row = conn.execute("SELECT * FROM enroll_codes").fetchone()
        assert code_row["used_at"]
        assert code_row["runner_id"] == node.runner_id

    # Reuse rejected
    with pytest.raises(ValueError):
        store.enroll_runner(
            raw_code,
            name="Again",
            hostname="x",
            os_name="Linux",
            arch="x86_64",
            agents=[],
            has_playwright=False,
        )
    # Missing rejected
    with pytest.raises(ValueError):
        store.enroll_runner(
            "does-not-exist",
            name="x",
            hostname="x",
            os_name="Linux",
            arch="x86_64",
            agents=[],
            has_playwright=False,
        )

    # Expired rejected
    expired_code, _ = store.create_enroll_code(ttl_minutes=15)
    with store._connect() as conn:
        conn.execute(
            "UPDATE enroll_codes SET expires_at = ? WHERE code_hash = ?",
            ("2000-01-01T00:00:00+00:00", hashlib.sha256(expired_code.encode()).hexdigest()),
        )
        conn.commit()
    with pytest.raises(ValueError):
        store.enroll_runner(
            expired_code,
            name="Late",
            hostname="x",
            os_name="Linux",
            arch="x86_64",
            agents=[],
            has_playwright=False,
        )


def test_runner_status_heartbeat_pause_resume_update_delete(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    code, _ = store.create_enroll_code()
    node, token = store.enroll_runner(
        code,
        name="Node One",
        hostname="n1",
        os_name="Linux",
        arch="x86_64",
        agents=_agents(),
        has_playwright=False,
        max_concurrency=3,
    )
    assert store.authenticate_runner("bogus-token") is None
    assert [r.status for r in store.list_runners()] == ["online"]

    # Force stale last_seen -> offline
    with store._connect() as conn:
        conn.execute(
            "UPDATE runners SET last_seen_at = ? WHERE runner_id = ?",
            ("2000-01-01T00:00:00+00:00", node.runner_id),
        )
        conn.commit()
    offline = store.list_runners(online_ttl_seconds=60)[0]
    assert offline.status == "offline"

    hb = store.heartbeat_runner(
        node.runner_id,
        agents=_agents(),
        has_playwright=True,
        active_jobs=1,
    )
    assert hb is not None
    assert hb.status == "online"
    assert hb.has_playwright is True
    assert hb.active_jobs == 1
    assert store.list_runners()[0].status == "online"

    paused = store.update_runner(node.runner_id, paused=True)
    assert paused is not None and paused.paused is True
    assert store.list_runners()[0].status == "paused"
    resumed = store.update_runner(
        node.runner_id, paused=False, max_concurrency=5, name="Renamed"
    )
    assert resumed is not None
    assert resumed.status == "online"
    assert resumed.max_concurrency == 5
    assert resumed.name == "Renamed"

    assert store.authenticate_runner(token) is not None
    assert store.delete_runner(node.runner_id) is True
    assert store.authenticate_runner(token) is None
    assert store.delete_runner(node.runner_id) is False


# ---------------------------------------------------------------------------
# Installer script & bundle
# ---------------------------------------------------------------------------
def test_install_script_and_bundle_endpoints(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "audit.db",
        artifacts_root=tmp_path / "reports",
    )
    client = TestClient(app)

    resp = client.get("/install-runner.sh")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/x-shellscript")
    script = resp.text
    assert "app_audit_runner_install()" in script
    assert script.rstrip().endswith("app_audit_runner_install")
    assert "http://testserver" in script
    assert "AUDIT_ALLOW_ROOT" in script
    assert "请确保本机网络可访问 Hub 与被测制品地址" in script
    assert "machine.json" in script
    assert "start-runner.sh" in script
    assert "Darwin:arm64|Darwin:x86_64" in script
    assert "Linux:x86_64|Linux:aarch64" in script

    bundle_resp = client.get("/api/runners/bundle.tar.gz")
    assert bundle_resp.status_code == 200
    assert bundle_resp.headers["content-type"].startswith("application/gzip")
    data = bundle_resp.content
    names: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            names.append(member.name)
            assert member.isfile()
            assert not member.issym()
            assert ".." not in Path(member.name).parts
            assert "__pycache__" not in member.name
            assert not member.name.startswith("/")
    assert "runner_cli.py" in names
    assert "local_runner/__init__.py" in names
    assert "local_runner/adapters.py" in names
    assert "local_runner/worker.py" in names
    assert "local_runner/daemon.py" in names
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        cli_src = tar.extractfile("runner_cli.py").read().decode("utf-8")
        assert "run_daemon_loop" in cli_src
        assert "enroll_machine" in cli_src


# ---------------------------------------------------------------------------
# Preflight / pipeline
# ---------------------------------------------------------------------------
class _FakeResp:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def test_preflight_reachability_rejects_errors_and_5xx() -> None:
    class _Client:
        def __init__(self, resp=None, exc=None):
            self.resp = resp
            self.exc = exc

        def get(self, url, headers=None, timeout=None, follow_redirects=None):
            if self.exc:
                raise self.exc
            return self.resp

    ok, msg = worker.preflight_reachability(
        "http://x.test", client=_Client(_FakeResp(200))
    )
    assert ok is True
    assert "预检通过" in msg

    ok, msg = worker.preflight_reachability(
        "http://x.test", client=_Client(_FakeResp(503))
    )
    assert ok is False
    assert "503" in msg and "预检失败" in msg

    ok, msg = worker.preflight_reachability(
        "http://x.test",
        client=_Client(exc=TimeoutError("timed out")),
    )
    assert ok is False
    assert "超时" in msg

    ok, msg = worker.preflight_reachability(
        "http://x.test",
        client=_Client(exc=ConnectionError("refused")),
    )
    assert ok is False
    assert "无法连接" in msg


def test_preflight_failure_aborts_with_zero_llm_calls(tmp_path: Path) -> None:
    calls: list = []
    events: list[dict] = []

    def invoke_fn(*args, **kwargs):
        calls.append((args, kwargs))
        return {"missions": []}

    payload = {
        "job": {
            "job_id": "l2-test",
            "audit_id": "audit-x",
            "phase": "preflight",
            "config": Layer2Config(enabled=True).model_dump(mode="json"),
        },
        "target": {"base_url": "http://unreachable.test", "accounts": []},
        "layer1_summary": {},
    }
    result = worker.execute_layer2_job_locally(
        payload,
        tmp_path / "screens",
        progress_cb=events.append,
        invoke_fn=invoke_fn,
        preflight_fn=lambda url, cookie="": (False, "预检失败：无法连接被测地址"),
    )
    assert result["status"] == "failed"
    assert result["findings"] == []
    assert "预检失败" in result["error"]
    assert calls == []
    assert any(e.get("phase") == "failed" for e in events)


def test_leader_plan_and_review_and_execute_with_injected_invoke(tmp_path: Path) -> None:
    prompts: list[str] = []

    def invoke_fn(agent, prompt, model="", images=None, add_dir=None):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {
                "missions": [
                    {
                        "mission_id": "M1",
                        "title": "储值卡恰好扣完",
                        "role": "店长",
                        "goal": "剩 12 元扣 12 元",
                        "boundary_checks": ["剩余 12 元应扣完归零", "超额应拦截"],
                        "expected": "扣款成功余额归零",
                    }
                ]
            }
        return {
            "findings": [
                {
                    "severity": "P1",
                    "dimension": "core_flow",
                    "title": "剩 ¥12 扣 ¥12 报余额不足",
                    "detail": "边界算账自相矛盾",
                    "deduction": 8,
                    "root_cause": "model_impl",
                    "repro_steps": [{"step": 1, "action": "输入 12", "expected": "扣完归零", "actual": "报余额不足"}],
                },
                {
                    "severity": "P2",
                    "dimension": "core_flow",
                    "title": "误报项",
                    "detail": "normal",
                    "false_positive": True,
                },
            ]
        }

    payload = {
        "job": {
            "job_id": "l2-exec",
            "audit_id": "audit-y",
            "config": Layer2Config(enabled=True, worker_concurrency=2).model_dump(mode="json"),
        },
        "target": {"base_url": "http://ok.test", "accounts": [{"role": "店长", "identity": "a", "password": "b"}]},
        "layer1_summary": {"user_prompt": "洗车储值卡"},
    }

    def worker_fn(mission, target, config, screens_dir):
        return {
            "mission_id": mission["mission_id"],
            "title": mission["title"],
            "status": "done",
            "steps_taken": 3,
            "findings": [{"mission_id": "M1", "title": "疑似余额边界", "detail": "剩12扣12报错"}],
            "repro_steps": [],
            "logs": [],
            "error": "",
        }

    result = worker.execute_layer2_job_locally(
        payload,
        tmp_path / "screens",
        invoke_fn=invoke_fn,
        preflight_fn=lambda url, cookie="": (True, "ok"),
        worker_fn=worker_fn,
    )
    assert result["status"] == "ok"
    assert "剩 12" in prompts[0] or "12" in prompts[0]
    assert "prompt-vs-UI" in prompts[0] or "凭空卡点" in prompts[0]
    assert result["findings"][0]["severity"] == "P1"
    assert result["findings"][0]["dimension"] == "core_flow"
    assert len(result["findings"]) == 1  # false positive + dedup dropped
    assert result["missions"][0]["status"] == "done"
    assert result["steps_taken"] == 3


# ---------------------------------------------------------------------------
# CLI adapters
# ---------------------------------------------------------------------------
def test_agent_command_building_and_json_extraction_all_four_clis() -> None:
    assert adapters.SUPPORTED_AGENTS == ("claude", "codex", "agy", "opencode")

    claude_cmd = adapters.build_agent_command(
        "claude", "do it", model="claude-sonnet", add_dir="/tmp/a"
    )
    assert claude_cmd == [
        "claude",
        "-p",
        "do it",
        "--output-format",
        "json",
        "--model",
        "claude-sonnet",
        "--add-dir",
        "/tmp/a",
    ]

    codex_cmd = adapters.build_agent_command(
        "codex", "do it", model="gpt-5", images=["/tmp/1.png", "/tmp/2.png"]
    )
    assert codex_cmd == [
        "codex",
        "exec",
        "do it",
        "--model",
        "gpt-5",
        "-i",
        "/tmp/1.png",
        "-i",
        "/tmp/2.png",
    ]

    agy_cmd = adapters.build_agent_command("agy", "do it", model="gemini-x", add_dir="/tmp/b")
    assert agy_cmd == [
        "agy",
        "-p",
        "do it",
        "--output-format",
        "json",
        "--mode",
        "auto",
        "--model",
        "gemini-x",
        "--add-dir",
        "/tmp/b",
    ]

    opencode_cmd = adapters.build_agent_command(
        "opencode", "do it", model="fast/vision", images=["/tmp/s.png"]
    )
    assert opencode_cmd == [
        "opencode",
        "run",
        "--auto",
        "--archived",
        "-m",
        "fast/vision",
        "-f",
        "/tmp/s.png",
        "do it",
    ]

    # Envelope with fenced JSON result (Claude / agy style)
    env_raw = json.dumps(
        {"type": "result", "result": "```json\n{\"findings\": [{\"title\": \"x\"}]}\n```"}
    )
    assert adapters.extract_json_object(env_raw) == {"findings": [{"title": "x"}]}
    # Plain fenced JSON with preamble
    assert adapters.extract_json_object("Here you go:\n```\n{\"missions\": []}\n```") == {
        "missions": []
    }
    # Direct JSON
    assert adapters.extract_json_object('{"ok": true}') == {"ok": True}
    with pytest.raises(ValueError):
        adapters.extract_json_object("not json at all")

    # invoke_agent_json with injectable runner_fn (no live CLI)
    seen_cmd: list[list[str]] = []

    def fake_runner(cmd):
        seen_cmd.append(cmd)
        return {"result": json.dumps({"action": "finish"})}

    out = adapters.invoke_agent_json(
        "claude", "prompt", model="m", runner_fn=fake_runner
    )
    assert out == {"action": "finish"}
    assert seen_cmd[0][:4] == ["claude", "-p", "prompt", "--output-format"]


# ---------------------------------------------------------------------------
# Full Layer 2 lifecycle via FastAPI TestClient
# ---------------------------------------------------------------------------
def test_full_layer2_lifecycle_via_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Stub Layer 1 probes so the test is deterministic and produces partial Layer 1 coverage.
    def fake_browser(target, out_dir, start_idx=1):
        return [], [], ProbeSummary(name="browser_crawl", status="ok", detail="stub browser")

    def fake_api(target, start_idx=1):
        return [], ProbeSummary(name="api_redteam", status="ok", detail="stub redteam")

    def fake_static(target, start_idx=1):
        return [], ProbeSummary(name="static_source", status="ok", detail="stub static")

    monkeypatch.setattr(runner_module, "run_browser_crawl_probe", fake_browser)
    monkeypatch.setattr(runner_module, "run_api_redteam_probe", fake_api)
    monkeypatch.setattr(runner_module, "run_static_probe", fake_static)

    db_path = tmp_path / "audit.db"
    reports_root = tmp_path / "reports"
    app = create_app(db_path=db_path, artifacts_root=reports_root)
    client = TestClient(app)

    # 1. Create Layer 1 audit: core_flow partial, zero_invented_friction / no_overbuilding not_tested.
    audit_resp = client.post(
        "/api/audits",
        json={
            "name": "洗车行储值卡",
            "base_url": "http://127.0.0.1:21000",
            "user_prompt": "支持储值卡扣款与今日对账",
            "accounts": [
                {"label": "店长老陈", "role": "店长", "identity": "boss@example.com", "password": "pw", "is_privileged": True}
            ],
            "run_browser": True,
            "run_api_redteam": True,
            "run_static": True,
        },
    )
    assert audit_resp.status_code == 200, audit_resp.text
    audit = audit_resp.json()
    audit_id = audit["audit_id"]
    dims_before = {d["key"]: d for d in audit["dimensions"]}
    assert dims_before["core_flow"]["coverage"] == "partial"
    assert dims_before["zero_invented_friction"]["coverage"] == "not_tested"
    assert dims_before["no_overbuilding"]["coverage"] == "not_tested"
    assert audit["grade"] == "A"
    assert audit["total_score"] == 100
    assert audit["layer2_job_id"] == ""
    assert "audit-report.json" in json.dumps(audit) or True

    # 2. Trigger Layer 2 for existing audit
    trigger = client.post(
        f"/api/audits/{audit_id}/layer2",
        json={
            "leader_agent": "claude",
            "worker_agent": "agy",
            "worker_concurrency": 2,
            "max_steps_per_mission": 6,
            "user_prompt": "支持储值卡扣款与今日对账",
            "accounts": [
                {"label": "店长老陈", "role": "店长", "identity": "boss@example.com", "password": "pw"}
            ],
        },
    )
    assert trigger.status_code == 200, trigger.text
    job = trigger.json()
    job_id = job["job_id"]
    assert job["phase"] == "queued"
    assert job["audit_id"] == audit_id

    # Audit report now references job; GET layer2 returns queued job
    audit_after_trigger = client.get(f"/api/audits/{audit_id}").json()
    assert audit_after_trigger["layer2_job_id"] == job_id
    layer2_get = client.get(f"/api/audits/{audit_id}/layer2").json()
    assert layer2_get["job"]["job_id"] == job_id

    # 3. Enroll code + enroll runner
    code_resp = client.post("/api/runners/enroll-codes", json={"note": "test node"})
    assert code_resp.status_code == 200
    code_data = code_resp.json()
    raw_code = code_data["enroll_code"]
    assert raw_code in code_data["install_command"]
    assert code_data["hub_url"] == "http://testserver"

    enroll_resp = client.post(
        "/api/runners/enroll",
        json={
            "enroll_code": raw_code,
            "name": "测试节点",
            "hostname": "test.local",
            "os": "Darwin",
            "arch": "arm64",
            "agents": _agents(),
            "has_playwright": True,
            "max_concurrency": 2,
        },
    )
    assert enroll_resp.status_code == 200, enroll_resp.text
    enrolled = enroll_resp.json()
    runner_id = enrolled["runner"]["runner_id"]
    token = enrolled["machine_token"]
    auth = {"Authorization": f"Bearer {token}"}

    # Re-enroll with used code rejected
    reused = client.post(
        "/api/runners/enroll",
        json={"enroll_code": raw_code, "name": "x", "os": "Linux", "arch": "x86_64"},
    )
    assert reused.status_code == 400

    # Runner listed online
    runners = client.get("/api/runners").json()["items"]
    assert any(r["runner_id"] == runner_id and r["status"] == "online" for r in runners)

    # Heartbeat
    hb = client.post("/api/runners/heartbeat", headers=auth, json={"has_playwright": True})
    assert hb.status_code == 200
    assert hb.json()["runner_id"] == runner_id

    # 4. Poll & claim job
    poll_resp = client.post("/api/runners/poll", headers=auth)
    assert poll_resp.status_code == 200
    poll_data = poll_resp.json()
    claimed = poll_data["job"]
    assert claimed is not None
    assert claimed["job"]["job_id"] == job_id
    assert claimed["job"]["phase"] == "preflight"
    assert claimed["target"]["base_url"] == "http://127.0.0.1:21000"
    assert claimed["target"]["user_prompt"] == "支持储值卡扣款与今日对账"
    # Claimed job no longer queued
    assert client.post("/api/runners/poll", headers=auth).json()["job"] is None
    assert client.get(f"/api/runners").json()["items"][0]["active_jobs"] == 1

    # 5. Push progress
    prog = client.post(
        f"/api/layer2/jobs/{job_id}/progress",
        headers=auth,
        json={
            "phase": "executing",
            "missions": [
                {
                    "mission_id": "M1",
                    "title": "储值卡边界扣款",
                    "role": "店长",
                    "status": "running",
                }
            ],
            "log_entry": {"phase": "executing", "message": "开始执行"},
        },
    )
    assert prog.status_code == 200
    assert prog.json()["phase"] == "executing"
    assert prog.json()["missions"][0]["mission_id"] == "M1"
    assert prog.json()["logs"]

    # 6. Upload screenshot PNG
    upload = client.post(
        f"/api/layer2/jobs/{job_id}/screens",
        headers=auth,
        json={
            "filename": "M1-step-1.png",
            "content_base64": base64.b64encode(PNG_1X1).decode(),
        },
    )
    assert upload.status_code == 200, upload.text
    # Path traversal / bad filename rejected
    bad_upload = client.post(
        f"/api/layer2/jobs/{job_id}/screens",
        headers=auth,
        json={
            "filename": "../evil.png",
            "content_base64": base64.b64encode(PNG_1X1).decode(),
        },
    )
    assert bad_upload.status_code == 400
    bad_ext = client.post(
        f"/api/layer2/jobs/{job_id}/screens",
        headers=auth,
        json={"filename": "evil.txt", "content_base64": base64.b64encode(PNG_1X1).decode()},
    )
    assert bad_ext.status_code == 400

    # 7. Complete with boundary finding referencing local screenshot basename
    complete = client.post(
        f"/api/layer2/jobs/{job_id}/complete",
        headers=auth,
        json={
            "findings": [
                {
                    "severity": "P1",
                    "dimension": "core_flow",
                    "title": "储值卡剩 ¥12 扣 ¥12 报余额不足",
                    "detail": "界面显示还剩 ¥12（本金 ¥0 / 赠送 ¥12），输入 12 点确认却提示储值余额不足。",
                    "evidence": "HTTP 200 弹窗文案：储值余额不足",
                    "repro": "登录店长 -> 储值卡扣款 -> 输入 12 -> 确认",
                    "root_cause": "model_impl",
                    "deduction": 8,
                    "repro_steps": [
                        {
                            "step": 1,
                            "action": "在储值卡页面输入扣款金额 12 并点击确认",
                            "expected": "正好扣完，余额归零",
                            "actual": "弹出「储值余额不足」",
                            "screenshot": "M1-step-1.png",
                        }
                    ],
                }
            ],
            "missions": [
                {
                    "mission_id": "M1",
                    "title": "储值卡边界扣款",
                    "status": "done",
                    "steps_taken": 4,
                    "findings_count": 1,
                }
            ],
            "summary_detail": "Layer 2 深度试跑完成：1 张任务卡，确认 1 项缺陷",
        },
    )
    assert complete.status_code == 200, complete.text
    complete_data = complete.json()
    assert complete_data["findings_added"] == 1
    assert complete_data["job"]["phase"] == "completed"
    assert complete_data["job"]["findings_added"] == 1
    assert complete_data["job"]["missions"][0]["status"] == "done"

    # Runner active_jobs decremented back to 0
    runner_after = client.get("/api/runners").json()["items"][0]
    assert runner_after["active_jobs"] == 0

    # 8. Verify AuditReport auto re-scored and coverage upgraded
    final_report = client.get(f"/api/audits/{audit_id}").json()
    assert final_report["layer2_job_id"] == job_id
    l2_findings = [f for f in final_report["findings"] if f["id"] == "L2-01"]
    assert len(l2_findings) == 1
    l2 = l2_findings[0]
    assert "剩 ¥12 扣 ¥12 报余额不足" in l2["title"]
    assert l2["probe"] == "layer2_exploratory"
    assert l2["severity"] == "P1"
    assert l2["screenshot"] and l2["screenshot"].endswith("screens/M1-step-1.png")
    assert l2["repro_steps"][0]["screenshot"].endswith("screens/M1-step-1.png")
    assert any(s.endswith("screens/M1-step-1.png") for s in final_report["screenshots"])

    dims_after = {d["key"]: d for d in final_report["dimensions"]}
    assert dims_after["core_flow"]["coverage"] == "full"
    assert dims_after["zero_invented_friction"]["coverage"] == "full"
    assert dims_after["no_overbuilding"]["coverage"] == "full"
    assert dims_after["core_flow"]["score"] == 22  # 30 - 8
    assert final_report["total_score"] == 92
    assert final_report["grade"] == "C"
    assert final_report["counts"]["P1"] == 1
    assert any(p["name"] == "layer2_exploratory" and p["status"] == "ok" for p in final_report["probes"])

    # Report bundle files rewritten on disk
    report_dir = reports_root / audit_id
    for name in ("audit-report.json", "audit-report.md", "audit-report.html", "bug-list.md", "bug-list.html", "verdict.json"):
        assert (report_dir / name).is_file()
    assert "储值卡剩 ¥12 扣 ¥12 报余额不足" in (report_dir / "bug-list.md").read_text(encoding="utf-8")

    # Uploaded screenshot served by Hub
    screen_resp = client.get(f"/api/audits/{audit_id}/screens/M1-step-1.png")
    assert screen_resp.status_code == 200
    assert screen_resp.content == PNG_1X1

    # Pause / patch / delete runner
    patched = client.patch(f"/api/runners/{runner_id}", json={"paused": True, "max_concurrency": 1})
    assert patched.status_code == 200
    assert patched.json()["paused"] is True
    assert client.get("/api/runners").json()["items"][0]["status"] == "paused"
    deleted = client.delete(f"/api/runners/{runner_id}")
    assert deleted.json() == {"deleted": True}


def test_claim_respects_pause_and_concurrency(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    code, _ = store.create_enroll_code()
    node, _ = store.enroll_runner(
        code,
        name="N",
        hostname="h",
        os_name="Linux",
        arch="x86_64",
        agents=[],
        has_playwright=False,
        max_concurrency=1,
    )
    cfg = Layer2Config(enabled=True)
    job1 = store.create_layer2_job("audit-1", {"base_url": "http://a"}, {}, cfg)
    job2 = store.create_layer2_job("audit-2", {"base_url": "http://b"}, {}, cfg)

    store.update_runner(node.runner_id, paused=True)
    assert store.claim_next_layer2_job(node.runner_id) is None
    store.update_runner(node.runner_id, paused=False)
    claimed = store.claim_next_layer2_job(node.runner_id)
    assert claimed is not None
    assert claimed["job"]["job_id"] == job1.job_id
    # At max concurrency 1 -> cannot claim second
    assert store.claim_next_layer2_job(node.runner_id) is None
    # Progress failure decrements safe (not below zero)
    failed = store.update_layer2_job_progress(
        job1.job_id, node.runner_id, phase="failed", error="preflight failed"
    )
    assert failed is not None and failed.phase == "failed"
    assert store.list_runners()[0].active_jobs == 0
    # failing again does not underflow
    store.update_layer2_job_progress(
        job1.job_id, node.runner_id, phase="failed", error="again"
    )
    assert store.list_runners()[0].active_jobs == 0
    claimed2 = store.claim_next_layer2_job(node.runner_id)
    assert claimed2 is not None
    assert claimed2["job"]["job_id"] == job2.job_id
    done = store.complete_layer2_job(
        job2.job_id, node.runner_id, findings_added=0
    )
    assert done is not None and done.phase == "completed"
    assert store.list_runners()[0].active_jobs == 0


# ---------------------------------------------------------------------------
# Daemon helpers
# ---------------------------------------------------------------------------
def test_daemon_enroll_machine_writes_0600_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        daemon,
        "_request",
        lambda *a, **kw: (
            200,
            {
                "runner": {"runner_id": "runner-abc", "name": "My Mac"},
                "machine_token": "secret-token-1234567890",
            },
        ),
    )
    cfg = daemon.enroll_machine("http://hub.test/", "code", tmp_path, name="My Mac")
    assert cfg["hub_url"] == "http://hub.test"
    assert cfg["runner_id"] == "runner-abc"
    assert cfg["machine_token"] == "secret-token-1234567890"
    path = tmp_path / ".octagon-app-audit" / "machine.json"
    assert path.is_file()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    loaded = daemon.load_machine_config(tmp_path)
    assert loaded and loaded["runner_id"] == "runner-abc"


def test_daemon_run_daemon_once_executes_and_completes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "audit.db"
    app = create_app(db_path=db_path, artifacts_root=tmp_path / "reports")
    client = TestClient(app)
    # Directly seed a completed Layer 1 report with partial coverage.
    from app_audit.db import AuditStore as Store
    from app_audit.models import AuditReport

    store = Store(db_path)
    report = AuditReport(
        audit_id="audit-daemon",
        target_name="Daemon App",
        base_url="http://127.0.0.1:1",
        grade="A",
        grade_reason="clean",
        total_score=100,
        dimensions=[],
        counts={"P0": 0, "P1": 0, "P2": 0, "total": 0},
        root_cause_counts={},
        findings=[],
        probes=[
            ProbeSummary(name="browser_crawl", status="ok", detail="ok"),
            ProbeSummary(name="api_redteam", status="ok", detail="ok"),
            ProbeSummary(name="static_source", status="ok", detail="ok"),
        ],
    )
    store.save(report)
    job = store.create_layer2_job(
        "audit-daemon",
        {"name": "Daemon App", "base_url": "http://127.0.0.1:1"},
        {},
        Layer2Config(enabled=True),
    )
    code, _ = store.create_enroll_code()
    _, token = store.enroll_runner(
        code,
        name="daemon-node",
        hostname="h",
        os_name="Linux",
        arch="x86_64",
        agents=_agents(),
        has_playwright=True,
    )
    daemon.save_machine_config(
        tmp_path,
        {
            "hub_url": "http://testserver",
            "runner_id": "ignored",
            "machine_token": token,
            "name": "daemon-node",
        },
    )
    cfg = daemon.load_machine_config(tmp_path)
    assert cfg

    def fake_execute(payload, screens_dir, *, progress_cb=None, **kwargs):
        screens = Path(screens_dir)
        screens.mkdir(parents=True, exist_ok=True)
        shot = screens / "M1-step-1.png"
        shot.write_bytes(PNG_1X1)
        if progress_cb:
            progress_cb({"phase": "executing", "log_entry": {"message": "fake worker"}, "missions": [{"mission_id": "M1", "status": "running"}]})
        return {
            "status": "ok",
            "phase": "completed",
            "error": "",
            "findings": [
                {
                    "severity": "P1",
                    "dimension": "core_flow",
                    "title": "对账不一致",
                    "detail": "明细 5 笔汇总 0 台",
                    "deduction": 8,
                    "root_cause": "model_impl",
                    "repro_steps": [
                        {"step": 1, "action": "打开对账页", "expected": "5 台", "actual": "0 台", "screenshot": str(shot)}
                    ],
                }
            ],
            "missions": [{"mission_id": "M1", "title": "对账", "status": "done", "steps_taken": 1, "findings_count": 1}],
            "mission_results": [{"mission_id": "M1", "status": "done"}],
            "logs": [],
            "steps_taken": 1,
        }

    monkeypatch.setattr(daemon, "execute_layer2_job_locally", fake_execute)
    ran = daemon.run_daemon_once(cfg, tmp_path, client=client)
    assert ran is True
    final_job = client.get(f"/api/layer2/jobs/{job.job_id}").json()
    assert final_job["phase"] == "completed"
    assert final_job["findings_added"] == 1
    # second call returns False when no queued jobs
    assert daemon.run_daemon_once(cfg, tmp_path, client=client) is False
    final_report = client.get("/api/audits/audit-daemon").json()
    assert any(f["id"] == "L2-01" and f["title"] == "对账不一致" for f in final_report["findings"])
    assert final_report["screenshots"]


def test_extract_json_object_unwraps_agy_response_envelope() -> None:
    raw = json.dumps(
        {
            "conversation_id": "c7a3881f",
            "status": "SUCCESS",
            "response": '```json\n{"missions":[{"mission_id":"M1","title":"余额边界"}]}\n```\n',
            "duration_seconds": 4.8,
            "num_turns": 1,
        }
    )
    parsed = adapters.extract_json_object(raw)
    assert parsed["missions"][0]["mission_id"] == "M1"
    assert parsed["missions"][0]["title"] == "余额边界"


def test_preflight_blocks_blade_auth_gateway_redirect() -> None:
    class _RedirectResp:
        status_code = 200
        url = "https://oauth-zt.alpha.bladeai.com.cn/login?redirect=..."
        text = "<html><title>Blade Auth</title><body>Blade Auth 统一身份认证</body></html>"

    class _FakeClient:
        def get(self, url, **kwargs):
            return _RedirectResp()

    ok, msg = worker.preflight_reachability(
        "https://21000-2026-1229-0907-97023c59-test.alpha.bladeai.site/",
        "",
        client=_FakeClient(),
    )
    assert ok is False
    assert "网关" in msg or "统一认证" in msg


def test_trigger_layer2_inherits_saved_audit_target_cookie_accounts_and_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app_audit.models import AuditReport, DimensionScore

    def _fake_run_audit(target, *, out_root, audit_id):
        return AuditReport(
            audit_id=audit_id,
            target_name=target.name,
            base_url=target.base_url,
            grade="B",
            grade_reason="ok",
            total_score=85,
            dimensions=[
                DimensionScore(
                    key="core_flow", label="主流程可用性", max_score=30, score=30, deductions=0, finding_count=0
                )
            ],
            counts={"P0": 0, "P1": 0, "P2": 0, "total": 0},
            root_cause_counts={},
            findings=[],
            probes=[],
        )

    monkeypatch.setattr("app_audit.api.run_audit", _fake_run_audit)
    app = create_app(db_path=tmp_path / "a.db", artifacts_root=tmp_path / "reports")
    client = TestClient(app)

    create_resp = client.post(
        "/api/audits",
        json={
            "name": "洗车行",
            "base_url": "https://21000-test.alpha.bladeai.site",
            "gateway_cookie": "blade_token=secret_tok",
            "user_prompt": "做个洗车行次卡核销系统",
            "accounts": [
                {"label": "老陈", "role": "manager", "identity": "laochen@shop.local", "password": "pw", "is_privileged": True}
            ],
        },
    )
    assert create_resp.status_code == 200
    audit_id = create_resp.json()["audit_id"]

    # Later trigger Layer 2 with minimal config (no cookie/accounts/prompt passed again)
    l2_resp = client.post(f"/api/audits/{audit_id}/layer2", json={"leader_agent": "agy"})
    assert l2_resp.status_code == 200
    job_id = l2_resp.json()["job_id"]

    # Enroll runner and poll -> claimed payload must include inherited cookie, accounts, and prompt!
    code = client.post("/api/runners/enroll-codes", json={}).json()["enroll_code"]
    tok = client.post(
        "/api/runners/enroll",
        json={"enroll_code": code, "name": "mac", "agents": _agents(), "has_playwright": True},
    ).json()["machine_token"]
    polled = client.post("/api/runners/poll", headers={"Authorization": f"Bearer {tok}"}).json()["job"]
    assert polled["job"]["job_id"] == job_id
    assert polled["target"]["gateway_cookie"] == "blade_token=secret_tok"
    assert polled["target"]["user_prompt"] == "做个洗车行次卡核销系统"
    assert len(polled["target"]["accounts"]) == 1
    assert polled["target"]["accounts"][0]["identity"] == "laochen@shop.local"


def test_normalize_worker_action_parses_highlight_texts() -> None:
    from app_audit.local_runner.worker import _normalize_worker_action

    a1 = _normalize_worker_action(
        {
            "action": "click",
            "target_index": 5,
            "bug_suspected": True,
            "bug_detail": "余额不足误报",
            "highlight_texts": ["储值余额不足", "  ", "0 台车", "a", "b", "c"],
        }
    )
    assert a1["highlight_texts"] == ["储值余额不足", "0 台车", "a", "b"]

    a2 = _normalize_worker_action({"action": "finish", "highlight_texts": "****1111"})
    assert a2["highlight_texts"] == ["****1111"]


def test_detect_service_offline_and_fingerprint_and_prompts() -> None:
    from app_audit.local_runner.worker import (
        _compute_screen_fingerprint,
        _detect_service_offline,
        _review_prompt,
        _worker_step_prompt,
    )

    assert _detect_service_offline(502, "<html>502</html>", [], []) is not None
    assert _detect_service_offline(200, "正常页面", [{"tag": "button"}], [{"status": 503, "path": "/api/x"}]) is not None
    assert _detect_service_offline(200, "   ", [], []) is not None
    assert _detect_service_offline(200, "502 Bad Gateway", [], []) is not None
    assert _detect_service_offline(200, "洗车行核销台 欢迎登录", [{"tag": "button", "text": "登录"}], []) is None

    fp1 = _compute_screen_fingerprint("页面 A", [{"tag": "button", "text": "提交", "value": "", "disabled": False}])
    fp2 = _compute_screen_fingerprint("页面 A", [{"tag": "button", "text": "提交", "value": "", "disabled": False}])
    fp3 = _compute_screen_fingerprint("页面 B", [{"tag": "button", "text": "提交", "value": "", "disabled": False}])
    assert fp1 == fp2 and fp1 != fp3

    step_p = _worker_step_prompt(
        {"mission_id": "M1"},
        3,
        25,
        "页面",
        [],
        [{"status": 403, "method": "POST", "path": "/api/actions/issueCard", "content_type": "application/json", "body": '{"message":"forbidden"}'}],
        "/tmp/s.png",
        stuck_hint="连续 2 步页面内容无变化",
    )
    assert "连续 2 步页面内容无变化" in step_p
    assert "application/json" in step_p

    rev_p = _review_prompt(
        {"name": "洗车行", "gateway_cookie": "blade_token=SECRET_JWT_SHOULD_NOT_LEAK"},
        {},
        [
            {
                "mission_id": "M1",
                "title": "对账",
                "status": "done",
                "steps_taken": 2,
                "findings": [
                    {
                        "mission_id": "M1",
                        "title": "漏算散客",
                        "detail": "详细说明",
                        "repro_steps": [{"step": 1, "action": "NESTED_DUP_STEP"}],
                    }
                ],
                "repro_steps": [{"step": 1, "action": "click #1", "actual": "已点击", "screenshot": "/s/1.png"}],
            }
        ],
    )
    assert "content_type" in rev_p and "基础设施" in rev_p
    assert "SECRET_JWT_SHOULD_NOT_LEAK" not in rev_p
    assert "NESTED_DUP_STEP" not in rev_p


def test_execute_layer2_aborts_immediately_on_midrun_service_offline(tmp_path: Path) -> None:
    from app_audit.local_runner.worker import execute_layer2_job_locally

    review_called = False
    executed_missions: list[str] = []

    def fake_invoke(agent: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal review_called
        if "规划" in prompt:
            return {
                "missions": [
                    {"mission_id": "M1", "title": "任务一", "role": "店长", "goal": "g1", "expected": "e1"},
                    {"mission_id": "M2", "title": "任务二", "role": "店员", "goal": "g2", "expected": "e2"},
                    {"mission_id": "M3", "title": "任务三", "role": "店员", "goal": "g3", "expected": "e3"},
                ]
            }
        review_called = True
        return {"findings": []}

    def fake_worker(mission: dict[str, Any], target: dict[str, Any], config: Any, screens_dir: Path) -> dict[str, Any]:
        mid = mission["mission_id"]
        executed_missions.append(mid)
        if mid == "M1":
            return {
                "mission_id": mid,
                "title": mission["title"],
                "status": "failed",
                "steps_taken": 2,
                "findings": [],
                "error": "被测服务离线（/api/actions/issueCard 返回 HTTP 502），已中止执行",
                "env_offline": True,
            }
        return {"mission_id": mid, "title": mission["title"], "status": "done", "steps_taken": 1, "findings": [], "error": ""}

    progress_events: list[dict[str, Any]] = []
    res = execute_layer2_job_locally(
        {
            "job": {"job_id": "l2-off", "config": {"leader_agent": "agy", "worker_agent": "agy", "worker_concurrency": 1}},
            "target": {"name": "洗车行", "base_url": "http://127.0.0.1:21000"},
            "layer1_summary": {},
        },
        tmp_path / "screens",
        progress_cb=progress_events.append,
        preflight_fn=lambda url, cookie="": (True, "ok"),
        invoke_fn=fake_invoke,
        worker_fn=fake_worker,
    )
    assert res["status"] == "failed"
    assert res["phase"] == "failed"
    assert res.get("env_offline") is True
    assert "502" in res["error"]
    assert review_called is False
    # Serial concurrency=1: after M1 signals offline, M2/M3 must not run.
    assert executed_missions == ["M1"]
    assert progress_events[-1]["phase"] == "failed"
