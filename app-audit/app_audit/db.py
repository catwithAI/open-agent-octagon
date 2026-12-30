"""Isolated SQLite store for historical artifact audit reports and host credentials."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import AuditReport, conclusion_for_grade


def _mask_secret(value: str) -> str:
    """Return a non-reversible preview of a credential/token."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}...{raw[-4:]}"


def _normalize_host(host: str) -> str:
    raw = (host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        raw = urlparse(raw).netloc or urlparse(raw).path
    raw = raw.split("/", 1)[0].strip()
    return raw.lower()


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
                    grade_reason TEXT NOT NULL DEFAULT '',
                    total_score INTEGER NOT NULL,
                    p0_count INTEGER NOT NULL,
                    p1_count INTEGER NOT NULL,
                    p2_count INTEGER NOT NULL,
                    report_json TEXT NOT NULL
                )
                """
            )
            # Backward-compatible migration for databases created before grade_reason existed.
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(audits)").fetchall()
            }
            if "grade_reason" not in cols:
                conn.execute(
                    "ALTER TABLE audits ADD COLUMN grade_reason TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS host_credentials (
                    host TEXT PRIMARY KEY,
                    label TEXT NOT NULL DEFAULT '',
                    auth_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Audit reports
    # ------------------------------------------------------------------
    def save(self, report: AuditReport) -> None:
        conclusion = report.conclusion or conclusion_for_grade(report.grade)[0]
        conclusion_label = report.conclusion_label or conclusion_for_grade(report.grade)[1]
        if not report.conclusion or not report.conclusion_label:
            report = report.model_copy(
                update={
                    "conclusion": conclusion,
                    "conclusion_label": conclusion_label,
                }
            )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audits (
                    audit_id, created_at, target_name, base_url, agent, model, mode,
                    session_id, grade, grade_reason, total_score, p0_count, p1_count,
                    p2_count, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    report.grade_reason,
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
            report = AuditReport.model_validate_json(row["report_json"])
            # Fill backward-compatible defaults for old JSON snapshots.
            if not report.conclusion or not report.conclusion_label:
                key, label = conclusion_for_grade(report.grade)
                report = report.model_copy(
                    update={
                        "conclusion": report.conclusion or key,
                        "conclusion_label": report.conclusion_label or label,
                    }
                )
            return report

    def _filter_clause(
        self,
        *,
        scenario: str = "",
        model: str = "",
        grade: str = "",
        q: str = "",
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if scenario:
            clauses.append("target_name = ?")
            params.append(scenario)
        if model:
            clauses.append("model = ?")
            params.append(model)
        if grade:
            clauses.append("grade = ?")
            params.append(grade.upper())
        if q:
            like = f"%{q.strip()}%"
            clauses.append(
                "("
                "target_name LIKE ? OR model LIKE ? OR agent LIKE ? OR mode LIKE ? "
                "OR session_id LIKE ? OR grade_reason LIKE ? OR base_url LIKE ? "
                "OR report_json LIKE ?"
                ")"
            )
            params.extend([like] * 8)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def _row_to_item(self, row: sqlite3.Row, report_data: dict[str, Any] | None = None) -> dict[str, Any]:
        data = report_data
        if data is None:
            try:
                data = json.loads(row["report_json"]) if row["report_json"] else {}
            except (TypeError, ValueError, KeyError):
                data = {}
        grade = row["grade"]
        default_conclusion, default_label = conclusion_for_grade(grade)
        grade_reason = row["grade_reason"] if "grade_reason" in row.keys() else ""
        if not grade_reason:
            grade_reason = str(data.get("grade_reason") or "")
        conclusion = str(data.get("conclusion") or default_conclusion)
        conclusion_label = str(data.get("conclusion_label") or default_label)
        token_usage = data.get("token_usage")
        if not isinstance(token_usage, dict):
            token_usage = None
        total_tokens: int | None = None
        if token_usage is not None:
            raw_total = token_usage.get("total_tokens")
            if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
                total_tokens = int(round(raw_total))
        return {
            "audit_id": row["audit_id"],
            "created_at": row["created_at"],
            "target_name": row["target_name"],
            "base_url": row["base_url"],
            "agent": row["agent"],
            "model": row["model"],
            "mode": row["mode"],
            "session_id": row["session_id"],
            "grade": grade,
            "grade_reason": grade_reason,
            "conclusion": conclusion,
            "conclusion_label": conclusion_label,
            "total_score": row["total_score"],
            "p0_count": row["p0_count"],
            "p1_count": row["p1_count"],
            "p2_count": row["p2_count"],
            "token_usage": token_usage,
            "total_tokens": total_tokens,
        }

    def list_recent(
        self,
        limit: int = 200,
        scenario: str = "",
        model: str = "",
        grade: str = "",
        q: str = "",
    ) -> list[dict[str, Any]]:
        where, params = self._filter_clause(
            scenario=scenario, model=model, grade=grade, q=q
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT audit_id, created_at, target_name, base_url, agent, model, mode,
                       session_id, grade, grade_reason, total_score, p0_count, p1_count,
                       p2_count, report_json
                FROM audits
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
            return [self._row_to_item(r) for r in rows]

    def get_dashboard_summary(
        self,
        *,
        scenario: str = "",
        model: str = "",
        grade: str = "",
        q: str = "",
        limit: int = 200,
    ) -> dict[str, Any]:
        where, params = self._filter_clause(
            scenario=scenario, model=model, grade=grade, q=q
        )
        with self._connect() as conn:
            all_rows = conn.execute(
                """
                SELECT audit_id, created_at, target_name, base_url, agent, model, mode,
                       session_id, grade, grade_reason, total_score, p0_count, p1_count,
                       p2_count, report_json
                FROM audits
                ORDER BY created_at DESC
                """
            ).fetchall()
            filtered_rows = conn.execute(
                f"""
                SELECT audit_id, created_at, target_name, base_url, agent, model, mode,
                       session_id, grade, grade_reason, total_score, p0_count, p1_count,
                       p2_count, report_json
                FROM audits
                {where}
                ORDER BY created_at DESC
                """,
                params,
            ).fetchall()

        all_items = [self._row_to_item(r) for r in all_rows]
        filtered_items = [self._row_to_item(r) for r in filtered_rows]

        total = len(filtered_items)
        grade_a_count = sum(1 for i in filtered_items if i["grade"] == "A")
        grade_b_count = sum(1 for i in filtered_items if i["grade"] == "B")
        p0_block_count = sum(1 for i in filtered_items if i["p0_count"] > 0 or i["grade"] == "D")
        avg_score = (
            round(sum(i["total_score"] for i in filtered_items) / total, 1)
            if total
            else 0.0
        )
        grade_a_rate = round((grade_a_count / total) * 100, 1) if total else 0.0
        token_items = [i for i in filtered_items if i.get("token_usage")]
        token_audit_count = len(token_items)
        total_tokens_sum = sum(
            i["total_tokens"]
            for i in filtered_items
            if isinstance(i.get("total_tokens"), int)
        )
        avg_tokens = (
            int(
                round(
                    sum(
                        i["total_tokens"]
                        for i in token_items
                        if isinstance(i.get("total_tokens"), int)
                    )
                    / token_audit_count
                )
            )
            if token_audit_count
            else None
        )

        # Defect aggregation & root-cause distribution from the filtered reports.
        title_groups: dict[str, dict[str, Any]] = {}
        root_cause_counter: Counter[str] = Counter()
        severity_rank = {"P0": 0, "P1": 1, "P2": 2}
        for row in filtered_rows:
            try:
                data = json.loads(row["report_json"]) if row["report_json"] else {}
            except (TypeError, ValueError):
                data = {}
            for f in data.get("findings") or []:
                if not isinstance(f, dict):
                    continue
                title = str(f.get("title") or "").strip()
                if not title:
                    continue
                severity = str(f.get("severity") or "P2")
                root_cause = str(f.get("root_cause") or "unknown")
                root_cause_counter[root_cause] += 1
                grp = title_groups.setdefault(
                    title,
                    {
                        "title": title,
                        "hit_count": 0,
                        "audit_ids": set(),
                        "root_causes": Counter(),
                        "severity": severity,
                    },
                )
                grp["hit_count"] += 1
                grp["audit_ids"].add(row["audit_id"])
                grp["root_causes"][root_cause] += 1
                if severity_rank.get(severity, 9) < severity_rank.get(grp["severity"], 9):
                    grp["severity"] = severity

        top_defects: list[dict[str, Any]] = []
        for grp in title_groups.values():
            root_cause = (
                grp["root_causes"].most_common(1)[0][0]
                if grp["root_causes"]
                else "unknown"
            )
            top_defects.append(
                {
                    "title": grp["title"],
                    "hit_count": grp["hit_count"],
                    "audit_count": len(grp["audit_ids"]),
                    "root_cause": root_cause,
                    "severity": grp["severity"],
                }
            )
        top_defects.sort(
            key=lambda d: (
                -d["hit_count"],
                -d["audit_count"],
                severity_rank.get(d["severity"], 9),
                d["title"],
            )
        )
        top_defects = top_defects[:8]

        total_findings = sum(root_cause_counter.values())
        root_cause_distribution = [
            {
                "root_cause": rc,
                "count": count,
                "pct": round((count / total_findings) * 100, 1) if total_findings else 0.0,
            }
            for rc, count in root_cause_counter.most_common()
        ]

        scenarios = sorted(
            {i["target_name"] for i in all_items if i.get("target_name")}
        )
        models = sorted({i["model"] for i in all_items if i.get("model")})

        return {
            "kpis": {
                "total": total,
                "grade_a_count": grade_a_count,
                "grade_a_rate": grade_a_rate,
                "grade_b_count": grade_b_count,
                "p0_block_count": p0_block_count,
                "avg_score": avg_score,
                "total_tokens_sum": total_tokens_sum,
                "avg_tokens": avg_tokens,
                "token_audit_count": token_audit_count,
                "scenario_count": len(scenarios),
                "model_count": len(models),
            },
            "items": filtered_items[: max(0, limit)],
            "scenarios": scenarios,
            "models": models,
            "top_defects": top_defects,
            "root_cause_distribution": root_cause_distribution,
        }

    # ------------------------------------------------------------------
    # Host credentials
    # ------------------------------------------------------------------
    def save_credential(self, host: str, auth_value: str, label: str = "") -> dict[str, Any]:
        norm_host = _normalize_host(host)
        if not norm_host:
            raise ValueError("host is required")
        raw = (auth_value or "").strip()
        if not raw:
            raise ValueError("auth_value is required")
        updated_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO host_credentials (host, label, auth_value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(host) DO UPDATE SET
                    label = excluded.label,
                    auth_value = excluded.auth_value,
                    updated_at = excluded.updated_at
                """,
                (norm_host, (label or "").strip(), raw, updated_at),
            )
            conn.commit()
        return {
            "host": norm_host,
            "label": (label or "").strip(),
            "masked_preview": _mask_secret(raw),
            "updated_at": updated_at,
        }

    def get_credential(self, host: str) -> dict[str, Any] | None:
        norm_host = _normalize_host(host)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT host, label, auth_value, updated_at FROM host_credentials WHERE host = ?",
                (norm_host,),
            ).fetchone()
            if not row:
                return None
            return {
                "host": row["host"],
                "label": row["label"],
                "auth_value": row["auth_value"],
                "updated_at": row["updated_at"],
            }

    def list_credentials(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT host, label, auth_value, updated_at
                FROM host_credentials
                ORDER BY updated_at DESC, host ASC
                """
            ).fetchall()
            return [
                {
                    "host": row["host"],
                    "label": row["label"],
                    "masked_preview": _mask_secret(row["auth_value"]),
                    "updated_at": row["updated_at"],
                }
                for row in rows
            ]

    def delete_credential(self, host: str) -> bool:
        norm_host = _normalize_host(host)
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM host_credentials WHERE host = ?", (norm_host,)
            )
            conn.commit()
            return cur.rowcount > 0
