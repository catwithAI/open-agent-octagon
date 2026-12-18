"""Studio 独立 SQLite 存储层。

职责：
- 独立数据库（默认 ``skill_studio.db``），与 Octagon 内核 ``octagon.db`` 完全物理隔离；
- 管理 blade-hub 资产（``kind: skill | solution | plugin | miniapp``）；
- 注册不可变、内容寻址（SHA-256）的快照；
- 保存对比压测记录与只读版本化认证记录（SkillPassport）。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

ASSET_KINDS: tuple[str, ...] = ("skill", "solution", "plugin", "miniapp")
SNAPSHOT_SCHEMA_VERSION = "studio-snapshot-v1"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('skill', 'solution', 'plugin', 'miniapp')),
    blade_hub_asset_id TEXT NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'blade-hub',
    source_revision TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (kind, blade_hub_asset_id)
);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('skill', 'solution', 'plugin', 'miniapp')),
    blade_hub_asset_id TEXT NOT NULL,
    source TEXT NOT NULL,
    source_revision TEXT,
    canonical_json TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_snapshots (
    asset_pk TEXT NOT NULL REFERENCES assets(id),
    snapshot_hash TEXT NOT NULL REFERENCES snapshots(snapshot_hash),
    source_revision TEXT,
    registered_at TEXT NOT NULL,
    PRIMARY KEY (asset_pk, snapshot_hash)
);

CREATE TABLE IF NOT EXISTS benchmarks (
    id TEXT PRIMARY KEY,
    asset_pk TEXT NOT NULL REFERENCES assets(id),
    snapshot_hash TEXT NOT NULL REFERENCES snapshots(snapshot_hash),
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    request_json TEXT NOT NULL,
    run_spec_hash TEXT,
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS passports (
    passport_id TEXT PRIMARY KEY,
    asset_pk TEXT NOT NULL REFERENCES assets(id),
    snapshot_hash TEXT NOT NULL REFERENCES snapshots(snapshot_hash),
    benchmark_id TEXT NOT NULL UNIQUE REFERENCES benchmarks(id),
    asset_kind TEXT NOT NULL,
    blade_hub_asset_id TEXT NOT NULL,
    overall_decision TEXT NOT NULL,
    passport_hash TEXT NOT NULL,
    passport_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assets_blade_hub
    ON assets (blade_hub_asset_id, kind);
CREATE INDEX IF NOT EXISTS idx_asset_snapshots_asset
    ON asset_snapshots (asset_pk, registered_at);
CREATE INDEX IF NOT EXISTS idx_benchmarks_asset
    ON benchmarks (asset_pk, snapshot_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_passports_asset
    ON passports (asset_pk, snapshot_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_passports_blade_hub
    ON passports (blade_hub_asset_id, snapshot_hash, created_at);

-- 不可变约束：快照与认证记录一旦写入不允许更新或删除。
CREATE TRIGGER IF NOT EXISTS snapshots_immutable_update
BEFORE UPDATE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'snapshot_immutable');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_immutable_delete
BEFORE DELETE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'snapshot_immutable');
END;

CREATE TRIGGER IF NOT EXISTS passports_immutable_update
BEFORE UPDATE ON passports
BEGIN
    SELECT RAISE(ABORT, 'passport_immutable');
END;

CREATE TRIGGER IF NOT EXISTS passports_immutable_delete
BEFORE DELETE ON passports
BEGIN
    SELECT RAISE(ABORT, 'passport_immutable');
END;
"""


class StudioError(Exception):
    """Studio API 统一业务错误。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def canonical_json(value: Any) -> str:
    """稳定的规范化 JSON：键排序、无多余空白、保留 Unicode。"""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_prefixed(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def normalize_hash(value: str) -> str:
    raw = value.strip().lower()
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return "sha256:" + raw
    return raw


def _asset_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "asset_id": row["blade_hub_asset_id"],
        "name": row["name"],
        "source": row["source"],
        "source_revision": row["source_revision"],
        "metadata": json.loads(row["metadata_json"] or "{}"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class StudioDB:
    """独立 SQLite 访问对象（短连接 + WAL + 显式事务）。"""

    def __init__(self, path: str | os.PathLike[str] | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    # ---------- connection helpers ----------

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        if str(self.path) == ":memory:":
            raise StudioError(
                "unsupported_db_path",
                "StudioDB 需要文件路径以启用短连接事务，不支持 :memory:",
                500,
            )
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA_SQL)
            conn.commit()

    # ---------- assets ----------

    def register_asset(
        self,
        *,
        kind: str,
        asset_id: str,
        name: str | None = None,
        source: str = "blade-hub",
        source_revision: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in ASSET_KINDS:
            raise StudioError(
                "invalid_asset_kind",
                f"kind 必须是 {', '.join(ASSET_KINDS)} 之一",
                422,
            )
        blade_id = asset_id.strip()
        if not blade_id:
            raise StudioError("invalid_asset_id", "asset_id 不能为空", 422)
        now = utc_now()
        with self.connection() as conn, conn:
            existing = conn.execute(
                "SELECT * FROM assets WHERE kind = ? AND blade_hub_asset_id = ?",
                (kind, blade_id),
            ).fetchone()
            if existing is None:
                pk = "ast_" + uuid.uuid4().hex[:16]
                meta_json = canonical_json(dict(metadata) if metadata is not None else {})
                conn.execute(
                    "INSERT INTO assets(id, kind, blade_hub_asset_id, name, source,"
                    " source_revision, metadata_json, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        pk,
                        kind,
                        blade_id,
                        name or blade_id,
                        source,
                        source_revision,
                        meta_json,
                        now,
                        now,
                    ),
                )
            else:
                pk = existing["id"]
                merged_name = name if name is not None else existing["name"]
                merged_rev = (
                    source_revision
                    if source_revision is not None
                    else existing["source_revision"]
                )
                meta_json = (
                    canonical_json(dict(metadata))
                    if metadata is not None
                    else existing["metadata_json"]
                )
                conn.execute(
                    "UPDATE assets SET name = ?, source = ?, source_revision = ?,"
                    " metadata_json = ?, updated_at = ? WHERE id = ?",
                    (merged_name, source, merged_rev, meta_json, now, pk),
                )
            row = conn.execute("SELECT * FROM assets WHERE id = ?", (pk,)).fetchone()
        assert row is not None
        return _asset_row(row)

    def get_asset(self, asset_pk: str) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM assets WHERE id = ?", (asset_pk,)
            ).fetchone()
        if row is None:
            raise StudioError(
                "asset_not_found", f"asset {asset_pk!r} 不存在", 404
            )
        return _asset_row(row)

    def get_asset_by_blade_id(
        self, blade_hub_asset_id: str, kind: str | None = None
    ) -> dict[str, Any] | None:
        with self.connection() as conn:
            if kind is not None:
                row = conn.execute(
                    "SELECT * FROM assets WHERE blade_hub_asset_id = ? AND kind = ?",
                    (blade_hub_asset_id, kind),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM assets WHERE blade_hub_asset_id = ?"
                    " ORDER BY created_at LIMIT 1",
                    (blade_hub_asset_id,),
                ).fetchone()
        return _asset_row(row) if row is not None else None

    def list_assets(
        self, *, kind: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self.connection() as conn:
            if kind is not None:
                rows = conn.execute(
                    "SELECT * FROM assets WHERE kind = ?"
                    " ORDER BY created_at DESC, id DESC LIMIT ?",
                    (kind, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM assets ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [_asset_row(row) for row in rows]

    # ---------- snapshots ----------

    def create_snapshot(
        self,
        asset_pk: str,
        *,
        content: Mapping[str, Any],
        source_revision: str | None = None,
        expected_hash: str | None = None,
    ) -> dict[str, Any]:
        asset = self.get_asset(asset_pk)
        revision = (
            source_revision
            if source_revision is not None
            else asset["source_revision"]
        )
        payload = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "kind": asset["kind"],
            "asset_id": asset["asset_id"],
            "source": asset["source"],
            "source_revision": revision,
            "content": dict(content),
        }
        canonical = canonical_json(payload)
        digest = sha256_prefixed(canonical)
        if expected_hash is not None and normalize_hash(expected_hash) != digest:
            raise StudioError(
                "snapshot_hash_mismatch",
                f"期望快照 hash {normalize_hash(expected_hash)}，但计算结果为 {digest}",
                422,
            )
        now = utc_now()
        size = len(canonical.encode("utf-8"))
        with self.connection() as conn, conn:
            existing = conn.execute(
                "SELECT canonical_json FROM snapshots WHERE snapshot_hash = ?",
                (digest,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO snapshots(snapshot_hash, kind, blade_hub_asset_id,"
                    " source, source_revision, canonical_json, size_bytes, created_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (
                        digest,
                        asset["kind"],
                        asset["asset_id"],
                        asset["source"],
                        revision,
                        canonical,
                        size,
                        now,
                    ),
                )
            elif existing["canonical_json"] != canonical:
                raise StudioError(
                    "snapshot_hash_collision",
                    f"快照 hash {digest} 已存在但内容不一致",
                    500,
                )
            conn.execute(
                "INSERT OR IGNORE INTO asset_snapshots(asset_pk, snapshot_hash,"
                " source_revision, registered_at) VALUES(?,?,?,?)",
                (asset_pk, digest, revision, now),
            )
        return self.get_snapshot(digest)

    def _snapshot_row_to_dict(
        self, row: sqlite3.Row, studio_asset_id: str | None
    ) -> dict[str, Any]:
        payload = json.loads(row["canonical_json"])
        return {
            "snapshot_hash": row["snapshot_hash"],
            "studio_asset_id": studio_asset_id,
            "kind": row["kind"],
            "asset_id": row["blade_hub_asset_id"],
            "source": row["source"],
            "source_revision": row["source_revision"],
            "content": payload.get("content", {}),
            "size_bytes": row["size_bytes"],
            "created_at": row["created_at"],
        }

    def get_snapshot(self, snapshot_hash: str) -> dict[str, Any]:
        digest = normalize_hash(snapshot_hash)
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_hash = ?", (digest,)
            ).fetchone()
            if row is None:
                raise StudioError(
                    "snapshot_not_found", f"snapshot {snapshot_hash!r} 不存在", 404
                )
            link = conn.execute(
                "SELECT asset_pk FROM asset_snapshots WHERE snapshot_hash = ?"
                " ORDER BY registered_at LIMIT 1",
                (digest,),
            ).fetchone()
        studio_asset_id = link["asset_pk"] if link is not None else None
        return self._snapshot_row_to_dict(row, studio_asset_id)

    def get_asset_snapshot(
        self, asset_pk: str, snapshot_hash: str
    ) -> dict[str, Any]:
        digest = normalize_hash(snapshot_hash)
        with self.connection() as conn:
            link = conn.execute(
                "SELECT 1 FROM asset_snapshots WHERE asset_pk = ? AND snapshot_hash = ?",
                (asset_pk, digest),
            ).fetchone()
            if link is None:
                raise StudioError(
                    "snapshot_not_registered_for_asset",
                    f"snapshot {snapshot_hash!r} 未注册到资产 {asset_pk!r}",
                    404,
                )
            row = conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_hash = ?", (digest,)
            ).fetchone()
        if row is None:
            raise StudioError(
                "snapshot_not_found", f"snapshot {snapshot_hash!r} 不存在", 404
            )
        return self._snapshot_row_to_dict(row, asset_pk)

    def list_asset_snapshots(self, asset_pk: str) -> list[dict[str, Any]]:
        self.get_asset(asset_pk)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT s.* FROM snapshots s"
                " JOIN asset_snapshots a ON a.snapshot_hash = s.snapshot_hash"
                " WHERE a.asset_pk = ?"
                " ORDER BY a.registered_at DESC, s.snapshot_hash",
                (asset_pk,),
            ).fetchall()
        return [self._snapshot_row_to_dict(row, asset_pk) for row in rows]

    # ---------- benchmarks ----------

    def create_benchmark(
        self,
        *,
        asset_pk: str,
        snapshot_hash: str,
        request: Mapping[str, Any],
        run_spec_hash: str | None = None,
    ) -> dict[str, Any]:
        benchmark_id = "bch_" + uuid.uuid4().hex[:16]
        now = utc_now()
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO benchmarks(id, asset_pk, snapshot_hash, status,"
                " request_json, run_spec_hash, created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    benchmark_id,
                    asset_pk,
                    normalize_hash(snapshot_hash),
                    "running",
                    canonical_json(dict(request)),
                    run_spec_hash,
                    now,
                ),
            )
        return self.get_benchmark(benchmark_id)

    def complete_benchmark(
        self, benchmark_id: str, result: Mapping[str, Any]
    ) -> None:
        with self.connection() as conn, conn:
            cur = conn.execute(
                "UPDATE benchmarks SET status = 'completed', result_json = ?,"
                " error_json = NULL, completed_at = ? WHERE id = ?",
                (canonical_json(dict(result)), utc_now(), benchmark_id),
            )
            if cur.rowcount == 0:
                raise StudioError(
                    "benchmark_not_found", f"benchmark {benchmark_id!r} 不存在", 404
                )

    def fail_benchmark(
        self, benchmark_id: str, error: Mapping[str, Any]
    ) -> None:
        with self.connection() as conn, conn:
            conn.execute(
                "UPDATE benchmarks SET status = 'failed', error_json = ?,"
                " completed_at = ? WHERE id = ?",
                (canonical_json(dict(error)), utc_now(), benchmark_id),
            )

    def _benchmark_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "benchmark_id": row["id"],
            "status": row["status"],
            "studio_asset_id": row["asset_pk"],
            "snapshot_hash": row["snapshot_hash"],
            "request": json.loads(row["request_json"]),
            "run_spec_hash": row["run_spec_hash"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "error": json.loads(row["error_json"]) if row["error_json"] else None,
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
            "kind": row["asset_kind"],
            "asset_id": row["blade_hub_asset_id"],
        }

    def get_benchmark(self, benchmark_id: str) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT b.*, a.kind AS asset_kind,"
                " a.blade_hub_asset_id AS blade_hub_asset_id"
                " FROM benchmarks b JOIN assets a ON a.id = b.asset_pk"
                " WHERE b.id = ?",
                (benchmark_id,),
            ).fetchone()
        if row is None:
            raise StudioError(
                "benchmark_not_found", f"benchmark {benchmark_id!r} 不存在", 404
            )
        return self._benchmark_row_to_dict(row)

    def list_benchmarks(
        self,
        *,
        asset_pk: str | None = None,
        snapshot_hash: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if asset_pk is not None:
            clauses.append("b.asset_pk = ?")
            params.append(asset_pk)
        if snapshot_hash is not None:
            clauses.append("b.snapshot_hash = ?")
            params.append(normalize_hash(snapshot_hash))
        if status is not None:
            clauses.append("b.status = ?")
            params.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT b.*, a.kind AS asset_kind,"
                " a.blade_hub_asset_id AS blade_hub_asset_id"
                " FROM benchmarks b JOIN assets a ON a.id = b.asset_pk"
                f"{where} ORDER BY b.created_at DESC, b.id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._benchmark_row_to_dict(row) for row in rows]

    # ---------- passports（认证记录） ----------

    def save_passport(
        self,
        passport: Mapping[str, Any],
        *,
        asset_pk: str,
        benchmark_id: str,
    ) -> tuple[dict[str, Any], bool]:
        passport_id = str(passport["passport_id"])
        existing = self.get_passport_by_id(passport_id, raise_missing=False)
        if existing is not None:
            return existing, False
        existing_for_benchmark = self.get_passport_by_benchmark(benchmark_id)
        if existing_for_benchmark is not None:
            return existing_for_benchmark, False
        now = utc_now()
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO passports(passport_id, asset_pk, snapshot_hash,"
                " benchmark_id, asset_kind, blade_hub_asset_id, overall_decision,"
                " passport_hash, passport_json, created_at, expires_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    passport_id,
                    asset_pk,
                    passport["asset"]["snapshot_hash"],
                    benchmark_id,
                    passport["asset"]["kind"],
                    passport["asset"]["asset_id"],
                    passport["summary"]["overall_decision"],
                    passport["passport_hash"],
                    canonical_json(dict(passport)),
                    passport["generated_at"],
                    passport["expires_at"],
                ),
            )
        return dict(passport), True

    def get_passport_by_id(
        self, passport_id: str, *, raise_missing: bool = True
    ) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT passport_json FROM passports WHERE passport_id = ?",
                (passport_id,),
            ).fetchone()
        if row is None:
            if raise_missing:
                raise StudioError(
                    "passport_not_found",
                    f"passport {passport_id!r} 不存在",
                    404,
                )
            return None
        return json.loads(row["passport_json"])

    def get_passport(self, passport_id: str) -> dict[str, Any]:
        passport = self.get_passport_by_id(passport_id)
        assert passport is not None
        return passport

    def get_passport_by_benchmark(
        self, benchmark_id: str
    ) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT passport_json FROM passports WHERE benchmark_id = ?",
                (benchmark_id,),
            ).fetchone()
        return json.loads(row["passport_json"]) if row is not None else None

    def list_passports(
        self,
        *,
        studio_asset_id: str | None = None,
        blade_hub_asset_id: str | None = None,
        snapshot_hash: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if studio_asset_id is not None:
            clauses.append("asset_pk = ?")
            params.append(studio_asset_id)
        if blade_hub_asset_id is not None:
            clauses.append("blade_hub_asset_id = ?")
            params.append(blade_hub_asset_id)
        if snapshot_hash is not None:
            clauses.append("snapshot_hash = ?")
            params.append(normalize_hash(snapshot_hash))
        if kind is not None:
            clauses.append("asset_kind = ?")
            params.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT passport_json FROM passports"
                f"{where} ORDER BY created_at DESC, passport_id DESC LIMIT ?",
                params,
            ).fetchall()
        return [json.loads(row["passport_json"]) for row in rows]

    def latest_passport(
        self,
        *,
        studio_asset_id: str | None = None,
        blade_hub_asset_id: str | None = None,
        snapshot_hash: str | None = None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if studio_asset_id is not None:
            clauses.append("asset_pk = ?")
            params.append(studio_asset_id)
        if blade_hub_asset_id is not None:
            clauses.append("blade_hub_asset_id = ?")
            params.append(blade_hub_asset_id)
        if snapshot_hash is not None:
            clauses.append("snapshot_hash = ?")
            params.append(normalize_hash(snapshot_hash))
        if kind is not None:
            clauses.append("asset_kind = ?")
            params.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT passport_json FROM passports"
                f"{where} ORDER BY created_at DESC, passport_id DESC LIMIT 1",
                params,
            ).fetchone()
        if row is None:
            raise StudioError(
                "passport_not_found",
                "未找到匹配的 SkillPassport",
                404,
            )
        return json.loads(row["passport_json"])


__all__ = [
    "ASSET_KINDS",
    "SNAPSHOT_SCHEMA_VERSION",
    "StudioDB",
    "StudioError",
    "canonical_json",
    "normalize_hash",
    "sha256_prefixed",
    "utc_now",
]
