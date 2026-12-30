"""Isolated SQLite store for historical artifact audit reports and host credentials."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import (
    AgentCapability,
    AuditReport,
    Layer2Config,
    Layer2Job,
    RunnerNode,
    TestMission,
    conclusion_for_grade,
)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_targets (
                    audit_id TEXT PRIMARY KEY,
                    target_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS enroll_codes (
                    code_hash TEXT PRIMARY KEY,
                    note TEXT,
                    expires_at TEXT,
                    used_at TEXT,
                    runner_id TEXT,
                    created_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runners (
                    runner_id TEXT PRIMARY KEY,
                    token_hash TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    hostname TEXT,
                    os TEXT,
                    arch TEXT,
                    agents_json TEXT,
                    has_playwright INTEGER,
                    max_concurrency INTEGER,
                    paused INTEGER,
                    active_jobs INTEGER,
                    last_seen_at TEXT,
                    created_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS layer2_jobs (
                    job_id TEXT PRIMARY KEY,
                    audit_id TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    assigned_runner_id TEXT,
                    target_json TEXT,
                    layer1_summary_json TEXT,
                    config_json TEXT,
                    missions_json TEXT,
                    findings_json TEXT,
                    logs_json TEXT,
                    error TEXT,
                    findings_added INTEGER,
                    created_at TEXT,
                    updated_at TEXT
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
    # Layer 2 runners / enrollment / jobs
    # ------------------------------------------------------------------
    def create_enroll_code(
        self, note: str = "", ttl_minutes: int = 15
    ) -> tuple[str, str]:
        raw_code = secrets.token_urlsafe(24)
        code_hash = _sha256(raw_code)
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(minutes=max(1, int(ttl_minutes)))).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO enroll_codes (
                    code_hash, note, expires_at, used_at, runner_id, created_at
                ) VALUES (?, ?, ?, '', '', ?)
                """,
                (code_hash, (note or "").strip(), expires_at, now.isoformat()),
            )
            conn.commit()
        return raw_code, expires_at

    def enroll_runner(
        self,
        raw_code: str,
        *,
        name: str,
        hostname: str,
        os_name: str,
        arch: str,
        agents: list[Any],
        has_playwright: bool,
        max_concurrency: int = 3,
    ) -> tuple[RunnerNode, str]:
        raw = (raw_code or "").strip()
        if not raw:
            raise ValueError("缺少配对码")
        code_hash = _sha256(raw)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT code_hash, expires_at, used_at FROM enroll_codes WHERE code_hash = ?",
                (code_hash,),
            ).fetchone()
            if not row:
                raise ValueError("配对码无效")
            if row["used_at"]:
                raise ValueError("配对码已被使用")
            expires = _parse_iso(row["expires_at"] or "")
            if expires is None or expires < now_dt:
                raise ValueError("配对码已过期")

            runner_id = f"runner-{secrets.token_hex(6)}"
            raw_machine_token = secrets.token_urlsafe(32)
            token_hash = _sha256(raw_machine_token)
            agent_models: list[AgentCapability] = []
            for a in agents or []:
                if isinstance(a, AgentCapability):
                    agent_models.append(a)
                elif isinstance(a, dict):
                    try:
                        agent_models.append(AgentCapability.model_validate(a))
                    except Exception:
                        continue
            display_name = (name or "").strip() or hostname or runner_id
            concurrency = max(1, int(max_concurrency or 3))
            conn.execute(
                """
                INSERT INTO runners (
                    runner_id, token_hash, name, hostname, os, arch, agents_json,
                    has_playwright, max_concurrency, paused, active_jobs,
                    last_seen_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (
                    runner_id,
                    token_hash,
                    display_name,
                    hostname or "",
                    os_name or "",
                    arch or "",
                    json.dumps(
                        [a.model_dump(mode="json") for a in agent_models],
                        ensure_ascii=False,
                    ),
                    1 if has_playwright else 0,
                    concurrency,
                    now,
                    now,
                ),
            )
            cur = conn.execute(
                "UPDATE enroll_codes SET used_at = ?, runner_id = ? WHERE code_hash = ? AND used_at = ''",
                (now, runner_id, code_hash),
            )
            if cur.rowcount == 0:
                raise ValueError("配对码已被使用")
            conn.commit()
            node = RunnerNode(
                runner_id=runner_id,
                name=display_name,
                hostname=hostname or "",
                os=os_name or "",
                arch=arch or "",
                status="online",
                paused=False,
                agents=agent_models,
                has_playwright=bool(has_playwright),
                max_concurrency=concurrency,
                active_jobs=0,
                last_seen_at=now,
                created_at=now,
            )
            return node, raw_machine_token

    def _row_to_runner(
        self, row: sqlite3.Row, *, online_ttl_seconds: int | None = None
    ) -> RunnerNode:
        try:
            agents_raw = json.loads(row["agents_json"] or "[]")
        except (TypeError, ValueError):
            agents_raw = []
        agents: list[AgentCapability] = []
        for a in agents_raw if isinstance(agents_raw, list) else []:
            if isinstance(a, dict):
                try:
                    agents.append(AgentCapability.model_validate(a))
                except Exception:
                    continue
        paused = bool(row["paused"])
        last_seen = row["last_seen_at"] or ""
        if paused:
            status = "paused"
        elif online_ttl_seconds is None:
            status = "online"
        else:
            seen = _parse_iso(last_seen)
            fresh = (
                seen is not None
                and (datetime.now(timezone.utc) - seen).total_seconds()
                <= online_ttl_seconds
            )
            status = "online" if fresh else "offline"
        return RunnerNode(
            runner_id=row["runner_id"],
            name=row["name"],
            hostname=row["hostname"] or "",
            os=row["os"] or "",
            arch=row["arch"] or "",
            status=status,  # type: ignore[arg-type]
            paused=paused,
            agents=agents,
            has_playwright=bool(row["has_playwright"]),
            max_concurrency=max(1, int(row["max_concurrency"] or 1)),
            active_jobs=max(0, int(row["active_jobs"] or 0)),
            last_seen_at=last_seen,
            created_at=row["created_at"] or "",
        )

    def authenticate_runner(self, raw_token: str) -> RunnerNode | None:
        token = (raw_token or "").strip()
        if not token:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runners WHERE token_hash = ?",
                (_sha256(token),),
            ).fetchone()
            if not row:
                return None
            return self._row_to_runner(row)

    def heartbeat_runner(
        self,
        runner_id: str,
        *,
        agents: list[Any] | None = None,
        has_playwright: bool | None = None,
        active_jobs: int | None = None,
    ) -> RunnerNode | None:
        now = _now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
            ).fetchone()
            if not row:
                return None
            sets = ["last_seen_at = ?"]
            params: list[Any] = [now]
            if agents is not None:
                agent_dicts: list[dict[str, Any]] = []
                for a in agents:
                    if isinstance(a, AgentCapability):
                        agent_dicts.append(a.model_dump(mode="json"))
                    elif isinstance(a, dict):
                        agent_dicts.append(a)
                sets.append("agents_json = ?")
                params.append(json.dumps(agent_dicts, ensure_ascii=False))
            if has_playwright is not None:
                sets.append("has_playwright = ?")
                params.append(1 if has_playwright else 0)
            if active_jobs is not None:
                sets.append("active_jobs = ?")
                params.append(max(0, int(active_jobs)))
            params.append(runner_id)
            conn.execute(
                f"UPDATE runners SET {', '.join(sets)} WHERE runner_id = ?",
                params,
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
            ).fetchone()
            return self._row_to_runner(updated) if updated else None

    def list_runners(self, online_ttl_seconds: int = 60) -> list[RunnerNode]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runners ORDER BY created_at DESC, runner_id ASC"
            ).fetchall()
        return [
            self._row_to_runner(r, online_ttl_seconds=online_ttl_seconds)
            for r in rows
        ]

    def get_runner(self, runner_id: str) -> RunnerNode | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
            ).fetchone()
            return self._row_to_runner(row) if row else None

    def update_runner(
        self,
        runner_id: str,
        *,
        paused: bool | None = None,
        max_concurrency: int | None = None,
        name: str | None = None,
    ) -> RunnerNode | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
            ).fetchone()
            if not row:
                return None
            sets: list[str] = []
            params: list[Any] = []
            if paused is not None:
                sets.append("paused = ?")
                params.append(1 if paused else 0)
            if max_concurrency is not None:
                sets.append("max_concurrency = ?")
                params.append(max(1, int(max_concurrency)))
            if name is not None and name.strip():
                sets.append("name = ?")
                params.append(name.strip())
            if sets:
                params.append(runner_id)
                conn.execute(
                    f"UPDATE runners SET {', '.join(sets)} WHERE runner_id = ?",
                    params,
                )
                conn.commit()
            updated = conn.execute(
                "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
            ).fetchone()
            return self._row_to_runner(updated) if updated else None

    def delete_runner(self, runner_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM runners WHERE runner_id = ?", (runner_id,)
            )
            conn.commit()
            return cur.rowcount > 0

    def _row_to_layer2_job(self, row: sqlite3.Row) -> Layer2Job:
        try:
            config_raw = json.loads(row["config_json"] or "{}")
        except (TypeError, ValueError):
            config_raw = {}
        try:
            missions_raw = json.loads(row["missions_json"] or "[]")
        except (TypeError, ValueError):
            missions_raw = []
        try:
            logs_raw = json.loads(row["logs_json"] or "[]")
        except (TypeError, ValueError):
            logs_raw = []
        try:
            config = Layer2Config.model_validate(config_raw)
        except Exception:
            config = Layer2Config()
        missions: list[TestMission] = []
        for m in missions_raw if isinstance(missions_raw, list) else []:
            if isinstance(m, dict):
                try:
                    missions.append(TestMission.model_validate(m))
                except Exception:
                    continue
        return Layer2Job(
            job_id=row["job_id"],
            audit_id=row["audit_id"],
            phase=row["phase"] or "queued",  # type: ignore[arg-type]
            config=config,
            assigned_runner_id=row["assigned_runner_id"] or "",
            missions=missions,
            logs=logs_raw if isinstance(logs_raw, list) else [],
            error=row["error"] or "",
            findings_added=max(0, int(row["findings_added"] or 0)),
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
        )

    def create_layer2_job(
        self,
        audit_id: str,
        target_dict: dict[str, Any],
        layer1_summary_dict: dict[str, Any],
        config: Layer2Config,
    ) -> Layer2Job:
        if not isinstance(config, Layer2Config):
            config = Layer2Config.model_validate(config)
        job_id = f"l2-{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO layer2_jobs (
                    job_id, audit_id, phase, assigned_runner_id, target_json,
                    layer1_summary_json, config_json, missions_json, findings_json,
                    logs_json, error, findings_added, created_at, updated_at
                ) VALUES (?, ?, 'queued', '', ?, ?, ?, '[]', '[]', '[]', '', 0, ?, ?)
                """,
                (
                    job_id,
                    audit_id,
                    json.dumps(target_dict or {}, ensure_ascii=False),
                    json.dumps(layer1_summary_dict or {}, ensure_ascii=False),
                    json.dumps(config.model_dump(mode="json"), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            conn.commit()
        return Layer2Job(
            job_id=job_id,
            audit_id=audit_id,
            phase="queued",
            config=config,
            created_at=now,
            updated_at=now,
        )

    def get_layer2_job(self, job_id: str) -> Layer2Job | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return self._row_to_layer2_job(row) if row else None

    def save_audit_target(self, audit_id: str, target_dict: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audit_targets (audit_id, target_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (audit_id, json.dumps(target_dict, ensure_ascii=False), now),
            )
            conn.commit()

    def get_audit_target(self, audit_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT target_json FROM audit_targets WHERE audit_id = ?",
                (audit_id,),
            ).fetchone()
            if row and row["target_json"]:
                try:
                    data = json.loads(row["target_json"])
                    if isinstance(data, dict):
                        return data
                except ValueError:
                    pass
            # Fallback to any prior Layer 2 job saved for this audit.
            jrow = conn.execute(
                "SELECT target_json FROM layer2_jobs WHERE audit_id = ? ORDER BY created_at DESC LIMIT 1",
                (audit_id,),
            ).fetchone()
            if jrow and jrow["target_json"]:
                try:
                    data = json.loads(jrow["target_json"])
                    if isinstance(data, dict):
                        return data
                except ValueError:
                    pass
        return None

    def get_latest_layer2_job_for_audit(self, audit_id: str) -> Layer2Job | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM layer2_jobs WHERE audit_id = ? ORDER BY created_at DESC, job_id DESC LIMIT 1",
                (audit_id,),
            ).fetchone()
            return self._row_to_layer2_job(row) if row else None

    def get_layer2_job_payload(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if not row:
                return None
            try:
                target = json.loads(row["target_json"] or "{}")
            except (TypeError, ValueError):
                target = {}
            try:
                summary = json.loads(row["layer1_summary_json"] or "{}")
            except (TypeError, ValueError):
                summary = {}
            return {
                "job": self._row_to_layer2_job(row).model_dump(mode="json"),
                "target": target,
                "layer1_summary": summary,
            }

    def claim_next_layer2_job(self, runner_id: str) -> dict[str, Any] | None:
        now = _now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                runner = conn.execute(
                    "SELECT * FROM runners WHERE runner_id = ?", (runner_id,)
                ).fetchone()
                if not runner:
                    conn.rollback()
                    return None
                if bool(runner["paused"]):
                    conn.rollback()
                    return None
                active = max(0, int(runner["active_jobs"] or 0))
                max_conc = max(1, int(runner["max_concurrency"] or 1))
                if active >= max_conc:
                    conn.rollback()
                    return None
                row = conn.execute(
                    """
                    SELECT * FROM layer2_jobs
                    WHERE phase = 'queued'
                      AND (assigned_runner_id = '' OR assigned_runner_id = ?)
                    ORDER BY created_at ASC, job_id ASC
                    LIMIT 1
                    """,
                    (runner_id,),
                ).fetchone()
                if not row:
                    conn.rollback()
                    return None
                conn.execute(
                    """
                    UPDATE layer2_jobs
                    SET phase = 'preflight', assigned_runner_id = ?, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (runner_id, now, row["job_id"]),
                )
                conn.execute(
                    "UPDATE runners SET active_jobs = active_jobs + 1 WHERE runner_id = ?",
                    (runner_id,),
                )
                updated = conn.execute(
                    "SELECT * FROM layer2_jobs WHERE job_id = ?", (row["job_id"],)
                ).fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            try:
                target = json.loads(updated["target_json"] or "{}")
            except (TypeError, ValueError):
                target = {}
            try:
                summary = json.loads(updated["layer1_summary_json"] or "{}")
            except (TypeError, ValueError):
                summary = {}
            return {
                "job": self._row_to_layer2_job(updated).model_dump(mode="json"),
                "target": target,
                "layer1_summary": summary,
            }

    def _decrement_runner_active_jobs(
        self, conn: sqlite3.Connection, runner_id: str
    ) -> None:
        if not runner_id:
            return
        conn.execute(
            "UPDATE runners SET active_jobs = CASE WHEN active_jobs > 0 THEN active_jobs - 1 ELSE 0 END WHERE runner_id = ?",
            (runner_id,),
        )

    def update_layer2_job_progress(
        self,
        job_id: str,
        runner_id: str,
        *,
        phase: str | None = None,
        missions: list[Any] | None = None,
        log_entry: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> Layer2Job | None:
        now = _now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if not row:
                return None
            if row["assigned_runner_id"] and row["assigned_runner_id"] != runner_id:
                return None
            sets = ["updated_at = ?"]
            params: list[Any] = [now]
            if phase is not None:
                sets.append("phase = ?")
                params.append(phase)
            if missions is not None:
                normalized: list[dict[str, Any]] = []
                for m in missions:
                    if isinstance(m, TestMission):
                        normalized.append(m.model_dump(mode="json"))
                    elif isinstance(m, dict):
                        try:
                            normalized.append(TestMission.model_validate(m).model_dump(mode="json"))
                        except Exception:
                            normalized.append(m)
                sets.append("missions_json = ?")
                params.append(json.dumps(normalized, ensure_ascii=False))
            if log_entry is not None:
                try:
                    logs = json.loads(row["logs_json"] or "[]")
                except (TypeError, ValueError):
                    logs = []
                if not isinstance(logs, list):
                    logs = []
                logs.append(log_entry)
                logs = logs[-500:]
                sets.append("logs_json = ?")
                params.append(json.dumps(logs, ensure_ascii=False))
            if error is not None:
                sets.append("error = ?")
                params.append(error)
            already_terminal = row["phase"] in ("completed", "failed")
            params.append(job_id)
            conn.execute(
                f"UPDATE layer2_jobs SET {', '.join(sets)} WHERE job_id = ?",
                params,
            )
            if phase == "failed" and not already_terminal:
                self._decrement_runner_active_jobs(conn, runner_id)
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return self._row_to_layer2_job(updated) if updated else None

    def complete_layer2_job(
        self,
        job_id: str,
        runner_id: str,
        *,
        findings_added: int,
        missions: list[Any] | None = None,
        log_entry: dict[str, Any] | None = None,
        findings: list[Any] | None = None,
    ) -> Layer2Job | None:
        now = _now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if not row:
                return None
            if row["assigned_runner_id"] and row["assigned_runner_id"] != runner_id:
                return None
            sets = ["phase = 'completed'", "updated_at = ?", "findings_added = ?"]
            params: list[Any] = [now, max(0, int(findings_added))]
            if missions is not None:
                normalized: list[dict[str, Any]] = []
                for m in missions:
                    if isinstance(m, TestMission):
                        normalized.append(m.model_dump(mode="json"))
                    elif isinstance(m, dict):
                        try:
                            normalized.append(TestMission.model_validate(m).model_dump(mode="json"))
                        except Exception:
                            normalized.append(m)
                sets.append("missions_json = ?")
                params.append(json.dumps(normalized, ensure_ascii=False))
            if findings is not None:
                sets.append("findings_json = ?")
                params.append(json.dumps(findings, ensure_ascii=False))
            if log_entry is not None:
                try:
                    logs = json.loads(row["logs_json"] or "[]")
                except (TypeError, ValueError):
                    logs = []
                if not isinstance(logs, list):
                    logs = []
                logs.append(log_entry)
                logs = logs[-500:]
                sets.append("logs_json = ?")
                params.append(json.dumps(logs, ensure_ascii=False))
            params.append(job_id)
            conn.execute(
                f"UPDATE layer2_jobs SET {', '.join(sets)} WHERE job_id = ?",
                params,
            )
            if row["phase"] != "completed":
                self._decrement_runner_active_jobs(conn, runner_id)
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM layer2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return self._row_to_layer2_job(updated) if updated else None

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
