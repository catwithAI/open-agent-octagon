"""Isolated SQLite store for historical artifact audit reports."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .models import AuditReport


class AuditStore:
    def __init__(self, db_path: str | Path = "data/app-audit.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audits (
                    audit_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    target_name TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    model TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    grade TEXT NOT NULL,
                    total_score INTEGER NOT NULL,
                    p0_count INTEGER NOT NULL,
                    p1_count INTEGER NOT NULL,
                    p2_count INTEGER NOT NULL,
                    report_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save(self, report: AuditReport) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audits (
                    audit_id, created_at, target_name, base_url, agent, model, mode,
                    session_id, grade, total_score, p0_count, p1_count, p2_count, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.audit_id,
                    report.created_at,
                    report.target_name,
                    report.base_url,
                    report.agent,
                    report.model,
                    report.mode,
                    report.session_id,
                    report.grade,
                    report.total_score,
                    report.counts.get("P0", 0),
                    report.counts.get("P1", 0),
                    report.counts.get("P2", 0),
                    json.dumps(report.model_dump(mode="json"), ensure_ascii=False),
                ),
            )
            conn.commit()

    def get(self, audit_id: str) -> AuditReport | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT report_json FROM audits WHERE audit_id = ?", (audit_id,)
            ).fetchone()
            if not row:
                return None
            return AuditReport.model_validate_json(row["report_json"])

    def list_recent(self, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT audit_id, created_at, target_name, base_url, agent, model, mode,
                       session_id, grade, total_score, p0_count, p1_count, p2_count
                FROM audits
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
