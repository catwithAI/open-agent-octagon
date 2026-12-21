"""人工评定持久化 + Kernel 产物只读薄代理测试。

覆盖：
- ``attempt_reviews`` 的 CRUD、默认分值、0-100 校验、benchmark 404；
- ``GET /v1/benchmarks/{id}/artifacts`` 的多形态兼容、分类与排序、单条失败降级；
- 预览描述符的站内 URL 同源重写；
- 产物字节透传时的 ``nosniff`` 与 ``text/html`` → ``text/plain`` 强制降级。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from skill_studio.app import StudioSettings, create_app
from skill_studio.db import (
    ATTEMPT_REVIEW_RATINGS,
    DEFAULT_ATTEMPT_REVIEW_SCORES,
    StudioDB,
    StudioError,
)
from skill_studio.octagon_client import OctagonClient

SNAPSHOT_CONTENT = {"files": [{"path": "SKILL.md", "content": "# Skill"}]}


# ============================================================================
# Mock Kernel：仅实现 attempt 产物相关只读端点
# ============================================================================


class ArtifactKernel:
    """内存态内核：``/api/runs/{run}/attempts/{attempt}/...``。"""

    def __init__(
        self,
        *,
        artifacts: dict[tuple[str, str], Any] | None = None,
        previews: dict[tuple[str, str, str], Any] | None = None,
        files: dict[tuple[str, str, str], tuple[bytes, str, dict[str, str]]]
        | None = None,
        failing_attempts: set[str] | None = None,
    ) -> None:
        self.artifacts = artifacts or {}
        self.previews = previews or {}
        self.files = files or {}
        self.failing_attempts = failing_attempts or set()
        self.requests: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.requests.append({"method": request.method, "path": path})
        marker = "/api/runs/"
        if not path.startswith(marker):
            return httpx.Response(
                404, json={"error": {"code": "not_found", "message": path}}
            )
        parts = path[len(marker) :].split("/")
        if len(parts) < 4 or parts[1] != "attempts":
            return httpx.Response(
                404, json={"error": {"code": "not_found", "message": path}}
            )
        run_id, attempt_id, kind = parts[0], parts[2], parts[3]
        rest_path = "/".join(parts[4:])
        if attempt_id in self.failing_attempts:
            return httpx.Response(
                500,
                json={
                    "error": {
                        "code": "artifact_scan_failed",
                        "message": f"attempt {attempt_id} 扫描失败",
                    }
                },
            )
        if kind == "artifacts" and not rest_path:
            payload = self.artifacts.get((run_id, attempt_id))
            if payload is None:
                return httpx.Response(
                    404,
                    json={"error": {"code": "artifact_not_found", "message": path}},
                )
            return httpx.Response(200, json=payload)
        if kind == "artifact-previews" and rest_path:
            payload = self.previews.get((run_id, attempt_id, rest_path))
            if payload is None:
                return httpx.Response(
                    404,
                    json={"error": {"code": "preview_not_found", "message": path}},
                )
            return httpx.Response(200, json=payload)
        if kind == "artifacts" and rest_path:
            found = self.files.get((run_id, attempt_id, rest_path))
            if found is None:
                return httpx.Response(
                    404,
                    json={"error": {"code": "artifact_not_found", "message": path}},
                )
            content, media_type, extra = found
            return httpx.Response(
                200, content=content, headers={"content-type": media_type, **extra}
            )
        return httpx.Response(
            404, json={"error": {"code": "not_found", "message": path}}
        )


# ============================================================================
# fixtures / helpers
# ============================================================================


def _make_client(kernel: ArtifactKernel) -> OctagonClient:
    return OctagonClient(
        "http://octagon.test",
        wait_timeout=0.01,
        poll_interval=0.001,
        transport=httpx.MockTransport(kernel.handle),
    )


def _make_app(tmp_path: Path, kernel: ArtifactKernel) -> tuple[TestClient, StudioDB]:
    db = StudioDB(tmp_path / "skill_studio.db")
    settings = StudioSettings(db_path=str(tmp_path / "skill_studio.db"))
    app = create_app(
        db=db, octagon_client=_make_client(kernel), settings=settings
    )
    return TestClient(app), db


def _seed_benchmark(
    db: StudioDB,
    *,
    observations: list[dict[str, Any]] | None = None,
    completed: bool = True,
) -> dict[str, Any]:
    asset = db.register_asset(kind="skill", asset_id="artifact-skill")
    snapshot = db.create_snapshot(asset["id"], content=SNAPSHOT_CONTENT)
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
    return benchmark


def _observation(
    *,
    index: int,
    agent: str,
    model: str,
    run_id: str,
    attempt_id: str,
    decision: str = "pass",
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
            "verdict": {"decision": decision},
        },
    }


# ============================================================================
# 1. attempt_reviews：DB 层 CRUD / 默认分值 / 校验
# ============================================================================


def test_attempt_reviews_db_crud_and_default_scores(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    benchmark = _seed_benchmark(db)
    benchmark_id = benchmark["benchmark_id"]

    assert db.list_attempt_reviews(benchmark_id) == []

    good = db.upsert_attempt_review(
        benchmark_id,
        "att-1",
        agent="codex",
        model="gpt-x",
        rating="good",
        note="结构完整",
    )
    assert good["rating"] == "good"
    assert good["score"] == DEFAULT_ATTEMPT_REVIEW_SCORES["good"] == 100
    assert good["note"] == "结构完整"
    assert good["updated_at"]

    flawed = db.upsert_attempt_review(
        benchmark_id, "att-2", agent="kimi-code", model="kimi-k2", rating="flawed"
    )
    assert flawed["score"] == 60
    bad = db.upsert_attempt_review(
        benchmark_id, "att-3", agent="dsh", model="deepseek", rating="bad"
    )
    assert bad["score"] == 20

    # 同 benchmark + attempt 幂等 upsert（更新而非新增）
    updated = db.upsert_attempt_review(
        benchmark_id,
        "att-1",
        agent="codex",
        model="gpt-x",
        rating="bad",
        score=15,
        note="复看发现问题",
    )
    assert updated["score"] == 15
    assert updated["rating"] == "bad"
    assert updated["note"] == "复看发现问题"

    items = db.list_attempt_reviews(benchmark_id)
    assert {item["attempt_id"] for item in items} == {"att-1", "att-2", "att-3"}
    assert len(items) == 3
    assert items[0]["updated_at"] >= items[-1]["updated_at"]

    assert db.delete_attempt_review(benchmark_id, "att-2") is True
    assert db.delete_attempt_review(benchmark_id, "att-2") is False
    assert {item["attempt_id"] for item in db.list_attempt_reviews(benchmark_id)} == {
        "att-1",
        "att-3",
    }


@pytest.mark.parametrize("rating", ATTEMPT_REVIEW_RATINGS)
def test_attempt_reviews_default_score_per_rating(
    tmp_path: Path, rating: str
) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    benchmark_id = _seed_benchmark(db)["benchmark_id"]
    review = db.upsert_attempt_review(
        benchmark_id, "att-x", agent="codex", model="m", rating=rating
    )
    assert review["score"] == DEFAULT_ATTEMPT_REVIEW_SCORES[rating]


def test_attempt_reviews_reject_invalid_input(tmp_path: Path) -> None:
    db = StudioDB(tmp_path / "skill_studio.db")
    benchmark_id = _seed_benchmark(db)["benchmark_id"]

    with pytest.raises(StudioError) as invalid_rating:
        db.upsert_attempt_review(
            benchmark_id, "att-1", agent="codex", model="m", rating="meh"
        )
    assert invalid_rating.value.code == "invalid_review_rating"
    assert invalid_rating.value.status_code == 422

    for bad_score in (-1, 101):
        with pytest.raises(StudioError) as invalid_score:
            db.upsert_attempt_review(
                benchmark_id,
                "att-1",
                agent="codex",
                model="m",
                rating="good",
                score=bad_score,
            )
        assert invalid_score.value.code == "invalid_review_score"

    with pytest.raises(StudioError) as missing:
        db.list_attempt_reviews("bch_missing")
    assert missing.value.status_code == 404

    with pytest.raises(StudioError) as missing_upsert:
        db.upsert_attempt_review(
            "bch_missing", "att-1", agent="codex", model="m", rating="good"
        )
    assert missing_upsert.value.code == "benchmark_not_found"


# ============================================================================
# 2. reviews API：列表 / 自动补全 agent-model / 404 / 删除
# ============================================================================


def test_reviews_api_crud_and_agent_autofill(tmp_path: Path) -> None:
    kernel = ArtifactKernel()
    http, db = _make_app(tmp_path, kernel)
    benchmark = _seed_benchmark(
        db,
        observations=[
            _observation(
                index=0,
                agent="codex",
                model="gpt-x",
                run_id="run-1",
                attempt_id="att-1",
            ),
            _observation(
                index=1,
                agent="kimi-code",
                model="kimi-k2",
                run_id="run-1",
                attempt_id="att-2",
                decision="block",
            ),
        ],
    )
    benchmark_id = benchmark["benchmark_id"]

    assert http.get(f"/v1/benchmarks/{benchmark_id}/reviews").json() == {
        "benchmark_id": benchmark_id,
        "items": [],
    }

    # agent/model 缺省 → 从 observations 自动补全，score 缺省取档位默认值
    created = http.put(
        f"/v1/benchmarks/{benchmark_id}/reviews/att-1",
        json={"rating": "good", "note": "第一轮很好"},
    )
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["agent"] == "codex"
    assert payload["model"] == "gpt-x"
    assert payload["score"] == 100
    assert payload["note"] == "第一轮很好"

    # 显式提供 agent/model + 分值
    second = http.put(
        f"/v1/benchmarks/{benchmark_id}/reviews/att-2",
        json={
            "rating": "flawed",
            "score": 55,
            "note": "汇总页对齐有偏差",
            "agent": "kimi-code",
            "model": "kimi-k2",
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["score"] == 55
    assert second.json()["rating"] == "flawed"

    listed = http.get(f"/v1/benchmarks/{benchmark_id}/reviews").json()
    assert listed["benchmark_id"] == benchmark_id
    assert {item["attempt_id"] for item in listed["items"]} == {"att-1", "att-2"}

    # 同 attempt 再次 PUT 覆盖旧评定
    overwritten = http.put(
        f"/v1/benchmarks/{benchmark_id}/reviews/att-1",
        json={"rating": "bad", "note": "复看后发现关键缺失"},
    )
    assert overwritten.status_code == 200
    assert overwritten.json()["score"] == 20
    assert len(http.get(f"/v1/benchmarks/{benchmark_id}/reviews").json()["items"]) == 2

    deleted = http.delete(f"/v1/benchmarks/{benchmark_id}/reviews/att-1")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert http.delete(
        f"/v1/benchmarks/{benchmark_id}/reviews/att-1"
    ).json() == {"deleted": False}
    remaining = http.get(f"/v1/benchmarks/{benchmark_id}/reviews").json()["items"]
    assert [item["attempt_id"] for item in remaining] == ["att-2"]


def test_reviews_api_validation_and_missing_benchmark(tmp_path: Path) -> None:
    kernel = ArtifactKernel()
    http, db = _make_app(tmp_path, kernel)
    benchmark = _seed_benchmark(
        db,
        observations=[
            _observation(
                index=0,
                agent="codex",
                model="gpt-x",
                run_id="run-1",
                attempt_id="att-1",
            )
        ],
    )
    benchmark_id = benchmark["benchmark_id"]

    for bad_body in (
        {"rating": "meh"},
        {"rating": "good", "score": 101},
        {"rating": "good", "score": -3},
    ):
        response = http.put(
            f"/v1/benchmarks/{benchmark_id}/reviews/att-1", json=bad_body
        )
        assert response.status_code == 422, bad_body
        assert response.json()["error"]["code"] == "validation_error"

    # 观测里没有该 attempt 且未显式给 agent/model → 422
    unknown = http.put(
        f"/v1/benchmarks/{benchmark_id}/reviews/att-unknown",
        json={"rating": "good"},
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "review_target_unknown"

    missing = http.get("/v1/benchmarks/bch_missing/reviews")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "benchmark_not_found"

    missing_put = http.put(
        "/v1/benchmarks/bch_missing/reviews/att-1",
        json={"rating": "good", "agent": "codex", "model": "gpt-x"},
    )
    assert missing_put.status_code == 404


# ============================================================================
# 3. artifacts 聚合：多形态兼容 / 分类 / 排序 / 单条失败降级
# ============================================================================


def test_benchmark_artifacts_aggregate_classify_and_sort(tmp_path: Path) -> None:
    tree_payload = {
        "name": "",
        "path": "",
        "file_count": 6,
        "total_size": 123,
        "dirs": [
            {
                "name": "dist",
                "path": "dist",
                "files": [],
                "dirs": [
                    {
                        "name": "Debug",
                        "path": "dist/bin/Debug",
                        "dirs": [],
                        "files": [
                            {
                                "name": "app.dll",
                                "path": "dist/bin/Debug/app.dll",
                                "size": 2048,
                                "type": "binary",
                            }
                        ],
                        "file_count": 1,
                        "total_size": 2048,
                    }
                ],
                "file_count": 1,
                "total_size": 2048,
            },
            {
                "name": "src",
                "path": "src",
                "dirs": [],
                "files": [
                    {
                        "name": "tool.py",
                        "path": "src/tool.py",
                        "size": 12,
                        "type": "text",
                    }
                ],
                "file_count": 1,
                "total_size": 12,
            },
        ],
        "files": [
            {
                "name": "summary.docx",
                "path": "reports/summary.docx",
                "size": 100,
                "type": "document",
            },
            {
                "name": "notes.md",
                "path": "reports/notes.md",
                "size": 20,
                "type": "text",
            },
            {
                "name": "report.html",
                "path": "reports/report.html",
                "size": 30,
                "type": "html",
            },
            {
                "name": "chart.png",
                "path": "reports/chart.png",
                "size": 40,
                "type": "image",
            },
            {
                "name": "q3 final.pptx",
                "path": "reports/q3 final.pptx",
                "size": 300,
                "type": "presentation",
            },
            {
                "name": "data.csv",
                "path": "reports/data.csv",
                "size": 50,
                "type": "text",
            },
            {
                "name": "run.log",
                "path": "logs/run.log",
                "size": 60,
                "type": "text",
            },
            {
                "name": "cache.pyc",
                "path": "src/__pycache__/cache.pyc",
                "size": 70,
                "type": "binary",
            },
            {
                "name": "index.js",
                "path": "web/node_modules/pkg/index.js",
                "size": 80,
                "type": "code",
            },
            {
                "name": "deps.deps.json",
                "path": "dist/app.deps.json",
                "size": 90,
                "type": "text",
            },
        ],
    }
    steps_payload = {
        "steps": [
            {
                "index": 0,
                "files": [
                    {"path": "out/notes.md", "size": 5},
                    {"path": "out/render.py", "size": 6},
                ],
            },
            {
                "index": 1,
                "files": [{"path": "out/final.pdf", "size_bytes": 7}],
            },
        ]
    }
    list_payload = [
        {"path": "deliverables/result.xlsx", "size": 11},
        {"path": "deliverables/raw.bin", "size": 13},
    ]

    kernel = ArtifactKernel(
        artifacts={
            ("run-1", "att-1"): tree_payload,
            ("run-2", "att-2"): steps_payload,
            ("run-3", "att-3"): list_payload,
        },
        failing_attempts={"att-bad"},
    )
    http, db = _make_app(tmp_path, kernel)
    benchmark = _seed_benchmark(
        db,
        observations=[
            _observation(
                index=0,
                agent="codex",
                model="gpt-x",
                run_id="run-1",
                attempt_id="att-1",
            ),
            _observation(
                index=1,
                agent="kimi-code",
                model="kimi-k2",
                run_id="run-2",
                attempt_id="att-2",
                decision="warn",
            ),
            _observation(
                index=2,
                agent="dsh",
                model="deepseek",
                run_id="run-3",
                attempt_id="att-3",
            ),
            _observation(
                index=3,
                agent="claude-code",
                model="claude",
                run_id="run-bad",
                attempt_id="att-bad",
                decision="block",
            ),
            # 没有 treatment attempt_id 的观测被跳过
            {"index": 4, "agent": "x", "model": "y", "treatment": {}},
        ],
    )

    response = http.get(f"/v1/benchmarks/{benchmark['benchmark_id']}/artifacts")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["benchmark_id"] == benchmark["benchmark_id"]
    assert [item["attempt_id"] for item in body["items"]] == [
        "att-1",
        "att-2",
        "att-3",
        "att-bad",
    ]

    first = body["items"][0]
    assert first["agent"] == "codex"
    assert first["model"] == "gpt-x"
    assert first["repeat"] == 0
    assert first["decision"] == "pass"
    assert first["error"] is None
    assert first["total_count"] == len(first["files"])
    assert first["deliverable_count"] == 6

    paths = [item["path"] for item in first["files"]]
    # deliverable（office → markdown → html → image → text）优先，
    # 其次 auxiliary（日志/源码），最后 noise（构建与隐藏目录）。
    assert paths == [
        "reports/q3 final.pptx",
        "reports/summary.docx",
        "reports/notes.md",
        "reports/report.html",
        "reports/chart.png",
        "reports/data.csv",
        "logs/run.log",
        "src/tool.py",
        "dist/app.deps.json",
        "dist/bin/Debug/app.dll",
        "src/__pycache__/cache.pyc",
        "web/node_modules/pkg/index.js",
    ]
    categories = {item["path"]: item["category"] for item in first["files"]}
    assert categories["reports/q3 final.pptx"] == "deliverable"
    assert categories["reports/data.csv"] == "deliverable"
    assert categories["logs/run.log"] == "auxiliary"
    assert categories["src/tool.py"] == "auxiliary"
    assert categories["dist/bin/Debug/app.dll"] == "noise"
    assert categories["src/__pycache__/cache.pyc"] == "noise"
    assert categories["web/node_modules/pkg/index.js"] == "noise"
    assert categories["dist/app.deps.json"] == "noise"

    kinds = {item["path"]: item["kind"] for item in first["files"]}
    assert kinds["reports/q3 final.pptx"] == "office"
    assert kinds["reports/notes.md"] == "markdown"
    assert kinds["reports/report.html"] == "html"
    assert kinds["reports/chart.png"] == "image"
    assert kinds["reports/data.csv"] == "text"
    assert kinds["src/tool.py"] == "code"
    assert kinds["dist/bin/Debug/app.dll"] == "binary"

    # 空格路径逐段 quote、斜杠保留
    pptx = next(
        item for item in first["files"] if item["path"] == "reports/q3 final.pptx"
    )
    assert pptx["name"] == "q3 final.pptx"
    assert pptx["size_bytes"] == 300
    assert pptx["preview_url"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifact-previews/"
        "reports/q3%20final.pptx"
    )
    assert pptx["content_url"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/" "reports/q3%20final.pptx"
    )

    # {'steps': [...]} 形态
    second = body["items"][1]
    assert second["decision"] == "warn"
    assert second["error"] is None
    assert [item["path"] for item in second["files"]] == [
        "out/final.pdf",
        "out/notes.md",
        "out/render.py",
    ]
    assert second["deliverable_count"] == 2

    # 直接列表形态
    third = body["items"][2]
    assert [item["path"] for item in third["files"]] == [
        "deliverables/result.xlsx",
        "deliverables/raw.bin",
    ]
    assert third["deliverable_count"] == 1

    # 单条失败降级为 error，不影响其他 item
    failed = body["items"][3]
    assert failed["error"] is not None
    assert failed["error"]["code"] == "artifact_scan_failed"
    assert failed["files"] == []
    assert failed["deliverable_count"] == 0
    assert failed["total_count"] == 0
    assert failed["decision"] == "block"


def test_benchmark_artifacts_unknown_benchmark(tmp_path: Path) -> None:
    http, _db = _make_app(tmp_path, ArtifactKernel())
    response = http.get("/v1/benchmarks/bch_missing/artifacts")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "benchmark_not_found"


# ============================================================================
# 4. preview 代理：站内 URL 同源重写
# ============================================================================


def test_artifact_preview_rewrites_internal_kernel_urls(tmp_path: Path) -> None:
    preview = {
        "status": "ready",
        "artifact": {
            "ref": "reports/report.html",
            "content_url": "/api/runs/run-1/attempts/att-1/artifacts/reports/report.html",
        },
        "pages": [
            {
                "number": 1,
                "image_url": "/api/runs/run-1/attempts/att-1/artifacts/page_0001.png",
            },
            {
                "number": 2,
                "url": "/runs/run-1/attempts/att-1/artifacts/page_0002.png",
            },
            {
                "number": 3,
                "src": "http://kernel.example/api/runs/run-1/attempts/att-1/artifacts/page_0003.png",
            },
            {
                "number": 4,
                "image_data_uri": "data:image/png;base64,AAAA",
            },
        ],
        "note": "see /runs/run-1/attempts/att-1/artifact-previews/reports/report.html",
        "plain": "not-a-kernel-url",
        "nested": {"urls": ["/api/runs/run-2/attempts/x/artifacts/a%20b.png"]},
    }
    kernel = ArtifactKernel(
        previews={("run-1", "att-1", "reports/report.html"): preview}
    )
    http, _db = _make_app(tmp_path, kernel)

    response = http.get(
        "/v1/kernel/runs/run-1/attempts/att-1/artifact-previews/reports/report.html"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["artifact"]["content_url"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/reports/report.html"
    )
    assert body["pages"][0]["image_url"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/page_0001.png"
    )
    assert body["pages"][1]["url"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/page_0002.png"
    )
    assert body["pages"][2]["src"] == (
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/page_0003.png"
    )
    # data URI 与普通字符串保持原样
    assert body["pages"][3]["image_data_uri"].startswith("data:image/png;base64,")
    assert body["plain"] == "not-a-kernel-url"
    # 字符串中间出现的 /runs/ 不是 URL 前缀 → 不改写
    assert body["note"].startswith("see /runs/")
    assert body["nested"]["urls"] == [
        "/v1/kernel/runs/run-2/attempts/x/artifacts/a%20b.png"
    ]


def test_artifact_preview_unknown_path_is_proxied_error(tmp_path: Path) -> None:
    http, _db = _make_app(tmp_path, ArtifactKernel())
    response = http.get(
        "/v1/kernel/runs/run-1/attempts/att-1/artifact-previews/missing.docx"
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "octagon_error"


# ============================================================================
# 5. 产物字节代理：nosniff + text/html 降级 + 二进制透传
# ============================================================================


def test_artifact_bytes_html_downgraded_to_plain_text(tmp_path: Path) -> None:
    html_body = b"<!doctype html><script>alert('xss')</script>"
    kernel = ArtifactKernel(
        files={
            ("run-1", "att-1", "reports/report.html"): (
                html_body,
                "text/html; charset=utf-8",
                {"Content-Disposition": "inline"},
            )
        }
    )
    http, _db = _make_app(tmp_path, kernel)

    response = http.get(
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/reports/report.html"
    )
    assert response.status_code == 200
    content_type = response.headers["content-type"]
    assert content_type.startswith("text/plain")
    assert "charset=utf-8" in content_type
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == "inline"
    assert response.content == html_body


def test_artifact_bytes_binary_passthrough(tmp_path: Path) -> None:
    pdf_body = b"%PDF-1.7\nbinary-bytes"
    kernel = ArtifactKernel(
        files={
            ("run-9", "att-9", "out/final.pdf"): (
                pdf_body,
                "application/pdf",
                {"Content-Disposition": "attachment; filename=final.pdf"},
            )
        }
    )
    http, _db = _make_app(tmp_path, kernel)

    response = http.get("/v1/kernel/runs/run-9/attempts/att-9/artifacts/out/final.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == (
        "attachment; filename=final.pdf"
    )
    assert response.content == pdf_body


def test_artifact_bytes_quotes_path_and_reports_kernel_error(tmp_path: Path) -> None:
    kernel = ArtifactKernel(
        files={
            ("run-1", "att-1", "reports/q3 final.pdf"): (
                b"data",
                "application/pdf",
                {},
            )
        },
        failing_attempts={"att-err"},
    )
    http, _db = _make_app(tmp_path, kernel)

    ok = http.get(
        "/v1/kernel/runs/run-1/attempts/att-1/artifacts/reports/q3%20final.pdf"
    )
    assert ok.status_code == 200
    requested = kernel.requests[-1]["path"]
    assert requested.endswith("/reports/q3 final.pdf")

    failed = http.get("/v1/kernel/runs/run-1/attempts/att-err/artifacts/a.pdf")
    assert failed.status_code == 502
    assert failed.json()["error"]["code"] == "octagon_error"