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
from typing import Any, Iterator, Mapping, Sequence

ASSET_KINDS: tuple[str, ...] = ("skill", "solution", "plugin", "miniapp")
SNAPSHOT_SCHEMA_VERSION = "studio-snapshot-v1"

#: 人工评定的合法档位，以及未显式给分时的默认分值。
ATTEMPT_REVIEW_RATINGS: tuple[str, ...] = ("good", "flawed", "bad")
DEFAULT_ATTEMPT_REVIEW_SCORES: dict[str, int] = {"good": 100, "flawed": 60, "bad": 20}

#: P0/P1/P2 Bug 登记的合法级别与状态。
ISSUE_SEVERITIES: tuple[str, ...] = ("P0", "P1", "P2")
ISSUE_STATUSES: tuple[str, ...] = ("open", "resolved")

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
    parent_snapshot_hash TEXT,
    note TEXT,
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
    completed_at TEXT,
    mode TEXT,
    parent_benchmark_id TEXT,
    progress_json TEXT
);

CREATE TABLE IF NOT EXISTS attempt_reviews (
    benchmark_id TEXT NOT NULL REFERENCES benchmarks(id),
    attempt_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    model TEXT NOT NULL,
    rating TEXT NOT NULL CHECK (rating IN ('good', 'flawed', 'bad')),
    score INTEGER,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (benchmark_id, attempt_id)
);

CREATE TABLE IF NOT EXISTS benchmark_issues (
    id TEXT PRIMARY KEY,
    benchmark_id TEXT NOT NULL REFERENCES benchmarks(id),
    attempt_id TEXT,
    agent TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL CHECK (severity IN ('P0', 'P1', 'P2')),
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    artifact_path TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS test_cases (
    id TEXT PRIMARY KEY,
    asset_pk TEXT NOT NULL REFERENCES assets(id),
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    expected_checks_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
CREATE INDEX IF NOT EXISTS idx_attempt_reviews_benchmark
    ON attempt_reviews (benchmark_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_benchmark_issues_benchmark
    ON benchmark_issues (benchmark_id, severity, created_at);
CREATE INDEX IF NOT EXISTS idx_test_cases_asset
    ON test_cases (asset_pk, created_at);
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

#: 幂等增量迁移表：``{table: [(column, sql_type)]}``。
#: 只在 ``PRAGMA table_info`` 显示列缺失时 ``ALTER TABLE ... ADD COLUMN``，
#: 不会触碰既有数据，也不会影响 snapshots / passports 的不可变触发器。
MIGRATION_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "asset_snapshots": (
        ("parent_snapshot_hash", "TEXT"),
        ("note", "TEXT"),
    ),
    "benchmarks": (
        ("mode", "TEXT"),
        ("parent_benchmark_id", "TEXT"),
        ("progress_json", "TEXT"),
    ),
}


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


def _row_value(row: sqlite3.Row, key: str) -> Any:
    """安全读取可选列（老库尚未迁移时返回 None）。"""
    try:
        return row[key]
    except (IndexError, KeyError):
        return None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def migrate_schema(conn: sqlite3.Connection) -> list[str]:
    """幂等补齐新增可空列，返回本次实际执行的 ALTER 语句描述。"""
    applied: list[str] = []
    for table, columns in MIGRATION_COLUMNS.items():
        existing = _table_columns(conn, table)
        if not existing:
            continue
        for column, sql_type in columns:
            if column in existing:
                continue
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
            applied.append(f"{table}.{column}")
    return applied


def observation_treatment_decision(observation: Mapping[str, Any]) -> str | None:
    """从观测中归一实验组裁决（``infra_error`` 不计入能力失败）。"""
    treatment = observation.get("treatment")
    if not isinstance(treatment, Mapping):
        return None
    verdict = treatment.get("verdict")
    verdict = verdict if isinstance(verdict, Mapping) else {}
    evidence = treatment.get("evidence")
    evidence = evidence if isinstance(evidence, Mapping) else {}
    raw = verdict.get("decision")
    if raw == "infra_error" or evidence.get("failure_kind") == "infra":
        return "infra_error"
    if raw in ("pass", "warn", "block"):
        return str(raw)
    return "block"


def summarize_benchmark_result(record: Mapping[str, Any]) -> dict[str, Any]:
    """把一次完成的压测结果压缩成版本演进表所需的稳定性摘要。"""
    result = record.get("result")
    result = result if isinstance(result, Mapping) else {}
    observations = [
        obs
        for obs in (result.get("observations") or [])
        if isinstance(obs, Mapping)
    ]
    per_model: dict[tuple[str, str, str], dict[str, Any]] = {}
    total_runs = 0
    passed_runs = 0
    infra_runs = 0
    score_sum = 0.0
    for observation in observations:
        decision = observation_treatment_decision(observation)
        if decision is None:
            continue
        total_runs += 1
        if decision == "pass":
            passed_runs += 1
            score_sum += 1.0
        elif decision == "infra_error":
            infra_runs += 1
        elif decision == "warn":
            score_sum += 0.5
        key = (
            str(observation.get("agent") or ""),
            str(observation.get("model") or ""),
            str(observation.get("policy_mode") or "eval_unrestricted"),
        )
        bucket = per_model.setdefault(
            key,
            {
                "agent": key[0],
                "model": key[1],
                "policy_mode": key[2],
                "runs": 0,
                "passed_runs": 0,
                "infra_runs": 0,
                "pass_rate": None,
                "avg_decision_score": None,
            },
        )
        bucket["runs"] += 1
        if decision == "pass":
            bucket["passed_runs"] += 1
            bucket["_score_sum"] = bucket.get("_score_sum", 0.0) + 1.0
        elif decision == "infra_error":
            bucket["infra_runs"] += 1
        elif decision == "warn":
            bucket["_score_sum"] = bucket.get("_score_sum", 0.0) + 0.5
    capability_runs = total_runs - infra_runs
    for bucket in per_model.values():
        bucket_capability = bucket["runs"] - bucket["infra_runs"]
        bucket["capability_runs"] = bucket_capability
        bucket["pass_rate"] = (
            round(bucket["passed_runs"] / bucket_capability, 6)
            if bucket_capability
            else None
        )
        bucket["avg_decision_score"] = (
            round(bucket.pop("_score_sum", 0.0) / bucket_capability, 6)
            if bucket_capability
            else None
        )
    request = record.get("request")
    request = request if isinstance(request, Mapping) else {}
    result_metadata = result.get("metadata")
    result_metadata = result_metadata if isinstance(result_metadata, Mapping) else {}
    request_metadata = request.get("metadata")
    request_metadata = (
        request_metadata if isinstance(request_metadata, Mapping) else {}
    )
    return {
        "benchmark_id": record.get("benchmark_id"),
        "status": record.get("status"),
        "mode": record.get("mode") or result.get("mode"),
        "parent_benchmark_id": record.get("parent_benchmark_id"),
        "created_at": record.get("created_at"),
        "completed_at": record.get("completed_at") or result.get("completed_at"),
        # Prompt-First 展示所需：``env_ref.name == '__adhoc__'`` 时前端改读
        # ``metadata.adhoc_prompt`` 而不是展示裸场景名。
        "env_ref": result.get("env_ref") or request.get("env_ref"),
        "metadata": {**request_metadata, **result_metadata},
        "total_runs": total_runs,
        "passed_runs": passed_runs,
        "infra_runs": infra_runs,
        "capability_runs": capability_runs,
        "pass_rate": (
            round(passed_runs / capability_runs, 6) if capability_runs else None
        ),
        "avg_decision_score": (
            round(score_sum / capability_runs, 6) if capability_runs else None
        ),
        "per_model": list(per_model.values()),
    }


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


def _default_test_case_name(prompt: str, max_len: int = 40) -> str:
    """未显式命名时，用 Prompt 首行生成可读的用例名。"""
    first_line = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    if len(first_line) <= max_len:
        return first_line or "未命名用例"
    return first_line[: max_len - 1] + "…"


def _attempt_review_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "benchmark_id": row["benchmark_id"],
        "attempt_id": row["attempt_id"],
        "agent": row["agent"],
        "model": row["model"],
        "rating": row["rating"],
        "score": row["score"],
        "note": row["note"],
        "updated_at": row["updated_at"],
    }


def _benchmark_issue_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "benchmark_id": row["benchmark_id"],
        "attempt_id": row["attempt_id"],
        "agent": row["agent"],
        "model": row["model"],
        "severity": row["severity"],
        "title": row["title"],
        "detail": row["detail"],
        "artifact_path": row["artifact_path"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _empty_issue_counts() -> dict[str, int]:
    """计数骨架：固定键顺序，缺省为 0，避免调用方 KeyError。"""
    return {"P0": 0, "P1": 0, "P2": 0, "total": 0, "open": 0, "resolved": 0}


def _test_case_row(row: sqlite3.Row) -> dict[str, Any]:
    try:
        checks = json.loads(row["expected_checks_json"] or "[]")
    except (TypeError, ValueError):
        checks = []
    return {
        "id": row["id"],
        "asset_pk": row["asset_pk"],
        "name": row["name"],
        "prompt": row["prompt"],
        "expected_checks": checks if isinstance(checks, list) else [],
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
            # 兼容旧库的增量迁移（新增可空列，不破坏已有数据与不可变触发器）。
            migrate_schema(conn)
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

    # ---------- test cases（Prompt-First 常用用例） ----------

    def create_test_case(
        self,
        asset_pk: str,
        *,
        name: str | None = None,
        prompt: str,
        expected_checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """保存一条可复用的 Prompt-First 测试用例（绑定 Studio 资产）。"""
        self.get_asset(asset_pk)  # 资产不存在 → 404
        prompt_text = (prompt or "").strip()
        if not prompt_text:
            raise StudioError("invalid_prompt", "测试 Prompt 不能为空", 422)
        checks = [
            str(item).strip()
            for item in (expected_checks or [])
            if str(item).strip()
        ]
        case_id = "tcs_" + uuid.uuid4().hex[:16]
        now = utc_now()
        display_name = (name or "").strip() or _default_test_case_name(prompt_text)
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO test_cases(id, asset_pk, name, prompt,"
                " expected_checks_json, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    case_id,
                    asset_pk,
                    display_name,
                    prompt_text,
                    canonical_json(checks),
                    now,
                    now,
                ),
            )
        return self.get_test_case(case_id)

    def list_test_cases(self, asset_pk: str) -> list[dict[str, Any]]:
        self.get_asset(asset_pk)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM test_cases WHERE asset_pk = ?"
                " ORDER BY created_at DESC, id DESC",
                (asset_pk,),
            ).fetchall()
        return [_test_case_row(row) for row in rows]

    def get_test_case(self, case_id: str) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM test_cases WHERE id = ?", (case_id,)
            ).fetchone()
        if row is None:
            raise StudioError(
                "test_case_not_found", f"测试用例 {case_id!r} 不存在", 404
            )
        return _test_case_row(row)

    def delete_test_case(
        self, case_id: str, *, asset_pk: str | None = None
    ) -> bool:
        with self.connection() as conn, conn:
            if asset_pk is not None:
                cursor = conn.execute(
                    "DELETE FROM test_cases WHERE id = ? AND asset_pk = ?",
                    (case_id, asset_pk),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM test_cases WHERE id = ?", (case_id,)
                )
            if cursor.rowcount == 0:
                raise StudioError(
                    "test_case_not_found", f"测试用例 {case_id!r} 不存在", 404
                )
        return True

    # ---------- snapshots ----------

    def create_snapshot(
        self,
        asset_pk: str,
        *,
        content: Mapping[str, Any],
        source_revision: str | None = None,
        expected_hash: str | None = None,
        parent_snapshot_hash: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        asset = self.get_asset(asset_pk)
        revision = (
            source_revision
            if source_revision is not None
            else asset["source_revision"]
        )
        parent = (
            normalize_hash(parent_snapshot_hash)
            if parent_snapshot_hash and parent_snapshot_hash.strip()
            else None
        )
        if parent is not None:
            with self.connection() as conn:
                parent_row = conn.execute(
                    "SELECT 1 FROM snapshots WHERE snapshot_hash = ?", (parent,)
                ).fetchone()
            if parent_row is None:
                raise StudioError(
                    "parent_snapshot_not_found",
                    f"parent snapshot {parent_snapshot_hash!r} 不存在",
                    404,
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
                " source_revision, registered_at, parent_snapshot_hash, note)"
                " VALUES(?,?,?,?,?,?)",
                (asset_pk, digest, revision, now, parent, note),
            )
            # 同一快照被重复登记时，允许补充血缘/备注（快照本体仍不可变）。
            if parent is not None or note is not None:
                conn.execute(
                    "UPDATE asset_snapshots SET"
                    " parent_snapshot_hash = COALESCE(?, parent_snapshot_hash),"
                    " note = COALESCE(?, note)"
                    " WHERE asset_pk = ? AND snapshot_hash = ?",
                    (parent, note, asset_pk, digest),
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
            "parent_snapshot_hash": _row_value(row, "parent_snapshot_hash"),
            "note": _row_value(row, "note"),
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
                "SELECT asset_pk, parent_snapshot_hash, note FROM asset_snapshots"
                " WHERE snapshot_hash = ? ORDER BY registered_at LIMIT 1",
                (digest,),
            ).fetchone()
        if link is None:
            return self._snapshot_row_to_dict(row, None)
        snapshot = self._snapshot_row_to_dict(row, link["asset_pk"])
        snapshot["parent_snapshot_hash"] = link["parent_snapshot_hash"]
        snapshot["note"] = link["note"]
        return snapshot

    def get_asset_snapshot(
        self, asset_pk: str, snapshot_hash: str
    ) -> dict[str, Any]:
        digest = normalize_hash(snapshot_hash)
        with self.connection() as conn:
            link = conn.execute(
                "SELECT parent_snapshot_hash, note FROM asset_snapshots"
                " WHERE asset_pk = ? AND snapshot_hash = ?",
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
        snapshot = self._snapshot_row_to_dict(row, asset_pk)
        snapshot["parent_snapshot_hash"] = link["parent_snapshot_hash"]
        snapshot["note"] = link["note"]
        return snapshot

    def list_asset_snapshots(self, asset_pk: str) -> list[dict[str, Any]]:
        self.get_asset(asset_pk)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT s.*, a.parent_snapshot_hash AS parent_snapshot_hash,"
                " a.note AS note FROM snapshots s"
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
        mode: str | None = None,
        parent_benchmark_id: str | None = None,
    ) -> dict[str, Any]:
        benchmark_id = "bch_" + uuid.uuid4().hex[:16]
        now = utc_now()
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO benchmarks(id, asset_pk, snapshot_hash, status,"
                " request_json, run_spec_hash, created_at, mode, parent_benchmark_id)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    benchmark_id,
                    asset_pk,
                    normalize_hash(snapshot_hash),
                    "running",
                    canonical_json(dict(request)),
                    run_spec_hash,
                    now,
                    mode,
                    parent_benchmark_id,
                ),
            )
        return self.get_benchmark(benchmark_id)

    def update_benchmark_progress(
        self, benchmark_id: str, progress: Mapping[str, Any]
    ) -> None:
        """异步压测运行中实时落盘逐目标进度（不影响 completed 结果）。"""
        with self.connection() as conn, conn:
            cur = conn.execute(
                "UPDATE benchmarks SET progress_json = ? WHERE id = ?",
                (canonical_json(dict(progress)), benchmark_id),
            )
            if cur.rowcount == 0:
                raise StudioError(
                    "benchmark_not_found", f"benchmark {benchmark_id!r} 不存在", 404
                )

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
            "mode": _row_value(row, "mode"),
            "parent_benchmark_id": _row_value(row, "parent_benchmark_id"),
            "progress": (
                json.loads(row["progress_json"])
                if _row_value(row, "progress_json")
                else None
            ),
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
        parent_benchmark_id: str | None = None,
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
        if parent_benchmark_id is not None:
            clauses.append("b.parent_benchmark_id = ?")
            params.append(parent_benchmark_id)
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

    # ---------- attempt reviews（人工评定 + 问题备注） ----------

    def _ensure_benchmark(self, benchmark_id: str) -> None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM benchmarks WHERE id = ?", (benchmark_id,)
            ).fetchone()
        if row is None:
            raise StudioError(
                "benchmark_not_found", f"benchmark {benchmark_id!r} 不存在", 404
            )

    def upsert_attempt_review(
        self,
        benchmark_id: str,
        attempt_id: str,
        *,
        agent: str,
        model: str,
        rating: str,
        score: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """写入/更新一条人工评定（同一 benchmark + attempt 只有一条）。"""
        if rating not in ATTEMPT_REVIEW_RATINGS:
            raise StudioError(
                "invalid_review_rating",
                f"rating 必须是 {' / '.join(ATTEMPT_REVIEW_RATINGS)} 之一",
                422,
            )
        if score is None:
            resolved_score = DEFAULT_ATTEMPT_REVIEW_SCORES[rating]
        elif isinstance(score, bool) or not isinstance(score, int):
            raise StudioError(
                "invalid_review_score", "score 必须是 0-100 的整数", 422
            )
        elif not 0 <= score <= 100:
            raise StudioError(
                "invalid_review_score", "score 必须在 0-100 之间", 422
            )
        else:
            resolved_score = score
        attempt_text = str(attempt_id or "").strip()
        if not attempt_text:
            raise StudioError("invalid_attempt_id", "attempt_id 不能为空", 422)
        agent_text = str(agent or "").strip()
        model_text = str(model or "").strip()
        if not agent_text or not model_text:
            raise StudioError(
                "invalid_review_target", "agent 与 model 不能为空", 422
            )
        self._ensure_benchmark(benchmark_id)
        now = utc_now()
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO attempt_reviews(benchmark_id, attempt_id, agent,"
                " model, rating, score, note, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(benchmark_id, attempt_id) DO UPDATE SET"
                " agent = excluded.agent, model = excluded.model,"
                " rating = excluded.rating, score = excluded.score,"
                " note = excluded.note, updated_at = excluded.updated_at",
                (
                    benchmark_id,
                    attempt_text,
                    agent_text,
                    model_text,
                    rating,
                    resolved_score,
                    str(note or ""),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM attempt_reviews WHERE benchmark_id = ?"
                " AND attempt_id = ?",
                (benchmark_id, attempt_text),
            ).fetchone()
        assert row is not None
        return _attempt_review_row(row)

    def list_attempt_reviews(self, benchmark_id: str) -> list[dict[str, Any]]:
        self._ensure_benchmark(benchmark_id)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM attempt_reviews WHERE benchmark_id = ?"
                " ORDER BY updated_at DESC, attempt_id",
                (benchmark_id,),
            ).fetchall()
        return [_attempt_review_row(row) for row in rows]

    def delete_attempt_review(self, benchmark_id: str, attempt_id: str) -> bool:
        with self.connection() as conn, conn:
            cursor = conn.execute(
                "DELETE FROM attempt_reviews WHERE benchmark_id = ?"
                " AND attempt_id = ?",
                (benchmark_id, str(attempt_id or "")),
            )
        return cursor.rowcount > 0

    # ---------- benchmark issues（P0 / P1 / P2 Bug 登记） ----------

    def create_benchmark_issue(
        self,
        benchmark_id: str,
        *,
        severity: str,
        title: str,
        detail: str = "",
        attempt_id: str | None = None,
        agent: str = "",
        model: str = "",
        artifact_path: str | None = None,
    ) -> dict[str, Any]:
        """登记一条 P0/P1/P2 问题（绑定 benchmark，可选 attempt / 产物路径）。"""
        if severity not in ISSUE_SEVERITIES:
            raise StudioError(
                "invalid_issue_severity",
                f"severity 必须是 {' / '.join(ISSUE_SEVERITIES)} 之一",
                422,
            )
        title_text = str(title or "").strip()
        if not title_text:
            raise StudioError("invalid_issue_title", "问题标题不能为空", 422)
        self._ensure_benchmark(benchmark_id)
        issue_id = f"iss_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        attempt_text = str(attempt_id or "").strip() or None
        artifact_text = str(artifact_path or "").strip() or None
        with self.connection() as conn, conn:
            conn.execute(
                "INSERT INTO benchmark_issues(id, benchmark_id, attempt_id, agent,"
                " model, severity, title, detail, artifact_path, status,"
                " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    issue_id,
                    benchmark_id,
                    attempt_text,
                    str(agent or "").strip(),
                    str(model or "").strip(),
                    severity,
                    title_text,
                    str(detail or ""),
                    artifact_text,
                    "open",
                    now,
                    now,
                ),
            )
        return self.get_benchmark_issue(benchmark_id, issue_id)

    def get_benchmark_issue(
        self, benchmark_id: str, issue_id: str
    ) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM benchmark_issues WHERE benchmark_id = ? AND id = ?",
                (benchmark_id, issue_id),
            ).fetchone()
        if row is None:
            raise StudioError(
                "benchmark_issue_not_found",
                f"benchmark {benchmark_id!r} 下的问题 {issue_id!r} 不存在",
                404,
            )
        return _benchmark_issue_row(row)

    def list_benchmark_issues(self, benchmark_id: str) -> dict[str, Any]:
        """列出问题并按 P0→P2 / open→resolved / created_at ASC 排序。"""
        self._ensure_benchmark(benchmark_id)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM benchmark_issues WHERE benchmark_id = ?"
                " ORDER BY CASE severity"
                " WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END,"
                " CASE status WHEN 'open' THEN 0 ELSE 1 END,"
                " created_at ASC, id ASC",
                (benchmark_id,),
            ).fetchall()
        items = [_benchmark_issue_row(row) for row in rows]
        counts = _empty_issue_counts()
        for item in items:
            counts[item["severity"]] += 1
            counts[item["status"]] += 1
        counts["total"] = len(items)
        return {"benchmark_id": benchmark_id, "counts": counts, "items": items}

    def update_benchmark_issue(
        self,
        benchmark_id: str,
        issue_id: str,
        *,
        severity: str | None = None,
        title: str | None = None,
        detail: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """局部更新问题（severity / title / detail / status 均可选）。"""
        self.get_benchmark_issue(benchmark_id, issue_id)  # 不存在 → 404
        assignments: list[str] = []
        params: list[Any] = []
        if severity is not None:
            if severity not in ISSUE_SEVERITIES:
                raise StudioError(
                    "invalid_issue_severity",
                    f"severity 必须是 {' / '.join(ISSUE_SEVERITIES)} 之一",
                    422,
                )
            assignments.append("severity = ?")
            params.append(severity)
        if status is not None:
            if status not in ISSUE_STATUSES:
                raise StudioError(
                    "invalid_issue_status",
                    f"status 必须是 {' / '.join(ISSUE_STATUSES)} 之一",
                    422,
                )
            assignments.append("status = ?")
            params.append(status)
        if title is not None:
            title_text = str(title).strip()
            if not title_text:
                raise StudioError("invalid_issue_title", "问题标题不能为空", 422)
            assignments.append("title = ?")
            params.append(title_text)
        if detail is not None:
            assignments.append("detail = ?")
            params.append(str(detail))
        if not assignments:
            return self.get_benchmark_issue(benchmark_id, issue_id)
        now = utc_now()
        assignments.append("updated_at = ?")
        params.extend([now, benchmark_id, issue_id])
        with self.connection() as conn, conn:
            conn.execute(
                f"UPDATE benchmark_issues SET {', '.join(assignments)}"
                " WHERE benchmark_id = ? AND id = ?",
                params,
            )
        return self.get_benchmark_issue(benchmark_id, issue_id)

    def delete_benchmark_issue(self, benchmark_id: str, issue_id: str) -> bool:
        with self.connection() as conn, conn:
            cursor = conn.execute(
                "DELETE FROM benchmark_issues WHERE benchmark_id = ? AND id = ?",
                (benchmark_id, issue_id),
            )
        return cursor.rowcount > 0

    def get_issue_counts_by_benchmarks(
        self, benchmark_ids: Sequence[str]
    ) -> dict[str, dict[str, int]]:
        """批量聚合每个 benchmark 的 P0/P1/P2 + open/resolved 计数。"""
        unique_ids = list(dict.fromkeys(str(item) for item in benchmark_ids if item))
        if not unique_ids:
            return {}
        counts_by_benchmark: dict[str, dict[str, int]] = {
            benchmark_id: _empty_issue_counts() for benchmark_id in unique_ids
        }
        placeholders = ",".join("?" for _ in unique_ids)
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT benchmark_id, severity, status, COUNT(*) AS n"
                " FROM benchmark_issues"
                f" WHERE benchmark_id IN ({placeholders})"
                " GROUP BY benchmark_id, severity, status",
                unique_ids,
            ).fetchall()
        for row in rows:
            bucket = counts_by_benchmark.get(str(row["benchmark_id"]))
            if bucket is None:
                continue
            count = int(row["n"])
            if row["severity"] in ISSUE_SEVERITIES:
                bucket[str(row["severity"])] += count
            if row["status"] in ISSUE_STATUSES:
                bucket[str(row["status"])] += count
            bucket["total"] += count
        return counts_by_benchmark

    # ---------- version summaries（版本演进概览） ----------

    def list_asset_version_summaries(self, asset_pk: str) -> list[dict[str, Any]]:
        """返回资产快照演进链，并为每个快照附带最新一次完成评测的稳定性摘要。"""
        snapshots = self.list_asset_snapshots(asset_pk)
        complete = self.list_benchmarks(
            asset_pk=asset_pk, status="completed", limit=500
        )
        latest_by_snapshot: dict[str, dict[str, Any]] = {}
        for record in complete:  # 已按 created_at DESC 排序
            latest_by_snapshot.setdefault(record["snapshot_hash"], record)
        issue_counts = self.get_issue_counts_by_benchmarks(
            [
                record["benchmark_id"]
                for record in latest_by_snapshot.values()
                if record is not None
            ]
        )
        for snapshot in snapshots:
            record = latest_by_snapshot.get(snapshot["snapshot_hash"])
            snapshot["latest_benchmark"] = (
                summarize_benchmark_result(record) if record is not None else None
            )
            if snapshot["latest_benchmark"] is not None:
                # 版本演进视图直接携带该版本的问题收敛统计（P0/P1/P2 + open/resolved）。
                snapshot["latest_benchmark"]["issue_counts"] = issue_counts.get(
                    record["benchmark_id"], _empty_issue_counts()
                )
            snapshot["latest_benchmark_id"] = (
                record["benchmark_id"] if record is not None else None
            )
        return snapshots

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
    "ATTEMPT_REVIEW_RATINGS",
    "DEFAULT_ATTEMPT_REVIEW_SCORES",
    "ISSUE_SEVERITIES",
    "ISSUE_STATUSES",
    "MIGRATION_COLUMNS",
    "SNAPSHOT_SCHEMA_VERSION",
    "StudioDB",
    "StudioError",
    "canonical_json",
    "migrate_schema",
    "normalize_hash",
    "observation_treatment_decision",
    "sha256_prefixed",
    "summarize_benchmark_result",
    "utc_now",
]
