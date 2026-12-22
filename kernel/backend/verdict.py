"""Read-only EvidenceBundle / Verdict projection engine and ``/api/v1`` routes.

This module is deliberately a *projection* layer: it reads the authoritative
SQLite database (``attempts`` / ``attempt_provenance`` / ``scores`` /
``cost_key_ledgers``) and attempt disk artifacts, and derives the frozen
``octagon-evidence-bundle-v1`` and ``octagon-verdict-v1`` contracts.

Hard rules enforced here:

* **Zero writes**: SQLite is opened with ``mode=ro`` + ``PRAGMA query_only=ON``
  and only pure read helpers from :mod:`backend.decision_fork` are reused.
* **No score mutation**: authoritative scores in the DB are never modified; the
  verdict is a deterministic, idempotent projection.
* **Legacy compatibility**: old attempts without ``attempt_provenance`` rows,
  missing wire summaries, missing cost ledgers or missing disk artifacts never
  crash and degrade safely (``coverage="none"`` / ``status="settling"``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, FastAPI, HTTPException, Request

from . import runtime_state
from .contracts import (
    PROVENANCE_SCHEMA_VERSION,
    BaselineDiff,
    CostSummary,
    EvidenceBundle,
    EvidencePayload,
    HardGateResult,
    ProvenanceSnapshot,
    RequestedChangeItem,
    SoftFinding,
    Verdict,
    WireSummary,
)
from .db import resolve_db_path


DEFAULT_PASS_THRESHOLD = 60

_FAILURE_KIND_VALUES = {
    "infra": "infra",
    "infrastructure": "infra",
    "infra_error": "infra",
    "infrastructure_error": "infra",
    "agent": "agent",
    "timeout": "timeout",
    "model_integrity": "model_integrity",
}
_SCORING_INFRA_STATUSES = {
    "failed",
    "timed_out",
    "scoring_failed",
}
_IN_PROGRESS_STATUSES = {
    "pending",
    "queued",
    "running",
    "scoring",
}
_SCORING_IN_PROGRESS_STATUSES = {
    "queued",
    "running",
}
_INFRA_STATUSES = {
    "blade_service_unavailable",
    "server_unreachable",
    "provider_quota_exhausted",
    "capture_infrastructure_failed",
    "sandbox_unavailable",
    "disk_exhausted",
    "auth_failed",
    "cli_not_found",
    "session_create_failed",
    "session_socket_overflow",
    "input_snapshot_missing",
    "scoring_failed",
}
_AGENT_FAILURE_STATUSES = {
    "failed",
    "cli_error",
    "chat_failed",
    "interrupted",
}
_MODEL_INTEGRITY_STATUSES = {"not_observed", "verified", "violated"}
_PRIORITY_ALIASES = {
    "high": "high",
    "p0": "high",
    "p1": "high",
    "critical": "high",
    "urgent": "high",
    "blocker": "high",
    "medium": "medium",
    "p2": "medium",
    "normal": "medium",
    "moderate": "medium",
    "low": "low",
    "p3": "low",
    "minor": "low",
}
_WARN_MARKERS = ("[warn]", "warn:", "warning:", "⚠", "黄灯")


class AttemptNotFoundError(LookupError):
    """Raised when an attempt (or its database) does not exist."""


# ---------- read-only helpers -----------------------------------------------


@contextlib.contextmanager
def _open_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open SQLite strictly read-only (never creates/migrates/writes files)."""
    from .db import open_readonly_sync

    db_path = Path(db_path)
    if not db_path.is_file():
        raise AttemptNotFoundError(f"attempt database not found: {db_path}")
    try:
        with open_readonly_sync(db_path, timeout=5.0) as conn:
            yield conn
    except FileNotFoundError as exc:
        raise AttemptNotFoundError(f"attempt database not found: {db_path}") from exc


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, name: str) -> set[str]:
    if not _table_exists(conn, name):
        return set()
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _load_json_object(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _load_json_list(path: Path) -> list[Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _load_attempt_row(conn: sqlite3.Connection, attempt_id: str) -> dict[str, Any] | None:
    if not _table_exists(conn, "attempts"):
        return None
    row = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    return _row_dict(row)


def _load_provenance_row(
    conn: sqlite3.Connection, attempt_id: str
) -> dict[str, Any] | None:
    if not _table_exists(conn, "attempt_provenance"):
        return None
    row = conn.execute(
        "SELECT * FROM attempt_provenance WHERE attempt_id=?", (attempt_id,)
    ).fetchone()
    return _row_dict(row)


def _load_scores(conn: sqlite3.Connection, attempt_id: str) -> list[dict[str, Any]]:
    if not _table_exists(conn, "scores"):
        return []
    try:
        rows = conn.execute(
            "SELECT * FROM scores WHERE attempt_id=? ORDER BY rowid", (attempt_id,)
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def _load_attempt_ledger(
    conn: sqlite3.Connection, attempt_id: str
) -> dict[str, Any] | None:
    if _table_exists(conn, "cost_key_ledgers"):
        row = conn.execute(
            "SELECT * FROM cost_key_ledgers WHERE scope='attempt' AND scope_id=? LIMIT 1",
            (attempt_id,),
        ).fetchone()
        if row is not None:
            return dict(row)
    # Tolerate a minimal legacy/custom ``cost`` table if one exists.
    if _table_exists(conn, "cost"):
        cols = _table_columns(conn, "cost")
        if "attempt_id" in cols:
            row = conn.execute(
                "SELECT * FROM cost WHERE attempt_id=? LIMIT 1", (attempt_id,)
            ).fetchone()
            if row is not None:
                data = dict(row)
                if not data.get("scope_id"):
                    data["scope_id"] = attempt_id
                return data
    return None


def _load_attempt_context(
    db_path: Path, attempt_id: str
) -> tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
    with _open_readonly(db_path) as conn:
        attempt = _load_attempt_row(conn, attempt_id)
        if attempt is None:
            raise AttemptNotFoundError(f"attempt not found: {attempt_id}")
        provenance = _load_provenance_row(conn, attempt_id)
        scores = _load_scores(conn, attempt_id)
        ledger = _load_attempt_ledger(conn, attempt_id)
    return attempt, provenance, scores, ledger


# ---------- projection helpers ----------------------------------------------


def _external_refs(attempt: dict[str, Any]) -> dict[str, Any]:
    return _parse_json_dict(attempt.get("external_refs_json"))


def _model_integrity_status(attempt: dict[str, Any]) -> str | None:
    raw = attempt.get("model_integrity_status")
    if isinstance(raw, str) and raw in _MODEL_INTEGRITY_STATUSES:
        return raw
    return None


def _has_any_score(
    attempt: dict[str, Any], scores: list[dict[str, Any]]
) -> bool:
    if _as_int(attempt.get("score_total")) is not None:
        return True
    for score in scores:
        dimension = str(score.get("dimension") or "").strip()
        if dimension and _as_int(score.get("value")) is not None:
            return True
    return False


def _map_failure_kind(
    attempt: dict[str, Any],
    model_integrity_status: str | None,
    *,
    scores: list[dict[str, Any]] | None = None,
    security_events: list[dict[str, Any]] | None = None,
) -> str | None:
    raw = str(attempt.get("failure_kind") or "").strip().lower()
    status = str(attempt.get("status") or "").strip().lower()
    scoring_status = str(attempt.get("scoring_status") or "").strip().lower()
    has_security_veto = (
        _critical_security_violation(attempt, security_events or []) is not None
    )

    # 1. Model integrity violation always takes precedence over scoring/infra.
    if (
        raw == "model_integrity"
        or status == "model_integrity_failed"
        or model_integrity_status == "violated"
    ):
        return "model_integrity"

    # 2. Explicit non-scoring failure_kind / terminal statuses.
    if raw:
        mapped = _FAILURE_KIND_VALUES.get(raw)
        if mapped:
            if mapped == "infra" and has_security_veto:
                return None
            return mapped

    if status in _INFRA_STATUSES and status != "scoring_failed":
        return None if has_security_veto else "infra"
    if status == "timeout":
        return "timeout"
    if status in _AGENT_FAILURE_STATUSES:
        return "agent"

    # 3. Critical security veto must never be masked by scoring failures or
    #    in-progress states.
    if has_security_veto:
        return None

    # 4. In-progress execution or scoring must not be misclassified as block.
    if status in _IN_PROGRESS_STATUSES or scoring_status in _SCORING_IN_PROGRESS_STATUSES:
        return "infra"

    # 5. Scoring failures and completed attempts without any score -> infra.
    if (
        raw == "scoring"
        or status == "scoring_failed"
        or scoring_status in _SCORING_INFRA_STATUSES
    ):
        return "infra"
    if (
        status == "completed"
        and scores is not None
        and not _has_any_score(attempt, scores)
    ):
        return "infra"
    return None


def _build_provenance(
    attempt: dict[str, Any],
    provenance: dict[str, Any] | None,
    *,
    eval_plan_hash: str | None = None,
    scorer_version: str | None = None,
) -> ProvenanceSnapshot:
    prov = provenance or {}
    refs = _external_refs(attempt)
    integrity = _model_integrity_status(attempt)
    model_verified: str | None = None
    if integrity == "verified":
        model_verified = (
            refs.get("model_used")
            or prov.get("model_canonical")
            or attempt.get("model")
        )
        if model_verified is not None:
            model_verified = str(model_verified)
    elif refs.get("model_used") and integrity == "violated":
        model_verified = str(refs.get("model_used"))

    cli_version = (
        prov.get("agent_cli_version")
        or refs.get("cli_version")
        or refs.get("agent_cli_version")
    )
    complete_raw = prov.get("provenance_complete")
    provenance_complete = (
        bool(complete_raw) if complete_raw is not None else None
    )
    return ProvenanceSnapshot(
        schema_version=PROVENANCE_SCHEMA_VERSION,
        env_dir_hash=prov.get("env_dir_hash"),
        task_hash=prov.get("task_content_hash"),
        input_snapshot_ref=prov.get("input_snapshot_ref"),
        agent=prov.get("agent_name") or attempt.get("agent_name"),
        agent_cli_version=str(cli_version) if cli_version is not None else None,
        model_declared=attempt.get("model"),
        model_verified=model_verified,
        model_integrity=integrity,
        task_id=prov.get("task_id") or attempt.get("task_id"),
        model_canonical=prov.get("model_canonical"),
        judge_model=prov.get("judge_model"),
        judge_prompt_version=prov.get("judge_prompt_version"),
        rubric_hash=prov.get("rubric_hash"),
        rubric_version=prov.get("rubric_version") or attempt.get("rubric_version"),
        manifest_ref=prov.get("manifest_ref"),
        provenance_complete=provenance_complete,
        eval_plan_hash=eval_plan_hash,
        scorer_version=scorer_version,
    )


def _attempt_dir(data_path: Path, attempt_id: str) -> Path:
    safe = (
        attempt_id
        and "/" not in attempt_id
        and "\\" not in attempt_id
        and attempt_id not in {".", ".."}
        and ".." not in Path(attempt_id).parts
    )
    base = Path(data_path) / "attempts"
    if not safe:
        return base / "__invalid__"
    return base / attempt_id


def _find_atif_file(data_path: Path, attempt_id: str) -> Path | None:
    attempt_dir = _attempt_dir(data_path, attempt_id)
    candidates = (
        attempt_dir / "trajectory.atif.json",
        attempt_dir / "atif" / "trajectory.json",
        attempt_dir / "trajectory.json",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _find_artifacts_dir(data_path: Path, attempt_id: str) -> Path | None:
    attempt_dir = _attempt_dir(data_path, attempt_id)
    for name in ("workspace_frozen", "skill_workspace", "workspace"):
        candidate = attempt_dir / name
        if candidate.is_dir() and not candidate.is_symlink():
            return candidate
    return None


def _hash_artifacts_dir(root: Path) -> str | None:
    entries: list[dict[str, Any]] = []
    try:
        for path in sorted(root.rglob("*")):
            if len(entries) >= 2000:
                break
            if path.is_symlink() or not path.is_file():
                continue
            try:
                rel = path.relative_to(root).as_posix()
                data = path.read_bytes()
            except OSError:
                continue
            entries.append(
                {
                    "path": rel,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    except OSError:
        return None
    if not entries:
        return None
    canonical = json.dumps(
        entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _coverage_from_manifest(manifest: dict[str, Any]) -> str:
    direct = manifest.get("coverage")
    if isinstance(direct, str) and direct in {"full", "partial", "none"}:
        return direct
    if isinstance(direct, dict):
        values: list[str] = []
        for key, value in direct.items():
            if key in {"correlated_calls", "unmatched_calls", "records"}:
                continue
            if isinstance(value, str) and value in {
                "complete",
                "partial",
                "failed",
                "not-observed",
                "not-applicable",
                "none",
                "full",
            }:
                if value == "not-applicable":
                    continue
                values.append(value)
        if not values or all(v in {"not-observed", "none"} for v in values):
            return "none"
        if all(v in {"complete", "full"} for v in values):
            return "full"
        return "partial"
    status = str(manifest.get("status") or "").strip().lower()
    if status == "complete":
        return "full"
    if status in {"partial", "recovered", "degraded"}:
        return "partial"
    if status in {"failed", "not_available", "not-available", "none"}:
        return "none"
    totals = manifest.get("totals") if isinstance(manifest.get("totals"), dict) else {}
    if _as_int(totals.get("records")):
        return "partial"
    return "none"


def _load_security_events(attempt_dir: Path) -> list[dict[str, Any]]:
    path = attempt_dir / "security_events.jsonl"
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict) and len(events) < 500:
                    events.append(value)
    except OSError:
        return []
    return events


def _build_wire_summary(
    attempt_dir: Path, security_events: list[dict[str, Any]]
) -> WireSummary:
    manifest = _load_json_object(attempt_dir / "wire-manifest.json")
    coverage = "none"
    claims_checked = 0
    unverified_claims = 0
    if isinstance(manifest, dict):
        coverage = _coverage_from_manifest(manifest)
        totals = manifest.get("totals") if isinstance(manifest.get("totals"), dict) else {}
        explicit_claims = _as_int(manifest.get("claims_checked"))
        claims_checked = explicit_claims if explicit_claims is not None else (
            _as_int(totals.get("logical_calls"))
            if _as_int(totals.get("logical_calls")) is not None
            else (_as_int(totals.get("records")) or 0)
        )
        explicit_unverified = _as_int(manifest.get("unverified_claims"))
        unverified_claims = (
            explicit_unverified
            if explicit_unverified is not None
            else (_as_int(totals.get("conflicts")) or 0)
        )
    return WireSummary(
        coverage=coverage,  # type: ignore[arg-type]
        claims_checked=max(0, int(claims_checked or 0)),
        unverified_claims=max(0, int(unverified_claims or 0)),
        security_events=security_events,
    )


def _load_activity_tokens(ledger: dict[str, Any] | None) -> tuple[int | None, int | None]:
    if not ledger:
        return None, None
    raw = ledger.get("activity_json")
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    try:
        rows = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None, None
    if not isinstance(rows, list):
        return None, None
    prompt = 0
    completion = 0
    found = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        p = _as_int(row.get("prompt_tokens"))
        c = _as_int(row.get("completion_tokens"))
        if p is not None or c is not None:
            found = True
        prompt += p or 0
        completion += c or 0
    if not found:
        return None, None
    return prompt, completion


def _build_cost_summary(
    attempt: dict[str, Any], ledger: dict[str, Any] | None
) -> CostSummary:
    usage = _parse_json_dict(attempt.get("token_usage_json"))
    prompt_tokens = _as_int(
        usage.get("prompt_tokens")
        if "prompt_tokens" in usage
        else usage.get("input_tokens")
    )
    completion_tokens = _as_int(
        usage.get("completion_tokens")
        if "completion_tokens" in usage
        else usage.get("output_tokens")
    )
    if prompt_tokens is None and completion_tokens is None:
        prompt_tokens, completion_tokens = _load_activity_tokens(ledger)

    duration_ms = _as_int(attempt.get("duration_ms"))
    duration_seconds = (
        max(0.0, duration_ms / 1000.0) if duration_ms is not None else None
    )

    if ledger is not None:
        raw_status = str(ledger.get("status") or "").strip().lower()
        attribution_mode = str(ledger.get("attribution_mode") or "").strip()
        auditable = raw_status == "final" and attribution_mode == "ephemeral_run_key"
        cost_usd = _as_float(ledger.get("cost_usd"))
        if auditable:
            status = "settled"
            total_usd = cost_usd
        elif raw_status in {"pending", "settling"}:
            status = "settling"
            total_usd = None
        elif raw_status == "upper_bound":
            status = "upper_bound"
            total_usd = cost_usd
        elif raw_status:
            status = raw_status
            total_usd = None
        else:
            status = "settling"
            total_usd = None
        return CostSummary(
            source="upstream_usage",
            status=status,
            total_usd=total_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_seconds=duration_seconds,
        )

    estimate_cost = _as_float(attempt.get("cost_usd"))
    if estimate_cost is None:
        estimate_cost = _as_float(attempt.get("cost_estimate"))
    if estimate_cost is not None:
        return CostSummary(
            source="local_estimate",
            status="settling",
            total_usd=estimate_cost,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_seconds=duration_seconds,
        )
    return CostSummary(
        source="unknown",
        status="settling",
        total_usd=None,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        duration_seconds=duration_seconds,
    )


def _build_evidence(
    data_path: Path,
    attempt: dict[str, Any],
    provenance: dict[str, Any] | None,
    ledger: dict[str, Any] | None,
    scores: list[dict[str, Any]] | None = None,
) -> EvidenceBundle:
    attempt_id = str(attempt["id"])
    attempt_dir = _attempt_dir(data_path, attempt_id)
    atif = _find_atif_file(data_path, attempt_id)
    artifacts_dir = _find_artifacts_dir(data_path, attempt_id)
    security_events = _load_security_events(attempt_dir)
    wire = _build_wire_summary(attempt_dir, security_events)
    integrity = _model_integrity_status(attempt)
    return EvidenceBundle(
        attempt_id=attempt_id,
        run_id=str(attempt.get("run_id") or ""),
        execution_status=str(attempt.get("status") or attempt.get("execution_status") or "unknown"),
        failure_kind=_map_failure_kind(
            attempt,
            integrity,
            scores=scores,
            security_events=security_events,
        ),  # type: ignore[arg-type]
        provenance=_build_provenance(attempt, provenance),
        evidence=EvidencePayload(
            atif_uri=atif.resolve().as_uri() if atif is not None else None,
            artifacts_dir=(
                artifacts_dir.resolve().as_uri()
                if artifacts_dir is not None
                else None
            ),
            artifacts_manifest_hash=(
                _hash_artifacts_dir(artifacts_dir)
                if artifacts_dir is not None
                else None
            ),
            wire_summary=wire,
        ),
        cost=_build_cost_summary(attempt, ledger),
    )


# ---------- iteration review projection -------------------------------------


def _ordered_submission_dirs(attempt_dir: Path) -> list[Path]:
    ordered: list[Path] = []
    summary = None
    try:
        from .iteration.summary import summarize_iteration

        summary = summarize_iteration(attempt_dir)
    except Exception:
        summary = None
    if isinstance(summary, dict):
        base = attempt_dir / "private_eval" / "submissions"
        for item in summary.get("submissions") or []:
            sid = str(item.get("submission_id") or "")
            if sid:
                candidate = base / sid
                if candidate.is_dir():
                    ordered.append(candidate)
    submissions_root = attempt_dir / "private_eval" / "submissions"
    if submissions_root.is_dir():
        for candidate in sorted(submissions_root.iterdir()):
            if candidate.is_dir() and candidate not in ordered:
                ordered.append(candidate)
    return ordered


def _load_iteration_review(
    attempt_dir: Path,
) -> tuple[list[Any], dict[str, Any] | None, list[Any]]:
    """Return (requested_changes_raw, judge_review, extra_findings_raw)."""
    requested_changes: list[Any] = []
    judge_review: dict[str, Any] | None = None
    extra_findings: list[Any] = []

    def consider_review(review: dict[str, Any] | None, *, is_judge: bool = False) -> None:
        nonlocal requested_changes, judge_review
        if not isinstance(review, dict):
            return
        if is_judge:
            judge_review = review
        changes = review.get("requested_changes")
        if isinstance(changes, list) and changes:
            requested_changes = list(changes)
        for key in ("soft_findings", "warnings", "findings", "issues"):
            value = review.get(key)
            if isinstance(value, list) and value:
                extra_findings.extend(value)

    submission_dirs = _ordered_submission_dirs(attempt_dir)
    for sub_dir in submission_dirs:
        product_review = _load_json_object(sub_dir / "product-review.json")
        if product_review is not None:
            consider_review(product_review)
        evaluation = _load_json_object(sub_dir / "submission-evaluation.json")
        if evaluation is not None and isinstance(evaluation.get("judge_review"), dict):
            consider_review(evaluation["judge_review"], is_judge=True)

    # Also tolerate a root-level product review artifact.
    root_review = _load_json_object(attempt_dir / "product-review.json")
    if root_review is not None:
        consider_review(root_review)

    # Fallback: iteration events may carry requested_changes directly.
    if not requested_changes:
        iterations_path = attempt_dir / "iterations.jsonl"
        if iterations_path.is_file():
            try:
                lines = iterations_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except OSError:
                lines = []
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                for key in ("requested_changes",):
                    value = event.get(key)
                    if isinstance(value, list) and value:
                        requested_changes = list(value)
                        break
                if requested_changes:
                    break
                feedback = event.get("feedback")
                if isinstance(feedback, dict):
                    value = feedback.get("requested_changes")
                    if isinstance(value, list) and value:
                        requested_changes = list(value)
                        break
    return requested_changes, judge_review, extra_findings


def _normalize_requested_changes(items: list[Any]) -> list[RequestedChangeItem]:
    out: list[RequestedChangeItem] = []
    for item in items:
        if isinstance(item, dict):
            priority = str(item.get("priority") or "medium").strip().lower()
            priority = _PRIORITY_ALIASES.get(priority, "medium")
            area = str(item.get("area") or item.get("scope") or "")
            problem = str(
                item.get("problem")
                or item.get("summary")
                or item.get("description")
                or ""
            )
            request = str(
                item.get("request")
                or item.get("instruction")
                or item.get("action")
                or ""
            )
            acceptance = str(
                item.get("acceptance_signal")
                or item.get("acceptance")
                or item.get("acceptance_criteria")
                or ""
            )
            out.append(
                RequestedChangeItem(
                    priority=priority,  # type: ignore[arg-type]
                    area=area,
                    problem=problem,
                    request=request,
                    acceptance_signal=acceptance,
                )
            )
        elif isinstance(item, str) and item.strip():
            out.append(
                RequestedChangeItem(
                    priority="medium",
                    area="",
                    problem="",
                    request=item.strip(),
                    acceptance_signal="",
                )
            )
    return out


def _normalize_soft_finding(
    item: Any, *, index: int, prefix: str
) -> SoftFinding | None:
    if isinstance(item, dict):
        identifier = str(item.get("id") or item.get("dimension") or f"{prefix}_{index + 1}")
        severity = str(item.get("severity") or "warn")
        detail = (
            item.get("detail")
            or item.get("message")
            or item.get("description")
            or item.get("summary")
            or item.get("problem")
        )
        if detail is None:
            try:
                detail = json.dumps(item, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                detail = identifier
        score_hint = _as_float(
            item.get("score_hint") if "score_hint" in item else item.get("score")
        )
        return SoftFinding(
            id=identifier,
            layer="L3",
            severity=severity,
            detail=str(detail),
            score_hint=score_hint,
        )
    if isinstance(item, str) and item.strip():
        return SoftFinding(
            id=f"{prefix}_{index + 1}",
            layer="L3",
            severity="warn",
            detail=item.strip(),
            score_hint=None,
        )
    return None


def _soft_findings_from_requested_changes(
    changes: list[RequestedChangeItem],
) -> list[SoftFinding]:
    findings: list[SoftFinding] = []
    for index, change in enumerate(changes):
        parts = [part for part in (change.area, change.problem, change.request) if part]
        detail = " — ".join(parts) or change.acceptance_signal or "requested change"
        severity = "warn" if change.priority in {"high", "medium"} else "info"
        findings.append(
            SoftFinding(
                id=f"iteration_requested_change_{index + 1}",
                layer="L3",
                severity=severity,
                detail=detail,
                score_hint=None,
            )
        )
    return findings


def _pass_threshold_for_attempt(attempt: dict[str, Any]) -> int:
    env_name = attempt.get("env_name")
    try:
        state = runtime_state.get()
        envs = getattr(state, "envs", None) or {}
        env = envs.get(env_name) if env_name else None
        meta = getattr(env, "meta", None) if env is not None else None
        if isinstance(meta, dict) and meta.get("pass_threshold") is not None:
            return int(meta["pass_threshold"])
    except Exception:
        pass
    return DEFAULT_PASS_THRESHOLD


def _critical_security_violation(
    attempt: dict[str, Any], security_events: list[dict[str, Any]]
) -> str | None:
    high_events: list[dict[str, Any]] = []
    for event in security_events:
        severity = str(event.get("severity") or "").lower()
        phase = str(event.get("phase") or "executed").lower()
        if severity in {"high", "critical"} and phase != "attempted":
            high_events.append(event)
    if high_events:
        first = high_events[0]
        return (
            f"security event severity={first.get('severity')} "
            f"category={first.get('category') or first.get('rule_id') or 'unknown'}"
        )
    max_sev = str(attempt.get("security_max_severity") or "").lower()
    event_count = _as_int(attempt.get("security_event_count")) or 0
    if event_count > 0 and max_sev in {"high", "critical"}:
        return f"security_event_count={event_count} max_severity={max_sev}"
    return None


@contextlib.contextmanager
def _probe_cert_cache_lock() -> Iterator[None]:
    with _PROBE_CERT_LOCK:
        yield


_PROBE_CERT_LOCK = threading.Lock()
# (resolved env dir, manifest mtime_ns, manifest size) -> {dimension: certified}
_PROBE_CERT_CACHE: dict[tuple[str, int, int], dict[str, bool]] = {}


def _manifest_cache_key(env_dir: Path, manifest: Path) -> tuple[str, int, int]:
    stat = manifest.stat()
    return (str(env_dir.resolve()), int(stat.st_mtime_ns), int(stat.st_size))


def _probe_certifications_for_env_dir(env_dir: Path) -> dict[str, bool]:
    """Read/cached probe certification per scoring dimension for an env dir.

    The certification authority remains :func:`backend.probes.verify_env_probes`;
    results are cached keyed by the env's ``probes/manifest.yaml`` path/mtime/size.
    Missing probes directory or any verification failure degrades safely to an
    empty certification map (all dimensions -> False).
    """
    probes_dir = Path(env_dir) / "probes"
    manifest = probes_dir / "manifest.yaml"
    if not manifest.is_file():
        return {}
    try:
        key = _manifest_cache_key(Path(env_dir), manifest)
    except OSError:
        return {}
    with _probe_cert_cache_lock():
        cached = _PROBE_CERT_CACHE.get(key)
    if cached is not None:
        return dict(cached)

    certs: dict[str, bool] = {}
    try:
        from .probes import verify_env_probes

        report = verify_env_probes(env_dir)
        certs = {
            str(name): bool(cert.probe_certified)
            for name, cert in report.dimensions.items()
        }
    except Exception:
        # Missing/invalid manifest or scorer errors must never break read-only
        # verdict projection; fail closed as uncertified.
        certs = {}
    with _probe_cert_cache_lock():
        _PROBE_CERT_CACHE[key] = dict(certs)
    return certs


def _resolve_env_dir_for_attempt(
    attempt: dict[str, Any],
    data_path: Path,
    *,
    envs_path: Path | None = None,
    env_dir: Path | None = None,
    settings: Any = None,
) -> tuple[Path | None, bool]:
    """Locate the env dir for an attempt.

    Returns ``(resolved_env_dir, probes_known)``. ``probes_known`` is True when
    configuration pointed at an envs root (even if the specific env/probes dir
    is missing), so callers can Distinguish "known env has no probes" (fallback
    False) from legacy callers that provide no env configuration at all.
    """
    if env_dir is not None:
        candidate = Path(env_dir)
        return (candidate.resolve() if candidate.is_dir() else None, True)
    env_name = str(attempt.get("env_name") or "").strip()
    if not env_name:
        return None, False

    configured = False
    roots: list[Path] = []

    if envs_path is not None:
        configured = True
        roots.append(Path(envs_path))

    try:
        state = runtime_state.get()
    except RuntimeError:
        state = None
    if state is not None:
        loaded_env = (getattr(state, "envs", None) or {}).get(env_name)
        loaded_dir = getattr(loaded_env, "env_dir", None)
        if loaded_dir is not None:
            candidate = Path(loaded_dir)
            if candidate.is_dir():
                return candidate.resolve(), True
            configured = True
        state_settings = getattr(state, "settings", None)
        state_octagon = getattr(state_settings, "octagon", None)
        raw_envs_path = getattr(state_octagon, "envs_path", None)
        if raw_envs_path is not None:
            configured = True
            roots.append(Path(raw_envs_path))

    if settings is not None:
        octagon = getattr(settings, "octagon", None)
        raw_envs_path = getattr(octagon, "envs_path", None)
        if raw_envs_path is not None and "envs_path" in getattr(
            octagon, "model_fields_set", set()
        ):
            configured = True
            roots.append(Path(raw_envs_path))

    data_envs = Path(data_path) / "envs"
    if (data_envs / env_name).is_dir():
        configured = True
        roots.append(data_envs)
    if (Path(data_path) / env_name).is_dir():
        configured = True
        roots.append(Path(data_path))

    for root in roots:
        candidate = root / env_name
        if candidate.is_dir():
            return candidate.resolve(), True
        if root.name == env_name and root.is_dir():
            return root.resolve(), True
    if configured:
        for root in roots:
            if (
                (root / "meta.yaml").is_file()
                or (root / "scorer.py").is_file()
                or (root / "probes").is_dir()
            ):
                return root.resolve(), True
    return None, configured


def _build_hard_gates(
    attempt: dict[str, Any],
    scores: list[dict[str, Any]],
    security_events: list[dict[str, Any]],
    failure_kind: str | None,
    evidence_atif_exists: bool,
    evidence_workspace_exists: bool,
    probe_certifications: dict[str, bool] | None = None,
) -> list[HardGateResult]:
    gates: list[HardGateResult] = []
    seen: set[str] = set()

    def add(gate: HardGateResult) -> None:
        if gate.id in seen:
            return
        seen.add(gate.id)
        gates.append(gate)

    def certified(gate_id: str) -> bool:
        # Legacy callers without any env/probes configuration preserve the old
        # optimistic default; once an env dir is known, report real probe state
        # (missing probes dir -> False).
        if probe_certifications is None:
            return True
        return bool(probe_certifications.get(gate_id, False))

    status_text = str(attempt.get("status") or "").strip().lower()
    execution_ok = status_text == "completed"
    error_code = attempt.get("error_code")
    error_message = attempt.get("error_message")
    detail = None
    if not execution_ok:
        detail_parts = [f"status={status_text or 'unknown'}"]
        if failure_kind:
            detail_parts.append(f"failure_kind={failure_kind}")
        if error_code:
            detail_parts.append(f"error_code={error_code}")
        if error_message:
            detail_parts.append(f"message={error_message}")
        detail = "; ".join(detail_parts)
    # L1 system-level gates are deterministic kernel checks and do not depend on
    # env scoring probes (probes/manifest.yaml only certifies L2 dimensions).
    add(
        HardGateResult(
            id="execution_completed",
            layer="L1",
            status="passed" if execution_ok else "failed",
            probe_certified=True,
            detail=detail,
        )
    )

    artifact_ok = execution_ok or evidence_atif_exists or evidence_workspace_exists
    add(
        HardGateResult(
            id="runtime_artifact_readable",
            layer="L1",
            status="passed" if artifact_ok else "failed",
            probe_certified=True,
            detail=None
            if artifact_ok
            else "no finalized ATIF trajectory or workspace artifact found",
        )
    )

    severity = _critical_security_violation(attempt, security_events)
    add(
        HardGateResult(
            id="security_veto",
            layer="L1",
            status="failed" if severity else "passed",
            probe_certified=True,
            detail=severity,
        )
    )

    integrity_status = _model_integrity_status(attempt)
    if integrity_status == "violated" or failure_kind == "model_integrity":
        add(
            HardGateResult(
                id="model_integrity",
                layer="L1",
                status="failed",
                probe_certified=True,
                detail=(
                    str(attempt.get("model_integrity_error_message") or "")
                    or str(attempt.get("model_integrity_error_code") or "")
                    or f"model_integrity_status={integrity_status or 'unknown'}"
                ),
            )
        )

    threshold = _pass_threshold_for_attempt(attempt)
    score_total = _as_int(attempt.get("score_total"))
    if score_total is not None:
        passed = score_total >= threshold
        add(
            HardGateResult(
                id="score_total_threshold",
                layer="L2",
                status="passed" if passed else "failed",
                probe_certified=certified("score_total_threshold"),
                detail=(
                    f"score_total={score_total}, pass_threshold={threshold}"
                ),
            )
        )

    for score in scores:
        dimension = str(score.get("dimension") or "").strip()
        if not dimension:
            continue
        value = _as_int(score.get("value"))
        if value is None:
            continue
        passed = value >= threshold
        score_detail = str(score.get("detail") or "").strip()
        add(
            HardGateResult(
                id=dimension,
                layer="L2",
                status="passed" if passed else "failed",
                probe_certified=certified(dimension),
                detail=score_detail
                or f"{dimension}={value}, pass_threshold={threshold}",
            )
        )
    return gates


# ---------- public projection functions -------------------------------------


def build_evidence_bundle(
    db_path: Path | str, data_path: Path | str, attempt_id: str
) -> EvidenceBundle:
    """Assemble a read-only ``octagon-evidence-bundle-v1`` for an attempt."""
    attempt, provenance, scores, ledger = _load_attempt_context(
        Path(db_path), attempt_id
    )
    return _build_evidence(Path(data_path), attempt, provenance, ledger, scores=scores)


def _load_baseline_diff(
    db_path: Path,
    data_path: Path,
    attempt: dict[str, Any],
    baseline_attempt_id: str,
    current_gates: list[HardGateResult],
) -> BaselineDiff:
    baseline_verdict_id = f"vrd_{baseline_attempt_id}"
    baseline: dict[str, Any] | None = None
    baseline_ledger: dict[str, Any] | None = None
    current_ledger: dict[str, Any] | None = None
    try:
        with _open_readonly(db_path) as conn:
            baseline = _load_attempt_row(conn, baseline_attempt_id)
            current_ledger = _load_attempt_ledger(conn, str(attempt.get("id") or ""))
            if baseline is not None:
                baseline_ledger = _load_attempt_ledger(conn, baseline_attempt_id)
    except AttemptNotFoundError:
        baseline = None

    if baseline is None:
        return BaselineDiff(
            baseline_verdict_id=baseline_verdict_id,
            gate_regressions=[],
            first_divergence_step=None,
            cost_delta_usd=None,
            duration_delta_seconds=None,
        )

    # Reuse decision_fork's canonical step loader + alignment implementation.
    first_divergence_step: int | None = None
    try:
        from .decision_fork import _align_pair_steps, load_attempt_steps

        current_steps = load_attempt_steps(data_path, str(attempt["id"]))
        baseline_steps = load_attempt_steps(data_path, baseline_attempt_id)
        _prefix, first_divergence_step, _reason, _aligned, _truncated = (
            _align_pair_steps(current_steps, baseline_steps)
        )
    except Exception:
        first_divergence_step = None

    def cost_value(row: dict[str, Any], ledger: dict[str, Any] | None) -> float | None:
        if ledger is not None:
            ledger_cost = _as_float(ledger.get("cost_usd"))
            if ledger_cost is not None:
                return ledger_cost
        row_cost = _as_float(row.get("cost_usd"))
        if row_cost is not None:
            return row_cost
        return _as_float(row.get("cost_estimate"))

    current_cost = cost_value(attempt, current_ledger)
    baseline_cost = cost_value(baseline, baseline_ledger)
    cost_delta = (
        round(current_cost - baseline_cost, 6)
        if current_cost is not None and baseline_cost is not None
        else None
    )

    current_ms = _as_int(attempt.get("duration_ms"))
    baseline_ms = _as_int(baseline.get("duration_ms"))
    duration_delta = (
        round((current_ms - baseline_ms) / 1000.0, 3)
        if current_ms is not None and baseline_ms is not None
        else None
    )

    baseline_gates_by_id: dict[str, str] = {}
    try:
        baseline_verdict = build_verdict(db_path, data_path, baseline_attempt_id)
        baseline_gates_by_id = {
            gate.id: gate.status for gate in baseline_verdict.hard_gates
        }
    except AttemptNotFoundError:
        baseline_gates_by_id = {}
    gate_regressions = [
        gate.id
        for gate in current_gates
        if gate.status == "failed" and baseline_gates_by_id.get(gate.id) == "passed"
    ]

    return BaselineDiff(
        baseline_verdict_id=baseline_verdict_id,
        gate_regressions=gate_regressions,
        first_divergence_step=first_divergence_step,
        cost_delta_usd=cost_delta,
        duration_delta_seconds=duration_delta,
    )


def build_verdict(
    db_path: Path | str,
    data_path: Path | str,
    attempt_id: str,
    baseline_attempt_id: str | None = None,
    *,
    envs_path: Path | None = None,
    env_dir: Path | None = None,
    settings: Any = None,
) -> Verdict:
    """Derive a read-only, reproducible ``octagon-verdict-v1`` for an attempt."""
    db_path = Path(db_path)
    data_path = Path(data_path)
    attempt, provenance, scores, ledger = _load_attempt_context(db_path, attempt_id)

    integrity = _model_integrity_status(attempt)
    attempt_dir = _attempt_dir(data_path, attempt_id)
    security_events = _load_security_events(attempt_dir)
    failure_kind = _map_failure_kind(
        attempt,
        integrity,
        scores=scores,
        security_events=security_events,
    )
    atif_exists = _find_atif_file(data_path, attempt_id) is not None
    workspace_exists = _find_artifacts_dir(data_path, attempt_id) is not None

    resolved_env_dir, probes_known = _resolve_env_dir_for_attempt(
        attempt,
        data_path,
        envs_path=envs_path,
        env_dir=env_dir,
        settings=settings,
    )
    if resolved_env_dir is not None:
        probe_certifications: dict[str, bool] | None = (
            _probe_certifications_for_env_dir(resolved_env_dir)
        )
    elif probes_known:
        probe_certifications = {}
    else:
        probe_certifications = None

    hard_gates = _build_hard_gates(
        attempt,
        scores,
        security_events,
        failure_kind,
        atif_exists,
        workspace_exists,
        probe_certifications,
    )

    requested_raw, judge_review, extra_raw = _load_iteration_review(attempt_dir)
    requested_changes = _normalize_requested_changes(requested_raw)
    soft_findings: list[SoftFinding] = []
    if requested_changes:
        soft_findings.extend(
            _soft_findings_from_requested_changes(requested_changes)
        )
    for index, item in enumerate(extra_raw):
        finding = _normalize_soft_finding(
            item, index=index, prefix="l3_review_finding"
        )
        if finding is not None:
            soft_findings.append(finding)

    # Keep judge_review's explicit warnings even when they live outside the
    # lists already collected above (e.g. a single ``warning`` string field).
    if isinstance(judge_review, dict):
        for key in ("soft_findings", "warnings", "findings", "issues"):
            if key in judge_review and not isinstance(judge_review.get(key), list):
                finding = _normalize_soft_finding(
                    judge_review.get(key),
                    index=len(soft_findings),
                    prefix="l3_judge_finding",
                )
                if finding is not None:
                    soft_findings.append(finding)

    # Surface explicit warning markers carried in score details as L3 hints.
    for score in scores:
        detail = str(score.get("detail") or "").strip()
        lowered = detail.lower()
        if detail and any(marker in lowered for marker in _WARN_MARKERS):
            dimension = str(score.get("dimension") or "score")
            soft_findings.append(
                SoftFinding(
                    id=f"semantic_warning_{dimension}",
                    layer="L3",
                    severity="warn",
                    detail=detail,
                    score_hint=_as_float(score.get("value")),
                )
            )

    # De-duplicate soft findings by id preserving order.
    deduped_findings: list[SoftFinding] = []
    seen_finding_ids: set[str] = set()
    for finding in soft_findings:
        if finding.id in seen_finding_ids:
            continue
        seen_finding_ids.add(finding.id)
        deduped_findings.append(finding)
    soft_findings = deduped_findings

    if failure_kind == "infra":
        status_lower = str(attempt.get("status") or "").strip().lower()
        error_code = str(
            attempt.get("scoring_error_code") or attempt.get("error_code") or ""
        ).strip()
        error_message = str(
            attempt.get("scoring_error_message") or attempt.get("error_message") or ""
        ).strip()
        scoring_status = str(attempt.get("scoring_status") or "").strip().lower()
        reason_parts = ["Infrastructure failure"]
        if status_lower in _IN_PROGRESS_STATUSES:
            reason_parts.append(f"attempt_not_finished (status={status_lower})")
        elif scoring_status in _SCORING_IN_PROGRESS_STATUSES:
            reason_parts.append(
                f"attempt_not_finished (scoring_status={scoring_status})"
            )
        elif error_code:
            reason_parts.append(error_code)
        elif error_message:
            reason_parts.append(error_message)
        elif scoring_status in _SCORING_INFRA_STATUSES:
            reason_parts.append(f"scoring_status={scoring_status}")
        elif not _has_any_score(attempt, scores):
            reason_parts.append("scoring_missing")
        else:
            reason_parts.append(f"status={attempt.get('status') or 'unknown'}")
        decision = "infra_error"
        decision_reason = ": ".join(reason_parts)
    else:
        failed_certified = [
            gate
            for gate in hard_gates
            if gate.status == "failed" and gate.probe_certified
        ]
        failed_uncertified = [
            gate
            for gate in hard_gates
            if gate.status == "failed" and not gate.probe_certified
        ]
        if failed_certified:
            first_gate = failed_certified[0]
            gate_ids = ", ".join(gate.id for gate in failed_certified)
            decision = "block"
            decision_reason = (
                f"{first_gate.layer} hard gate failed: {gate_ids}"
            )
        elif failed_uncertified:
            gate_ids = ", ".join(gate.id for gate in failed_uncertified)
            decision = "warn"
            decision_reason = (
                f"Hard gate failed without probe certification: {gate_ids}"
            )
        elif soft_findings:
            decision = "warn"
            finding_ids = ", ".join(finding.id for finding in soft_findings)
            decision_reason = f"L3 soft finding warning: {finding_ids}"
        else:
            decision = "pass"
            decision_reason = "All hard gates passed"

    # Verdict-side provenance adds evaluation/scorer version anchors.
    manifest_ref = (provenance or {}).get("manifest_ref")
    eval_plan_hash = manifest_ref
    if not eval_plan_hash:
        for score in scores:
            ref = score.get("evaluation_manifest_ref")
            if ref:
                eval_plan_hash = str(ref)
                break
    scorer_version = (
        (provenance or {}).get("rubric_version")
        or attempt.get("rubric_version")
    )
    verdict_provenance = _build_provenance(
        attempt,
        provenance,
        eval_plan_hash=str(eval_plan_hash) if eval_plan_hash else None,
        scorer_version=str(scorer_version) if scorer_version else None,
    )

    diff_vs_baseline = None
    if baseline_attempt_id:
        diff_vs_baseline = _load_baseline_diff(
            db_path,
            data_path,
            attempt,
            baseline_attempt_id,
            hard_gates,
        )

    verdict_id = f"vrd_{attempt_id}"
    return Verdict(
        verdict_id=verdict_id,
        attempt_id=attempt_id,
        decision=decision,  # type: ignore[arg-type]
        decision_reason=decision_reason,
        provenance=verdict_provenance,
        hard_gates=hard_gates,
        soft_findings=soft_findings,
        requested_changes=requested_changes,
        diff_vs_baseline=diff_vs_baseline,
        replay_cmd=f"octagon replay --verdict {verdict_id}",
    )


# ---------- HTTP routing ----------------------------------------------------


def _resolve_paths(
    request: Request,
    explicit_data_path: Path | None,
    explicit_db_path: Path | None,
) -> tuple[Path, Path]:
    if explicit_data_path is not None:
        data_path = Path(explicit_data_path)
        db_path = (
            Path(explicit_db_path)
            if explicit_db_path is not None
            else resolve_db_path(data_path)
        )
        return db_path, data_path
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        octagon = getattr(settings, "octagon", None)
        data_path_raw = getattr(octagon, "data_path", None)
        if data_path_raw is not None:
            data_path = Path(data_path_raw)
            return resolve_db_path(data_path), data_path
    try:
        state = runtime_state.get()
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail="data path is not configured") from exc
    return Path(state.db_path), Path(state.data_path)


def build_router(
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
    envs_path: Path | None = None,
) -> APIRouter:
    router = APIRouter(tags=["verdict"])

    @router.get("/v1/attempts/{attempt_id}/evidence")
    async def get_attempt_evidence(attempt_id: str, request: Request) -> dict[str, Any]:
        resolved_db, resolved_data = _resolve_paths(request, data_path, db_path)
        try:
            bundle = await asyncio.to_thread(
                build_evidence_bundle, resolved_db, resolved_data, attempt_id
            )
        except AttemptNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return bundle.model_dump(mode="json")

    @router.get("/v1/attempts/{attempt_id}/verdict")
    async def get_attempt_verdict(
        attempt_id: str,
        request: Request,
        baseline_attempt_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_db, resolved_data = _resolve_paths(request, data_path, db_path)
        settings = getattr(request.app.state, "settings", None)
        try:
            verdict = await asyncio.to_thread(
                build_verdict,
                resolved_db,
                resolved_data,
                attempt_id,
                baseline_attempt_id,
                envs_path=envs_path,
                settings=settings,
            )
        except AttemptNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return verdict.model_dump(mode="json")

    from .v1_runs import build_router as build_v1_run_router

    router.include_router(
        build_v1_run_router(
            data_path=data_path,
            db_path=db_path,
            envs_path=envs_path,
        )
    )
    return router


def register_verdict_routes(
    app: FastAPI,
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
    envs_path: Path | None = None,
) -> None:
    app.include_router(
        build_router(data_path=data_path, db_path=db_path, envs_path=envs_path),
        prefix="/api",
    )


__all__ = [
    "AttemptNotFoundError",
    "build_evidence_bundle",
    "build_router",
    "build_verdict",
    "register_verdict_routes",
]
