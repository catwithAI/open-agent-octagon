from __future__ import annotations

import sqlite3

import httpx
import pytest

from backend.skill_eval.api import create_app
from backend.skill_eval.service import SkillService

from .test_drafts import service  # noqa: F401
from .test_imports import imported


async def test_publish_snapshot_creates_immutable_release_and_preserves_original(service):
    item = imported(service)
    # Create an edited snapshot distinct from the original release snapshot.
    snap = service.snapshot_draft(
        item["draft"]["id"],
        1,
        [{"op": "write", "path": "scripts/helper.py", "text": "print('win')\n", "mode": 0o644}],
    )
    app = create_app(service)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        resp = await client.post(
            f"/api/skill-eval/versions/{snap['id']}/publish",
            json={"version": " 1.0.0 "},
        )
        assert resp.status_code == 201, resp.text
        created = resp.json()
        assert created["skill_id"] == item["skill"]["id"]
        assert created["version_label"] == "1.0.0"
        assert created["status"] == "published"
        assert created["current_version_id"] == snap["id"]
        assert created["published_at"] is not None

        # Matches get_release shape exactly.
        fetched = await client.get(f"/api/skill-eval/releases/{created['id']}")
        assert fetched.status_code == 200
        assert fetched.json() == created

        # Original release is untouched and still unpublished.
        original = await client.get(f"/api/skill-eval/releases/{item['release']['id']}")
        assert original.status_code == 200
        assert original.json()["status"] == "unpublished"
        assert original.json()["current_version_id"] == item["snapshot"]["id"]
        assert original.json()["revision"] == item["release"]["revision"]

    # Published release is immutable at the SQLite trigger layer.
    with service.repo.transaction() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute(
                "UPDATE skill_eval_releases SET revision = revision + 1 WHERE id = ?",
                (created["id"],),
            )


async def test_publish_snapshot_conflict_not_found_and_validation(service):
    item = imported(service)
    snap_id = item["snapshot"]["id"]
    app = create_app(service)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        # Duplicate of existing unpublished release label -> 409.
        dup_existing = await client.post(
            f"/api/skill-eval/versions/{snap_id}/publish",
            json={"version": "0.0.1"},
        )
        assert dup_existing.status_code == 409
        assert dup_existing.json()["error"]["code"] == "version_conflict"

        # First publish succeeds -> 201.
        first = await client.post(
            f"/api/skill-eval/versions/{snap_id}/publish",
            json={"version": "2.0.0"},
        )
        assert first.status_code == 201

        # Duplicate of published release label -> 409.
        dup_published = await client.post(
            f"/api/skill-eval/versions/{snap_id}/publish",
            json={"version": "2.0.0"},
        )
        assert dup_published.status_code == 409

        # Unknown snapshot id -> 404.
        missing = await client.post(
            "/api/skill-eval/versions/nonexistent-version-id/publish",
            json={"version": "3.0.0"},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "not_found"

        # Empty / whitespace-only version -> 422.
        empty = await client.post(
            f"/api/skill-eval/versions/{snap_id}/publish",
            json={"version": ""},
        )
        assert empty.status_code == 422

        blank = await client.post(
            f"/api/skill-eval/versions/{snap_id}/publish",
            json={"version": "   "},
        )
        assert blank.status_code == 422


async def test_publish_snapshot_enforces_scope_isolation(service, tmp_path):
    item = imported(service)
    outsider = SkillService(service.repo.db_path, service.store.root.parent, scope="other-scope")
    outsider.store = service.store
    app = create_app(outsider)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        resp = await client.post(
            f"/api/skill-eval/versions/{item['snapshot']['id']}/publish",
            json={"version": "9.9.9"},
        )
        assert resp.status_code == 404
