"""P0 / P1 / P2 Bug 登记与版本问题收敛统计测试。

覆盖：
- ``benchmark_issues`` 表 CRUD、级别/状态校验、benchmark 404；
- 列表排序（P0→P1→P2、open→resolved）与 counts 聚合；
- API 创建时 attempt_id → agent/model 自动补全；
- PATCH 切换 resolved / open 与修改级别、DELETE 幂等；
- 版本演进摘要 ``latest_benchmark.issue_counts`` 收敛统计。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from skill_studio.app import StudioSettings, create_app
from skill_studio.db import (
    ISSUE_SEVERITIES,
    ISSUE_STATUSES,
    StudioDB,
    StudioError,
)
from skill_studio.octagon_client import OctagonClient

SNAPSHOT_CONTENT = {"files": [{"path": "SKILL.md", "content": "# Skill"}]}


# ============================================================================
# fixtures / helpers
# ============================================================================


def _make_client() -> OctagonClient:
    """issues 路由不触达内核，任意请求都返回 404 即可。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"code": "not_found", "message": request.url.path}},
        )

    return OctagonClient(
        "http://octagon.test",
        wait_timeout=0.01,
        poll_interval=0.001,
        transport=httpx.MockTransport(handler),
    )


def _make_app(tmp_path: Path) -> tuple[TestClient, StudioDB]:
    db = StudioDB(tmp_path / "skill_studio.db")
    settings = StudioSettings(db_path=str(tmp_path / "skill_studio.db"))
    app = create_app(db=db, octagon_client=_make_client(), settings=settings)
    return TestClient(app), db


def _seed_asset(db: StudioDB) -> dict[str, Any]:
    return db.register_asset(kind="skill", asset_id="issue-skill")


def _seed_benchmark(
    db: StudioDB,
    *,
    asset_pk: str | None = None,
    observations: list[dict[str, Any]] | None = None,
    completed: bool = True,
    content: dict[str, Any] | None = None,
) -> dict[str, Any]:
    asset = db.get_asset(asset_pk) if asset_pk else _seed_asset(db)
    snapshot = db.create_snapshot(
        asset["id"], content=content or SNAPSHOT_CONTENT
    )
    benchmark = db.create_benchmark(
        asset_pk=asset["id"],
        snapshot_hash=snapshot["snapshot_hash"],
        request={"mode": "stability"},
        mode="stability",
    )
    if completed:
        db.complete_benchmark(
            benchmark["benchmark_id"],
            {
                "benchmark_id": benchmark["benchmark_id"],
                "status": "completed",
                "mode": "stability",
                "observations": observations or [],
            },
        )
    return {**benchmark, "asset": asset, "snapshot": snapshot}


def _observation(
    *,
    agent: str,
    model: str,
    attempt_id: str,
    run_id: str = "run-1",
    index: int = 0,
) -> dict[str, Any]:
    return {
        "index": index,
        "repeat": 0,
        "agent": agent,
        "model": model,
        "policy_mode": "eval_unrestricted",
        "control": None,
        "treatment": {
            "run_id": run_id,
            "attempt_id": attempt_id,
            "baseline_attempt_id": None,
            "verdict": {"decision": "block"},
        },
    }


def _zero_counts() -> dict[str, int]:
    return {"P0": 0, "P1": 0, "P2": 0, "total": 0, "open": 0, "resolved": 0}


# ============================================================================
# 1. DB 层：CRUD / 排序 / counts / 校验
# ============================================================================


def test_issue_constants() -> None:
    assert ISSUE_SEVERITIES == ("P0", "P1", "P2")
    assert ISSUE_STATUSES == ("open", "resolved")


def test_issues_db_crud_sorting_and_counts(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    benchmark = _seed_benchmark(db)
    benchmark_id = benchmark["benchmark_id"]

    empty = db.list_benchmark_issues(benchmark_id)
    assert empty == {
        "benchmark_id": benchmark_id,
        "counts": _zero_counts(),
        "items": [],
    }

    p2 = db.create_benchmark_issue(
        benchmark_id,
        severity="P2",
        title="文案错别字",
        detail="副标题多了空格",
        artifact_path="reports/summary.docx",
    )
    p0 = db.create_benchmark_issue(
        benchmark_id, severity="P0", title="产物缺失 SKILL.md", agent="codex",
        model="gpt-x", attempt_id="att-1",
    )
    p1_open = db.create_benchmark_issue(
        benchmark_id, severity="P1", title="汇总页对齐偏差"
    )
    p1_more = db.create_benchmark_issue(
        benchmark_id, severity="P1", title="图表配色不一致"
    )

    assert p0["id"].startswith("iss_")
    assert len(p0["id"]) == len("iss_") + 12
    assert p0["status"] == "open"
    assert p0["created_at"] == p0["updated_at"]
    assert p0["artifact_path"] is None
    assert p2["artifact_path"] == "reports/summary.docx"
    assert p0["attempt_id"] == "att-1"
    assert p0["agent"] == "codex"

    listed = db.list_benchmark_issues(benchmark_id)
    # P0 → P1（同级别同状态内顺序不强制）→ P2
    assert [item["severity"] for item in listed["items"]] == ["P0", "P1", "P1", "P2"]
    assert listed["items"][0]["id"] == p0["id"]
    assert {item["id"] for item in listed["items"][1:3]} == {
        p1_open["id"],
        p1_more["id"],
    }
    assert listed["items"][3]["id"] == p2["id"]
    assert listed["counts"] == {
        "P0": 1,
        "P1": 2,
        "P2": 1,
        "total": 4,
        "open": 4,
        "resolved": 0,
    }

    # PATCH：resolved 状态排到同级别 open 之后，并累计 resolved 计数
    db.update_benchmark_issue(benchmark_id, p1_open["id"], status="resolved")
    after_resolve = db.list_benchmark_issues(benchmark_id)
    assert [item["id"] for item in after_resolve["items"]] == [
        p0["id"],
        p1_more["id"],
        p1_open["id"],
        p2["id"],
    ]
    assert after_resolve["counts"] == {
        "P0": 1,
        "P1": 2,
        "P2": 1,
        "total": 4,
        "open": 3,
        "resolved": 1,
    }

    # PATCH：修改级别 + 标题 + 详情，并把 resolved 改回 open
    updated = db.update_benchmark_issue(
        benchmark_id,
        p2["id"],
        severity="P1",
        title="产物页脚缺失",
        detail="页脚品牌信息未渲染",
        status="resolved",
    )
    assert updated["severity"] == "P1"
    assert updated["title"] == "产物页脚缺失"
    assert updated["detail"] == "页脚品牌信息未渲染"
    assert updated["status"] == "resolved"
    assert updated["updated_at"] >= updated["created_at"]
    assert updated["created_at"] == p2["created_at"]

    reopened = db.update_benchmark_issue(benchmark_id, p2["id"], status="open")
    assert reopened["status"] == "open"

    # 无字段更新 → 原样返回
    assert db.update_benchmark_issue(benchmark_id, p2["id"])["id"] == p2["id"]

    assert db.delete_benchmark_issue(benchmark_id, p1_more["id"]) is True
    assert db.delete_benchmark_issue(benchmark_id, p1_more["id"]) is False
    remaining_ids = [item["id"] for item in db.list_benchmark_issues(benchmark_id)["items"]]
    assert p1_more["id"] not in remaining_ids
    assert len(remaining_ids) == 3


def test_issues_db_validation_and_missing_benchmark(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    benchmark_id = _seed_benchmark(db)["benchmark_id"]

    with pytest.raises(StudioError) as invalid_severity:
        db.create_benchmark_issue(benchmark_id, severity="P3", title="x")
    assert invalid_severity.value.code == "invalid_issue_severity"
    assert invalid_severity.value.status_code == 422

    with pytest.raises(StudioError) as empty_title:
        db.create_benchmark_issue(benchmark_id, severity="P0", title="   ")
    assert empty_title.value.code == "invalid_issue_title"

    with pytest.raises(StudioError) as missing_benchmark:
        db.create_benchmark_issue("bch_missing", severity="P0", title="x")
    assert missing_benchmark.value.code == "benchmark_not_found"
    assert missing_benchmark.value.status_code == 404

    with pytest.raises(StudioError) as missing_list:
        db.list_benchmark_issues("bch_missing")
    assert missing_list.value.status_code == 404

    issue = db.create_benchmark_issue(benchmark_id, severity="P1", title="x")

    with pytest.raises(StudioError) as bad_status:
        db.update_benchmark_issue(benchmark_id, issue["id"], status="done")
    assert bad_status.value.code == "invalid_issue_status"

    with pytest.raises(StudioError) as bad_severity:
        db.update_benchmark_issue(benchmark_id, issue["id"], severity="P9")
    assert bad_severity.value.code == "invalid_issue_severity"

    with pytest.raises(StudioError) as blank_title:
        db.update_benchmark_issue(benchmark_id, issue["id"], title="  ")
    assert blank_title.value.code == "invalid_issue_title"

    with pytest.raises(StudioError) as missing_issue:
        db.update_benchmark_issue(benchmark_id, "iss_missing", status="resolved")
    assert missing_issue.value.code == "benchmark_issue_not_found"
    assert missing_issue.value.status_code == 404


def test_get_issue_counts_by_benchmarks_batch(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    first = _seed_benchmark(db)["benchmark_id"]
    second = _seed_benchmark(db)["benchmark_id"]

    db.create_benchmark_issue(first, severity="P0", title="a")
    db.create_benchmark_issue(first, severity="P1", title="b")
    db.create_benchmark_issue(first, severity="P2", title="c")
    resolved = db.create_benchmark_issue(second, severity="P1", title="d")
    db.update_benchmark_issue(second, resolved["id"], status="resolved")

    counts = db.get_issue_counts_by_benchmarks([first, second, "bch_missing"])
    assert counts[first] == {
        "P0": 1,
        "P1": 1,
        "P2": 1,
        "total": 3,
        "open": 3,
        "resolved": 0,
    }
    assert counts[second] == {
        "P0": 0,
        "P1": 1,
        "P2": 0,
        "total": 1,
        "open": 0,
        "resolved": 1,
    }
    # 无问题的 benchmark 返回全零骨架
    assert counts["bch_missing"] == _zero_counts()
    # 空输入 / 重复 ID 去重
    assert db.get_issue_counts_by_benchmarks([]) == {}
    assert list(db.get_issue_counts_by_benchmarks([first, first])) == [first]


# ============================================================================
# 2. API：创建（attempt 自动补全）/ 列表 / PATCH / DELETE / 404
# ============================================================================


def test_issues_api_crud_and_attempt_autofill(tmp_path: Path) -> None:
    http, db = _make_app(tmp_path)
    benchmark = _seed_benchmark(
        db,
        observations=[
            _observation(agent="codex", model="gpt-x", attempt_id="att-1"),
            _observation(
                agent="dsh",
                model="deepseek-v4.1",
                attempt_id="att-2",
                run_id="run-2",
                index=1,
            ),
        ],
    )
    benchmark_id = benchmark["benchmark_id"]

    listed = http.get(f"/v1/benchmarks/{benchmark_id}/issues")
    assert listed.status_code == 200
    assert listed.json() == {
        "benchmark_id": benchmark_id,
        "counts": _zero_counts(),
        "items": [],
    }

    # 只传 attempt_id → agent / model 自动补全
    autofilled = http.post(
        f"/v1/benchmarks/{benchmark_id}/issues",
        json={
            "severity": "P0",
            "title": "未能生成交付物",
            "attempt_id": "att-1",
        },
    )
    assert autofilled.status_code == 201, autofilled.text
    body = autofilled.json()
    assert body["agent"] == "codex"
    assert body["model"] == "gpt-x"
    assert body["attempt_id"] == "att-1"
    assert body["status"] == "open"
    assert body["detail"] == ""

    # 显式 agent/model 覆盖补全
    explicit = http.post(
        f"/v1/benchmarks/{benchmark_id}/issues",
        json={
            "severity": "P1",
            "title": "格式偏差",
            "detail": "标题层级错乱",
            "attempt_id": "att-2",
            "agent": "custom-agent",
            "model": "custom-model",
            "artifact_path": "reports/notes.md",
        },
    )
    assert explicit.status_code == 201, explicit.text
    assert explicit.json()["agent"] == "custom-agent"
    assert explicit.json()["model"] == "custom-model"

    # 未知 attempt_id 保持传参（空）而不报错
    unknown_attempt = http.post(
        f"/v1/benchmarks/{benchmark_id}/issues",
        json={
            "severity": "P2",
            "title": "轻微瑕疵",
            "attempt_id": "att-unknown",
        },
    )
    assert unknown_attempt.status_code == 201
    assert unknown_attempt.json()["agent"] == ""
    assert unknown_attempt.json()["model"] == ""

    listed = http.get(f"/v1/benchmarks/{benchmark_id}/issues").json()
    assert [item["severity"] for item in listed["items"]] == ["P0", "P1", "P2"]
    assert listed["counts"] == {
        "P0": 1,
        "P1": 1,
        "P2": 1,
        "total": 3,
        "open": 3,
        "resolved": 0,
    }

    p1_id = explicit.json()["id"]
    patched = http.patch(
        f"/v1/benchmarks/{benchmark_id}/issues/{p1_id}",
        json={"status": "resolved", "severity": "P0", "detail": "已修复"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["status"] == "resolved"
    assert patched.json()["severity"] == "P0"
    assert patched.json()["detail"] == "已修复"

    after_patch = http.get(f"/v1/benchmarks/{benchmark_id}/issues").json()
    assert after_patch["counts"] == {
        "P0": 2,
        "P1": 0,
        "P2": 1,
        "total": 3,
        "open": 2,
        "resolved": 1,
    }
    # 同级别下 open 在前、resolved 在后
    assert [item["id"] for item in after_patch["items"]] == [
        autofilled.json()["id"],
        p1_id,
        unknown_attempt.json()["id"],
    ]

    reopened = http.patch(
        f"/v1/benchmarks/{benchmark_id}/issues/{p1_id}",
        json={"status": "open"},
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "open"

    deleted = http.delete(f"/v1/benchmarks/{benchmark_id}/issues/{p1_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert http.delete(
        f"/v1/benchmarks/{benchmark_id}/issues/{p1_id}"
    ).json() == {"deleted": False}

    # 原有 /reviews 路由不受影响
    assert http.get(f"/v1/benchmarks/{benchmark_id}/reviews").json() == {
        "benchmark_id": benchmark_id,
        "items": [],
    }


def test_issues_api_validation_and_missing_benchmark(tmp_path: Path) -> None:
    http, db = _make_app(tmp_path)
    benchmark_id = _seed_benchmark(db)["benchmark_id"]

    for bad_body in (
        {"severity": "P3", "title": "x"},
        {"severity": "P0"},
        {"severity": "P0", "title": "x", "detail": "ok", "unknown": 1},
    ):
        response = http.post(
            f"/v1/benchmarks/{benchmark_id}/issues", json=bad_body
        )
        assert response.status_code == 422, bad_body
        assert response.json()["error"]["code"] == "validation_error"

    missing = "bch_missing"
    assert http.get(f"/v1/benchmarks/{missing}/issues").status_code == 404
    assert (
        http.post(
            f"/v1/benchmarks/{missing}/issues",
            json={"severity": "P0", "title": "x"},
        ).status_code
        == 404
    )
    assert (
        http.patch(
            f"/v1/benchmarks/{missing}/issues/iss_x",
            json={"status": "resolved"},
        ).status_code
        == 404
    )
    assert http.delete(f"/v1/benchmarks/{missing}/issues/iss_x").json() == {
        "deleted": False
    }

    issue = http.post(
        f"/v1/benchmarks/{benchmark_id}/issues",
        json={"severity": "P2", "title": "x"},
    ).json()
    assert (
        http.patch(
            f"/v1/benchmarks/{benchmark_id}/issues/iss_missing",
            json={"status": "resolved"},
        ).status_code
        == 404
    )
    assert (
        http.patch(
            f"/v1/benchmarks/{benchmark_id}/issues/{issue['id']}",
            json={"status": "done"},
        ).status_code
        == 422
    )


# ============================================================================
# 3. 版本演进摘要：issue_counts 问题收敛趋势
# ============================================================================


def test_issue_counts_attached_to_version_summaries(tmp_path: Path) -> None:
    http, db = _make_app(tmp_path)
    asset = _seed_asset(db)

    v1 = _seed_benchmark(db, asset_pk=asset["id"])
    v2 = _seed_benchmark(
        db,
        asset_pk=asset["id"],
        content={"files": [{"path": "SKILL.md", "content": "# Skill v2"}]},
    )

    # v2 两个 P0 + 一个 P1（其中 P1 已修复），v1 保持零问题
    first_p0 = db.create_benchmark_issue(
        v2["benchmark_id"], severity="P0", title="缺少交付物"
    )
    db.create_benchmark_issue(
        v2["benchmark_id"], severity="P0", title="脚本崩溃"
    )
    resolved_p1 = db.create_benchmark_issue(
        v2["benchmark_id"], severity="P1", title="排版异常"
    )
    db.update_benchmark_issue(
        v2["benchmark_id"], resolved_p1["id"], status="resolved"
    )
    db.delete_benchmark_issue(v2["benchmark_id"], first_p0["id"])

    versions = http.get(f"/v1/assets/{asset['id']}/versions")
    assert versions.status_code == 200, versions.text
    by_hash = {
        item["snapshot_hash"]: item for item in versions.json()["items"]
    }

    latest = by_hash[v2["snapshot"]["snapshot_hash"]]["latest_benchmark"]
    assert latest["issue_counts"] == {
        "P0": 1,
        "P1": 1,
        "P2": 0,
        "total": 2,
        "open": 1,
        "resolved": 1,
    }

    older = by_hash[v1["snapshot"]["snapshot_hash"]]["latest_benchmark"]
    assert older["issue_counts"] == _zero_counts()

    # 资产详情同样携带（复用版本摘要）
    detail = http.get(f"/v1/assets/{asset['id']}").json()
    detail_latest = {
        item["snapshot_hash"]: item for item in detail["snapshots"]
    }[v2["snapshot"]["snapshot_hash"]]["latest_benchmark"]
    assert detail_latest["issue_counts"]["total"] == 2


def test_issue_counts_absent_when_no_benchmark(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    asset = _seed_asset(db)
    db.create_snapshot(asset["id"], content=SNAPSHOT_CONTENT)

    summaries = db.list_asset_version_summaries(asset["id"])
    assert summaries[0]["latest_benchmark"] is None
    assert summaries[0]["latest_benchmark_id"] is None