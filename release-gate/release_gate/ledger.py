"""SQLite + JSONL audit ledger for release gate decisions."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DECISIONS: tuple[str, ...] = ("pass", "warn", "block", "infra_error")


def utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


@dataclass
class GateRecord:
    """One gate evaluation recorded in both SQLite and JSONL ledgers."""

    verdict_id: str | None
    attempt_id: str | None
    decision: str
    decision_reason: str
    mode: str
    verdict_exit_code: int
    effective_exit_code: int
    overridden: bool = False
    override_by: str | None = None
    override_reason: str | None = None
    override_expires: str | None = None
    verdict: dict[str, Any] | None = None
    error: str | None = None
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Ledger:
    """Append-only ledger storing records in SQLite and mirrored to JSONL."""

    def __init__(self, db_path: str | Path, jsonl_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path)
        if jsonl_path is None:
            self.jsonl_path = self.db_path.with_suffix(".jsonl")
        else:
            self.jsonl_path = Path(jsonl_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gate_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    verdict_id TEXT,
                    attempt_id TEXT,
                    decision TEXT NOT NULL,
                    decision_reason TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    verdict_exit_code INTEGER NOT NULL,
                    effective_exit_code INTEGER NOT NULL,
                    overridden INTEGER NOT NULL DEFAULT 0,
                    override_by TEXT,
                    override_reason TEXT,
                    override_expires TEXT,
                    error TEXT,
                    verdict_json TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_gate_checks_decision "
                "ON gate_checks (decision)"
            )

    def record(self, record: GateRecord) -> dict[str, Any]:
        if not record.recorded_at:
            record.recorded_at = utc_now_iso()
        verdict_json = (
            json.dumps(record.verdict, ensure_ascii=False, sort_keys=True)
            if record.verdict is not None
            else None
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO gate_checks (
                    recorded_at, verdict_id, attempt_id, decision,
                    decision_reason, mode, verdict_exit_code,
                    effective_exit_code, overridden, override_by,
                    override_reason, override_expires, error, verdict_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.recorded_at,
                    record.verdict_id,
                    record.attempt_id,
                    record.decision,
                    record.decision_reason,
                    record.mode,
                    record.verdict_exit_code,
                    record.effective_exit_code,
                    1 if record.overridden else 0,
                    record.override_by,
                    record.override_reason,
                    record.override_expires,
                    record.error,
                    verdict_json,
                ),
            )
        payload = record.to_dict()
        with self.jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        return payload

    def stats(self) -> dict[str, Any]:
        return _stats_from_sqlite(self.db_path)


def _empty_stats() -> dict[str, Any]:
    return {
        "total": 0,
        "decisions": {decision: 0 for decision in DECISIONS},
        "overrides": {
            "applied": 0,
            "provided": 0,
            "rate": 0.0,
            "by_actor": {},
            "by_decision": {},
        },
        "modes": {"enforce": 0, "shadow": 0},
    }


def _finalize_stats(
    *,
    total: int,
    decisions: dict[str, int],
    applied: int,
    provided: int,
    by_actor: dict[str, int],
    overridden_by_decision: dict[str, int],
    modes: dict[str, int],
) -> dict[str, Any]:
    stats = _empty_stats()
    stats["total"] = total
    for decision in DECISIONS:
        stats["decisions"][decision] = int(decisions.get(decision, 0))
    # Preserve any unexpected decision values encountered in old ledgers.
    for decision, count in decisions.items():
        if decision not in stats["decisions"]:
            stats["decisions"][decision] = int(count)
    for mode, count in modes.items():
        stats["modes"][mode] = stats["modes"].get(mode, 0) + int(count)
    stats["overrides"]["applied"] = int(applied)
    stats["overrides"]["provided"] = int(provided)
    stats["overrides"]["rate"] = round(applied / total, 4) if total else 0.0
    stats["overrides"]["by_actor"] = {
        actor: int(count) for actor, count in sorted(by_actor.items())
    }
    stats["overrides"]["by_decision"] = {
        decision: int(count)
        for decision, count in sorted(overridden_by_decision.items())
    }
    return stats


def _stats_from_sqlite(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return _empty_stats()
    try:
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return _empty_stats()
    try:
        try:
            total = conn.execute("SELECT COUNT(*) AS c FROM gate_checks").fetchone()["c"]
        except sqlite3.OperationalError:
            return _empty_stats()
        decisions: dict[str, int] = {}
        for row in conn.execute(
            "SELECT decision, COUNT(*) AS c FROM gate_checks GROUP BY decision"
        ):
            decisions[row["decision"]] = row["c"]
        applied = conn.execute(
            "SELECT COUNT(*) AS c FROM gate_checks WHERE overridden = 1"
        ).fetchone()["c"]
        provided = conn.execute(
            "SELECT COUNT(*) AS c FROM gate_checks WHERE override_by IS NOT NULL"
        ).fetchone()["c"]
        by_actor: dict[str, int] = {}
        for row in conn.execute(
            "SELECT override_by AS actor, COUNT(*) AS c FROM gate_checks "
            "WHERE overridden = 1 AND override_by IS NOT NULL GROUP BY override_by"
        ):
            by_actor[row["actor"]] = row["c"]
        overridden_by_decision: dict[str, int] = {}
        for row in conn.execute(
            "SELECT decision, COUNT(*) AS c FROM gate_checks "
            "WHERE overridden = 1 GROUP BY decision"
        ):
            overridden_by_decision[row["decision"]] = row["c"]
        modes: dict[str, int] = {}
        for row in conn.execute(
            "SELECT mode, COUNT(*) AS c FROM gate_checks GROUP BY mode"
        ):
            modes[row["mode"]] = row["c"]
        return _finalize_stats(
            total=total,
            decisions=decisions,
            applied=applied,
            provided=provided,
            by_actor=by_actor,
            overridden_by_decision=overridden_by_decision,
            modes=modes,
        )
    finally:
        conn.close()


def stats_from_jsonl(jsonl_path: str | Path) -> dict[str, Any]:
    path = Path(jsonl_path)
    if not path.exists():
        return _empty_stats()
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                records.append(item)
    total = len(records)
    decisions: dict[str, int] = {}
    applied = 0
    provided = 0
    by_actor: dict[str, int] = {}
    overridden_by_decision: dict[str, int] = {}
    modes: dict[str, int] = {}
    for item in records:
        decision = str(item.get("decision", "unknown"))
        decisions[decision] = decisions.get(decision, 0) + 1
        mode = str(item.get("mode", "enforce"))
        modes[mode] = modes.get(mode, 0) + 1
        actor = item.get("override_by")
        if actor is not None:
            provided += 1
        if item.get("overridden"):
            applied += 1
            overridden_by_decision[decision] = (
                overridden_by_decision.get(decision, 0) + 1
            )
            if actor is not None:
                by_actor[str(actor)] = by_actor.get(str(actor), 0) + 1
    return _finalize_stats(
        total=total,
        decisions=decisions,
        applied=applied,
        provided=provided,
        by_actor=by_actor,
        overridden_by_decision=overridden_by_decision,
        modes=modes,
    )


def compute_stats(
    db_path: str | Path,
    jsonl_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read ledger stats from SQLite, falling back to JSONL when needed."""

    db = Path(db_path)
    if db.exists():
        stats = _stats_from_sqlite(db)
        if stats["total"] > 0:
            return stats
    if jsonl_path is None:
        jsonl_path = db.with_suffix(".jsonl")
    jsonl = Path(jsonl_path)
    if jsonl.exists():
        return stats_from_jsonl(jsonl)
    return _empty_stats()


def format_stats(stats: dict[str, Any]) -> str:
    decisions = stats.get("decisions", {})
    overrides = stats.get("overrides", {})
    modes = stats.get("modes", {})
    lines = [
        "Release Gate Ledger Stats",
        f"Total checks: {stats.get('total', 0)}",
        "Decisions:",
        f"  pass:        {decisions.get('pass', 0)}",
        f"  warn:        {decisions.get('warn', 0)}",
        f"  block:       {decisions.get('block', 0)}",
        f"  infra_error: {decisions.get('infra_error', 0)}",
    ]
    for decision, count in decisions.items():
        if decision not in DECISIONS:
            lines.append(f"  {decision}: {count}")
    lines.extend(
        [
            "Overrides:",
            f"  applied:  {overrides.get('applied', 0)}",
            f"  provided: {overrides.get('provided', 0)}",
            f"  rate:     {overrides.get('rate', 0.0):.2%}",
        ]
    )
    by_actor = overrides.get("by_actor", {})
    if by_actor:
        lines.append("  by_actor:")
        for actor, count in by_actor.items():
            lines.append(f"    {actor}: {count}")
    by_decision = overrides.get("by_decision", {})
    if by_decision:
        lines.append("  by_decision:")
        for decision, count in by_decision.items():
            lines.append(f"    {decision}: {count}")
    lines.append("Modes:")
    for mode, count in modes.items():
        lines.append(f"  {mode}: {count}")
    return "\n".join(lines)


__all__ = [
    "DECISIONS",
    "GateRecord",
    "Ledger",
    "compute_stats",
    "format_stats",
    "stats_from_jsonl",
    "utc_now_iso",
]
