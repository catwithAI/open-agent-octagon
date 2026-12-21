"""Read-only bridge between Skill Eval immutable snapshots/telemetry and Core Octagon."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from backend.config import SkillEvalSection, Settings, resolve_skill_eval_db_path
from backend.cost.estimate import compute_breakdown

from .process import display, project
from .storage import Store


def _connect_readonly(db_path: Path) -> sqlite3.Connection | None:
    path = Path(db_path)
    if not path.is_file():
        return None
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def _db_has_skill_tables(db_path: Path) -> bool:
    conn = _connect_readonly(db_path)
    if conn is None:
        return False
    try:
        return _table_exists(conn, "skill_eval_versions") and _table_exists(
            conn, "skill_eval_skills"
        )
    finally:
        conn.close()


def _resolve_bridge_db_path(
    db_path: Path | str | Settings | SkillEvalSection | None = None,
    *,
    settings: Settings | SkillEvalSection | None = None,
) -> Path:
    """Resolve the Skill Eval DB for bridge reads.

    Accepts an explicit path, a ``Settings``/``SkillEvalSection`` config
    object, or ``settings=...``. When pointed at a legacy ``octagon.db`` that
    has no Skill Eval tables yet, transparently falls back to a populated
    sibling ``skill_eval.db`` (migration compatibility for callers that still
    hold the main DB path).
    """
    if db_path is not None and not isinstance(db_path, (str, Path)):
        path = resolve_skill_eval_db_path(db_path)
    elif db_path is not None:
        path = Path(db_path)
    elif settings is not None:
        path = resolve_skill_eval_db_path(settings)
    else:
        raise ValueError("db_path or settings is required")
    if not _db_has_skill_tables(path) and path.name == "octagon.db":
        sibling = path.with_name("skill_eval.db")
        if _db_has_skill_tables(sibling):
            return sibling
    return path


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _manifest_file_count(manifest_ref: str, *, data_path: Path | None, db_path: Path) -> int:
    candidates: list[Path] = []
    if data_path is not None:
        candidates.append(Path(data_path))
    candidates.append(Path(db_path).parent)
    for root in candidates:
        try:
            store = Store(root)
            entries = store.get_manifest(manifest_ref)
            return len(entries)
        except Exception:
            continue
    return 0


def _pick_release_meta(
    releases: list[sqlite3.Row],
    snapshot_id: str,
) -> tuple[str, str]:
    """Return (kind, version_label) for a skill_eval_versions row."""
    published = [r for r in releases if r["status"] == "published"]
    if published:
        published.sort(
            key=lambda r: (r["published_at"] or "", r["created_at"] or "", r["id"]),
            reverse=True,
        )
        return "release", str(published[0]["version_label"])
    unpublished = [r for r in releases if r["status"] == "unpublished"]
    if unpublished:
        unpublished.sort(
            key=lambda r: (r["updated_at"] or "", r["created_at"] or "", r["id"]),
            reverse=True,
        )
        return "snapshot", str(unpublished[0]["version_label"])
    return "snapshot", f"snap-{snapshot_id[:8]}"


def _fetch_releases_by_version(
    conn: sqlite3.Connection,
    version_ids: Sequence[str],
) -> dict[str, list[sqlite3.Row]]:
    if not version_ids or not _table_exists(conn, "skill_eval_releases"):
        return {}
    placeholders = ",".join("?" for _ in version_ids)
    rows = conn.execute(
        f"SELECT id, skill_id, version_label, status, current_version_id, "
        f"published_at, created_at, updated_at "
        f"FROM skill_eval_releases WHERE current_version_id IN ({placeholders})",
        tuple(version_ids),
    ).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(str(row["current_version_id"]), []).append(row)
    return grouped


def list_bridge_snapshots(
    db_path: Path | str | Settings | SkillEvalSection | None = None,
    *,
    limit: int = 200,
    scope: str | None = None,
    data_path: Path | None = None,
    settings: Settings | SkillEvalSection | None = None,
) -> list[dict[str, Any]]:
    """List immutable Skill Eval snapshots and releases for Experiment Matrix selection.

    Gracefully returns ``[]`` when the database or Skill Eval tables do not exist.
    Drafts live in ``skill_eval_drafts`` and are excluded by construction.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    resolved_db = _resolve_bridge_db_path(db_path, settings=settings)
    conn = _connect_readonly(resolved_db)
    if conn is None:
        return []
    try:
        if not (
            _table_exists(conn, "skill_eval_versions")
            and _table_exists(conn, "skill_eval_skills")
        ):
            return []
        params: list[Any] = []
        where_clause = ""
        if scope is not None:
            where_clause = "WHERE s.scope_id = ?"
            params.append(scope)
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT
                v.id AS snapshot_id,
                v.skill_id AS skill_id,
                s.name AS skill_name,
                v.content_hash AS manifest_hash,
                v.manifest_ref AS manifest_ref,
                v.created_at AS created_at
            FROM skill_eval_versions v
            JOIN skill_eval_skills s ON s.id = v.skill_id
            {where_clause}
            ORDER BY v.created_at DESC, v.id DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        version_ids = [str(row["snapshot_id"]) for row in rows]
        releases_by_version = _fetch_releases_by_version(conn, version_ids)
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    for row in rows:
        snapshot_id = str(row["snapshot_id"])
        kind, version_label = _pick_release_meta(
            releases_by_version.get(snapshot_id, []),
            snapshot_id,
        )
        file_count = _manifest_file_count(
            str(row["manifest_ref"]),
            data_path=data_path,
            db_path=resolved_db,
        )
        items.append(
            {
                "snapshot_id": snapshot_id,
                "skill_id": str(row["skill_id"]),
                "skill_name": str(row["skill_name"]),
                "version_label": version_label,
                "kind": kind,
                "manifest_hash": str(row["manifest_hash"]),
                "created_at": str(row["created_at"]),
                "file_count": file_count,
            }
        )
    return items


def resolve_skill_snapshots(
    db_path: Path | str | Settings | SkillEvalSection | None = None,
    snapshot_ids: Sequence[str] = (),
    *,
    scope: str | None = None,
    settings: Settings | SkillEvalSection | None = None,
) -> list[dict[str, Any]]:
    """Resolve immutable Skill Eval snapshot IDs in deterministic request order.

    Raises ``ValueError`` if any requested ID does not exist or refers to a
    mutable draft rather than an immutable ``skill_eval_versions`` record.
    """
    requested = [str(sid) for sid in snapshot_ids]
    if not requested:
        return []
    resolved_db = _resolve_bridge_db_path(db_path, settings=settings)
    conn = _connect_readonly(resolved_db)
    if conn is None:
        raise ValueError(f"unknown skill snapshot id(s): {', '.join(requested)}")
    try:
        if not (
            _table_exists(conn, "skill_eval_versions")
            and _table_exists(conn, "skill_eval_skills")
        ):
            raise ValueError(f"unknown skill snapshot id(s): {', '.join(requested)}")
        placeholders = ",".join("?" for _ in requested)
        params: list[Any] = list(requested)
        scope_sql = ""
        if scope is not None:
            scope_sql = " AND s.scope_id = ?"
            params.append(scope)
        rows = conn.execute(
            f"""
            SELECT
                v.id AS snapshot_id,
                v.skill_id AS skill_id,
                s.name AS skill_name,
                v.content_hash AS manifest_hash,
                v.created_at AS created_at
            FROM skill_eval_versions v
            JOIN skill_eval_skills s ON s.id = v.skill_id
            WHERE v.id IN ({placeholders}){scope_sql}
            """,
            tuple(params),
        ).fetchall()
        found = {str(row["snapshot_id"]): row for row in rows}
        missing = [sid for sid in requested if sid not in found]
        if missing:
            draft_ids: set[str] = set()
            if _table_exists(conn, "skill_eval_drafts"):
                miss_ph = ",".join("?" for _ in missing)
                draft_rows = conn.execute(
                    f"SELECT id FROM skill_eval_drafts WHERE id IN ({miss_ph})",
                    tuple(missing),
                ).fetchall()
                draft_ids = {str(r["id"]) for r in draft_rows}
            if draft_ids:
                raise ValueError(
                    "skill_snapshot_ids must reference immutable snapshots, not mutable drafts: "
                    + ", ".join(sorted(draft_ids))
                )
            raise ValueError(f"unknown skill snapshot id(s): {', '.join(missing)}")
        releases_by_version = _fetch_releases_by_version(conn, requested)
    finally:
        conn.close()

    resolved: list[dict[str, Any]] = []
    for sid in requested:
        row = found[sid]
        kind, version_label = _pick_release_meta(
            releases_by_version.get(sid, []),
            sid,
        )
        resolved.append(
            {
                "snapshot_id": sid,
                "skill_id": str(row["skill_id"]),
                "skill_name": str(row["skill_name"]),
                "version_label": version_label,
                "kind": kind,
                "manifest_hash": str(row["manifest_hash"]),
                "created_at": str(row["created_at"]),
            }
        )
    return resolved


def _nonneg_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, parsed)


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _extract_usage_dict(event: dict[str, Any]) -> dict[str, Any] | None:
    envelope = event.get("payload")
    if not isinstance(envelope, dict):
        return None
    body = envelope.get("body")
    candidates: list[Any] = [envelope.get("usage"), envelope.get("token_usage")]
    if isinstance(body, dict):
        candidates.extend([body.get("usage"), body.get("token_usage"), body.get("metrics")])
        inner = body.get("payload")
        if isinstance(inner, dict):
            candidates.extend(
                [inner.get("usage"), inner.get("token_usage"), inner.get("metrics")]
            )
            turn = inner.get("turn")
            if isinstance(turn, dict):
                candidates.extend(
                    [turn.get("usage"), turn.get("token_usage"), turn.get("metrics")]
                )
        turn_direct = body.get("turn")
        if isinstance(turn_direct, dict):
            candidates.extend(
                [
                    turn_direct.get("usage"),
                    turn_direct.get("token_usage"),
                    turn_direct.get("metrics"),
                ]
            )
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        if any(
            k in cand
            for k in (
                "input_tokens",
                "output_tokens",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "cache_read_tokens",
                "cache_read_input_tokens",
                "cached_tokens",
                "cached_input_tokens",
            )
        ):
            return cand
    return None


def _normalize_usage(raw: dict[str, Any]) -> dict[str, int]:
    inp = _nonneg_int(raw.get("input_tokens"))
    if inp is None:
        inp = _nonneg_int(raw.get("prompt_tokens")) or 0
    out = _nonneg_int(raw.get("output_tokens"))
    if out is None:
        out = _nonneg_int(raw.get("completion_tokens")) or 0
    cache_read = _nonneg_int(raw.get("cache_read_tokens"))
    if cache_read is None:
        cache_read = _nonneg_int(raw.get("cache_read_input_tokens"))
    if cache_read is None:
        cache_read = _nonneg_int(raw.get("cached_tokens"))
    if cache_read is None:
        cache_read = _nonneg_int(raw.get("cached_input_tokens"))
    if cache_read is None:
        details = raw.get("prompt_tokens_details")
        if isinstance(details, dict):
            cache_read = _nonneg_int(details.get("cached_tokens"))
    cache_read = cache_read or 0

    cache_write = _nonneg_int(raw.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = _nonneg_int(raw.get("cache_creation_input_tokens")) or 0

    explicit_total = _nonneg_int(raw.get("total_tokens"))
    if explicit_total is not None:
        total = explicit_total
    elif cache_read > inp:
        total = inp + out + cache_read + cache_write
    else:
        total = inp + out
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": total,
    }


def _extract_turn_id(event: dict[str, Any]) -> str | None:
    envelope = event.get("payload")
    if not isinstance(envelope, dict):
        return None
    if isinstance(envelope.get("turn_id"), str) and envelope["turn_id"]:
        return envelope["turn_id"]
    body = envelope.get("body")
    if isinstance(body, dict):
        for container in (body, body.get("payload"), (body.get("payload") or {}).get("turn") if isinstance(body.get("payload"), dict) else None):
            if isinstance(container, dict):
                tid = container.get("turn_id") or container.get("id")
                if isinstance(tid, str) and tid:
                    return tid
    return None


def _extract_step_duration_ms(event: dict[str, Any]) -> int | None:
    envelope = event.get("payload")
    if not isinstance(envelope, dict):
        return None
    body = envelope.get("body")
    if not isinstance(body, dict):
        return None
    for container in (body, body.get("payload")):
        if isinstance(container, dict):
            for key in ("duration_ms", "latency_ms", "elapsed_ms"):
                val = _nonneg_int(container.get(key))
                if val is not None:
                    return val
    return None


def _iter_all_events(store: Any, run_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = 0
    while True:
        page = store.read(run_id, after=cursor, limit=500)
        batch = page.get("items") or []
        items.extend(batch)
        cursor = page.get("next_cursor", cursor)
        if not page.get("has_more"):
            break
    return items


def _truncate(text: str, limit: int = 200) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def _is_tool_error(action: dict[str, Any]) -> bool:
    result = action.get("result")
    if not isinstance(result, str):
        return False
    lowered = result.strip().lower()
    return (
        lowered.startswith("error:")
        or lowered.startswith("traceback")
        or '"is_error": true' in lowered
        or '"is_error":true' in lowered
        or '"error":' in lowered
    )


def build_skill_run_telemetry(
    service: Any,
    store: Any,
    run_id: str,
    *,
    pricing_path: Path | None = None,
) -> dict[str, Any]:
    """Compute token usage, cost estimate, token curve, and ATIF-v1.7 step summary."""
    run = service.get_run(run_id)
    events = _iter_all_events(store, run_id)
    projected = project(events)

    # Collect per-step token usage, deduplicating multiple events for the same turn_id
    # while keeping events without turn_id as distinct steps.
    usage_entries: list[dict[str, Any]] = []
    by_turn_index: dict[str, int] = {}
    turn_usage: dict[str, dict[str, int]] = {}
    prev_ts: datetime | None = None

    for event in events:
        raw_usage = _extract_usage_dict(event)
        if raw_usage is None:
            continue
        norm = _normalize_usage(raw_usage)
        turn_id = _extract_turn_id(event)
        ts_str = event.get("occurred_at") or event.get("observed_at")
        ts_dt = _parse_iso(ts_str)
        step_dur = _extract_step_duration_ms(event)
        if step_dur is None and ts_dt is not None and prev_ts is not None:
            delta = int(round((ts_dt - prev_ts).total_seconds() * 1000))
            step_dur = max(0, delta)
        if ts_dt is not None:
            prev_ts = ts_dt

        entry = {
            "turn_id": turn_id,
            "label": turn_id or f"Step {len(usage_entries) + 1}",
            "timestamp": ts_str,
            "usage": norm,
            "duration_ms": step_dur,
        }
        if turn_id is not None and turn_id in by_turn_index:
            usage_entries[by_turn_index[turn_id]] = entry
        else:
            if turn_id is not None:
                by_turn_index[turn_id] = len(usage_entries)
            usage_entries.append(entry)
        if turn_id is not None:
            turn_usage[turn_id] = norm

    total_input = 0
    total_output = 0
    total_cache_read = 0
    total_cache_write = 0
    total_tokens = 0
    cumulative = 0
    token_curve: list[dict[str, Any]] = []

    for idx, entry in enumerate(usage_entries, start=1):
        u = entry["usage"]
        total_input += u["input_tokens"]
        total_output += u["output_tokens"]
        total_cache_read += u["cache_read_tokens"]
        total_cache_write += u["cache_write_tokens"]
        total_tokens += u["total_tokens"]
        cumulative += u["total_tokens"]
        token_curve.append(
            {
                "step_index": idx,
                "label": entry["label"],
                "timestamp": entry["timestamp"],
                "input_tokens": u["input_tokens"],
                "output_tokens": u["output_tokens"],
                "cumulative_tokens": cumulative,
                "duration_ms": entry["duration_ms"],
            }
        )

    tokens_payload = {
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cache_read_tokens": total_cache_read,
        "cache_write_tokens": total_cache_write,
        "total_tokens": total_tokens,
    }

    model_id = run.get("resolved_model") or run.get("requested_model") or ""
    model_provider = run.get("resolved_provider") or run.get("requested_provider") or None
    agent_name = run.get("agent") or "blade-agent"

    estimated_cost_usd: float | None = None
    pricing_status = "no_usage"
    if total_tokens > 0:
        breakdown = compute_breakdown(
            tokens_payload,
            model_id or None,
            pricing_path=pricing_path,
            agent_name=agent_name,
        )
        if breakdown is None and model_provider and model_id and "/" not in model_id:
            breakdown = compute_breakdown(
                tokens_payload,
                f"{model_provider}/{model_id}",
                pricing_path=pricing_path,
                agent_name=agent_name,
            )
        if breakdown is not None:
            estimated_cost_usd = breakdown.total_usd
            pricing_status = "priced" if breakdown.priced else "partial"
        else:
            pricing_status = "unpriced"

    # Build ATIF-v1.7 step attribution summary from projected turns/actions,
    # falling back to raw events when turns were not emitted as turn:snapshot.
    actions_by_turn: dict[str, list[dict[str, Any]]] = {}
    for action in projected.get("actions") or []:
        actions_by_turn.setdefault(str(action["turn_id"]), []).append(action)

    atif_steps: list[dict[str, Any]] = []
    tool_calls = 0
    tool_errors = 0

    for turn in projected.get("turns") or []:
        role = str(turn.get("role") or "unknown")
        source = (
            "user"
            if role == "user"
            else "agent"
            if role == "assistant"
            else "system"
            if role == "system"
            else "tool"
            if role == "tool"
            else "agent"
        )
        turn_actions = actions_by_turn.get(str(turn["id"]), [])
        remote_tid = str(turn.get("remote_turn_id") or turn.get("id") or "")
        tu = turn_usage.get(remote_tid) or turn_usage.get(str(turn["id"])) or {}
        if turn_actions:
            for idx_a, action in enumerate(turn_actions):
                tool_calls += 1
                is_err = _is_tool_error(action)
                if is_err:
                    tool_errors += 1
                summary_text = (
                    display(action.get("result"))
                    or display(action.get("arguments"))
                    or str(turn.get("text") or "")
                )
                atif_steps.append(
                    {
                        "step_id": len(atif_steps) + 1,
                        "source": source,
                        "tool_name": action.get("name"),
                        "status": "error"
                        if is_err
                        else str(turn.get("status") or "completed"),
                        "summary": _truncate(summary_text),
                        "input_tokens": tu.get("input_tokens", 0) if idx_a == 0 else 0,
                        "output_tokens": tu.get("output_tokens", 0) if idx_a == 0 else 0,
                    }
                )
        else:
            summary_text = (
                str(turn.get("text") or "")
                or str(turn.get("reasoning_summary") or "")
                or str(turn.get("thinking") or "")
            )
            atif_steps.append(
                {
                    "step_id": len(atif_steps) + 1,
                    "source": source,
                    "tool_name": None,
                    "status": str(turn.get("status") or "completed"),
                    "summary": _truncate(summary_text),
                    "input_tokens": tu.get("input_tokens", 0),
                    "output_tokens": tu.get("output_tokens", 0),
                }
            )

    if not atif_steps and events:
        for event in events:
            etype = str(event.get("type") or "")
            envelope = event.get("payload") or {}
            body = envelope.get("body") if isinstance(envelope, dict) else None
            inner = body.get("payload") if isinstance(body, dict) and isinstance(body.get("payload"), dict) else body
            if not isinstance(inner, dict):
                continue
            raw_usage = _extract_usage_dict(event)
            norm = _normalize_usage(raw_usage) if raw_usage else {}
            if etype == "llm:response:done":
                content = display(inner.get("content"))
                tcalls = inner.get("tool_calls") if isinstance(inner.get("tool_calls"), list) else []
                if tcalls:
                    for idx_tc, tc in enumerate(tcalls):
                        if not isinstance(tc, dict):
                            continue
                        tool_calls += 1
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        tname = fn.get("name") or tc.get("name")
                        atif_steps.append(
                            {
                                "step_id": len(atif_steps) + 1,
                                "source": "agent",
                                "tool_name": str(tname) if tname else None,
                                "status": "completed",
                                "summary": _truncate(display(fn.get("arguments") or content)),
                                "input_tokens": norm.get("input_tokens", 0) if idx_tc == 0 else 0,
                                "output_tokens": norm.get("output_tokens", 0) if idx_tc == 0 else 0,
                            }
                        )
                else:
                    atif_steps.append(
                        {
                            "step_id": len(atif_steps) + 1,
                            "source": "agent",
                            "tool_name": None,
                            "status": "completed",
                            "summary": _truncate(content),
                            "input_tokens": norm.get("input_tokens", 0),
                            "output_tokens": norm.get("output_tokens", 0),
                        }
                    )
            elif etype.startswith("tool:"):
                tname = inner.get("tool_name") or inner.get("name")
                is_err = bool(inner.get("is_error") or inner.get("error") or etype.endswith(":error"))
                if etype in ("tool:call", "tool:start", "tool:use") or (tname and not etype.endswith(":result")):
                    tool_calls += 1
                if is_err:
                    tool_errors += 1
                atif_steps.append(
                    {
                        "step_id": len(atif_steps) + 1,
                        "source": "tool",
                        "tool_name": str(tname) if tname else None,
                        "status": "error" if is_err else "completed",
                        "summary": _truncate(display(inner.get("output") or inner.get("result") or inner.get("error") or inner.get("arguments"))),
                        "input_tokens": norm.get("input_tokens", 0),
                        "output_tokens": norm.get("output_tokens", 0),
                    }
                )

    # Compute overall run duration_ms
    duration_ms: int | None = None
    start_dt = _parse_iso(run.get("started_at")) or _parse_iso(run.get("created_at"))
    end_dt = _parse_iso(run.get("ended_at"))
    if start_dt is not None and end_dt is not None:
        duration_ms = max(0, int(round((end_dt - start_dt).total_seconds() * 1000)))
    elif events:
        timestamps = [
            dt
            for dt in (
                _parse_iso(ev.get("occurred_at") or ev.get("observed_at"))
                for ev in events
            )
            if dt is not None
        ]
        if len(timestamps) >= 2:
            duration_ms = max(
                0, int(round((timestamps[-1] - timestamps[0]).total_seconds() * 1000))
            )
        else:
            step_durs = [
                pt["duration_ms"]
                for pt in token_curve
                if isinstance(pt.get("duration_ms"), int)
            ]
            if step_durs:
                duration_ms = sum(step_durs)

    return {
        "run_id": str(run["id"]),
        "status": str(run["run_status"]),
        "agent": str(agent_name),
        "model": {
            "model_id": str(model_id),
            "model_provider": str(model_provider) if model_provider else None,
        },
        "snapshot_id": str(run["skill_version_id"]),
        "tokens": tokens_payload,
        "estimated_cost_usd": estimated_cost_usd,
        "pricing_status": pricing_status,
        "token_curve": token_curve,
        "atif_summary": {
            "schema_version": "ATIF-v1.7",
            "step_count": len(atif_steps),
            "tool_calls": tool_calls,
            "tool_errors": tool_errors,
            "final_status": str(run["run_status"]),
            "steps": atif_steps,
        },
        "duration_ms": duration_ms,
    }
