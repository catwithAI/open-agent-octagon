"""Tests for standalone FastAPI service, SQLite persistence, and Verdict endpoint."""

from pathlib import Path

from fastapi.testclient import TestClient
from octagon_contracts import Verdict

from app_audit.api import create_app


def test_audit_service_end_to_end_with_static_and_manual_findings(tmp_path: Path) -> None:
    src_dir = tmp_path / "sample_app"
    (src_dir / "src").mkdir(parents=True)
    (src_dir / "src" / "main.tsx").write_text("console.log('ok')\n", encoding="utf-8")

    # Create a tiny valid 1x1 PNG to verify inline base64 screenshot rendering in bug-list.html
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    shot_file = tmp_path / "screens" / "step1.png"
    shot_file.parent.mkdir(parents=True)
    shot_file.write_bytes(png_1x1)

    app = create_app(
        db_path=tmp_path / "audit.db",
        artifacts_root=tmp_path / "reports",
    )
    client = TestClient(app)

    assert client.get("/health").status_code == 200

    resp = client.post(
        "/api/audits",
        json={
            "name": "洗车行测试样本",
            "base_url": "http://127.0.0.1:21000",
            "source_dir": str(src_dir),
            "agent": "blade-agent",
            "model": "Qwen4-35B-A3B-FP8",
            "mode": "enterprise",
            "run_browser": False,
            "run_api_redteam": False,
            "run_static": True,
            "manual_findings": [
                {
                    "severity": "P1",
                    "dimension": "core_flow",
                    "title": "今日对账漏算散客洗车台次",
                    "detail": "明细有 5 笔散客，汇总显示今天洗了 0 台车",
                    "deduction": 10,
                    "root_cause": "model_impl",
                    "repro_steps": [
                        {
                            "step": 1,
                            "action": "登录店长老陈账号并进入「今日对账」页",
                            "expected": "今天洗了台数 >= 5，店员业绩非空",
                            "actual": "顶部显示今天洗了 0 台车，店员业绩显示今天还没有核销记录",
                            "screenshot": str(shot_file),
                        }
                    ],
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    aid = data["audit_id"]
    assert data["grade"] == "C"
    assert data["total_score"] == 90

    # List & fetch persisted audit
    listed = client.get("/api/audits").json()["items"]
    assert any(item["audit_id"] == aid for item in listed)
    assert client.get(f"/api/audits/{aid}").status_code == 200

    # Canonical octagon-verdict-v1 contract validation
    v_resp = client.get(f"/api/audits/{aid}/verdict")
    assert v_resp.status_code == 200
    verdict = Verdict.model_validate(v_resp.json())
    assert verdict.decision == "block"

    # Markdown, offline HTML reports, and Bug List with reproducible step screenshots
    assert "今日对账漏算散客洗车台次" in client.get(f"/api/audits/{aid}/report.md").text
    assert "Grade C" in client.get(f"/api/audits/{aid}/report.html").text

    bl_md = client.get(f"/api/audits/{aid}/bug-list.md").text
    assert "复现步骤" in bl_md
    assert "登录店长老陈账号并进入「今日对账」页" in bl_md
    assert "![BIZ-01 步骤 1 截图]" in bl_md

    bl_html = client.get(f"/api/audits/{aid}/bug-list.html").text
    assert "data:image/png;base64," in bl_html
    assert "登录店长老陈账号并进入「今日对账」页" in bl_html
