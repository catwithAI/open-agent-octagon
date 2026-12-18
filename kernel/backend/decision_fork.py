"""Decision Fork Diff engine & read-only API for multi-attempt run comparison.

Reads canonical ATIF trajectories (with graceful fallback to raw event logs),
persisted attribution artifacts, and pairwise/listwise comparison records to
identify the first decision fork between every pair of attempts in a run and
surface clickable attribution evidence anchors.

Strictly read-only: safe in ``display_only`` deployments and never mutates
authoritative scores, attempts, or on-disk artifacts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime
from itertools import combinations
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request

from . import runtime_state
from .atif_evidence import atif_path
from .attribution_client import read_attributions
from .db import _open_sync, resolve_db_path

logger = logging.getLogger(__name__)

MAX_SUMMARY_LEN = 160
DEFAULT_MAX_ALIGNED_STEPS = 200

_PRIMARY_ARG_KEYS = (
    "path",
    "file_path",
    "filepath",
    "target",
    "url",
    "uri",
    "command",
    "cmd",
    "query",
    "pattern",
    "name",
    "skill",
    "tool",
    "id",
    "key",
)

_STEP_REF_RE = re.compile(r"\bstep[\s#_:-]*(\d+)\b", re.IGNORECASE)
_BLADE_SKILL_RUN_RE = re.compile(
    r'blade\s+skill\s+run\s+"?([^"\s]+)"?\s+(\w+)(?:\s+--args\s+\'([\s\S]*?)\')?'
)


def _truncate(text: str, limit: int = MAX_SUMMARY_LEN) -> str:
    cleaned = " ".join(str(text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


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
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN check
        return None
    return v


def _parse_iso_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _flatten_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
                elif item.get("type") == "image":
                    parts.append("[image]")
        return " ".join(p for p in parts if p)
    if isinstance(content, dict):
        for key in ("text", "content", "message", "output", "error"):
            if isinstance(content.get(key), str):
                return content[key]
        try:
            return json.dumps(content, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(content)
    return str(content)


def _normalize_tool_name(name: str, arguments: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    raw_name = str(name or "").strip() or "tool"
    args = dict(arguments) if isinstance(arguments, dict) else {}
    # Unwrap blade `blade skill run <skill> <tool>` inside Bash calls so cross-agent alignment works.
    if raw_name.lower() in {"bash", "shell", "command_execution"}:
        cmd = args.get("command") or args.get("cmd")
        if isinstance(cmd, str):
            m = _BLADE_SKILL_RUN_RE.search(cmd)
            if m:
                skill_tool = m.group(2)
                parsed_args = args
                if m.group(3):
                    try:
                        decoded = json.loads(m.group(3))
                        if isinstance(decoded, dict):
                            parsed_args = decoded
                    except json.JSONDecodeError:
                        pass
                return skill_tool, parsed_args
    # Strip MCP server prefix (`server__tool` -> `tool`) for deterministic cross-agent signatures.
    if "__" in raw_name:
        tail = raw_name.split("__")[-1].strip()
        if tail:
            raw_name = tail
    return raw_name, args


def _primary_arg_token(args: dict[str, Any]) -> str:
    if not isinstance(args, dict) or not args:
        return ""
    for key in _PRIMARY_ARG_KEYS:
        val = args.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, str):
            norm = " ".join(val.strip().split())
            if key in {"command", "cmd"}:
                # First executable token gives a stable, comparable signature without noisy flags/paths
                first = norm.split(" ")[0] if norm else ""
                return f"{key}={first[:48]}" if first else key
            return f"{key}={norm[:64]}"
        if isinstance(val, (int, float, bool)):
            return f"{key}={val}"
    # Deterministic fallback: first sorted non-internal key
    for key in sorted(args.keys()):
        if key in {"session_dir"}:
            continue
        val = args[key]
        if val is not None and val != "":
            return str(key)
    return ""


def _build_tool_signature(tool_name: str, args: dict[str, Any]) -> str:
    norm_name = tool_name.strip().lower() or "tool"
    primary = _primary_arg_token(args)
    if primary:
        return f"tool:{norm_name}:{primary}"
    return f"tool:{norm_name}"


def _format_tool_summary(tool_name: str, args: dict[str, Any], message: str = "") -> str:
    arg_parts: list[str] = []
    if isinstance(args, dict):
        preferred = [k for k in _PRIMARY_ARG_KEYS if k in args and args[k] not in (None, "")]
        others = [
            k
            for k in sorted(args.keys())
            if k not in preferred and k != "session_dir" and args[k] not in (None, "")
        ]
        for k in (preferred + others)[:2]:
            v = args[k]
            v_str = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            if len(v_str) > 60:
                v_str = v_str[:57] + "..."
            arg_parts.append(f"{k}={v_str}")
    base = f"{tool_name}({', '.join(arg_parts)})" if arg_parts else tool_name
    if message:
        return _truncate(f"{base} — {message}")
    return _truncate(base)


def _observation_status(obs_result: dict[str, Any] | None) -> str:
    if not isinstance(obs_result, dict):
        return "unknown"
    extra = obs_result.get("extra") if isinstance(obs_result.get("extra"), dict) else {}
    if obs_result.get("is_error") is True or extra.get("is_error") is True:
        return "error"
    if obs_result.get("error") or extra.get("error"):
        return "error"
    exit_code = _as_int(extra.get("exit_code") if "exit_code" in extra else obs_result.get("exit_code"))
    if exit_code is not None and exit_code != 0:
        return "error"
    content_text = _flatten_content(obs_result.get("content"))
    if content_text.startswith("{") and content_text.endswith("}"):
        try:
            parsed = json.loads(content_text)
            if isinstance(parsed, dict):
                if parsed.get("is_error") is True or parsed.get("ok") is False:
                    return "error"
                ec = _as_int(parsed.get("exit_code"))
                if ec is not None and ec != 0:
                    return "error"
        except json.JSONDecodeError:
            pass
    return "ok"


def _make_step(
    *,
    step_index: int,
    step_id: str,
    action_kind: str,
    tool_name: str | None,
    action_signature: str,
    summary: str,
    status: str = "unknown",
    duration_ms: int | None = None,
    cost_usd: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> dict[str, Any]:
    return {
        "step_index": step_index,
        "step_id": step_id,
        "action_kind": action_kind,
        "tool_name": tool_name,
        "action_signature": action_signature,
        "summary": _truncate(summary),
        "status": status if status in {"ok", "error", "unknown"} else "unknown",
        "duration_ms": duration_ms,
        "cost_usd": cost_usd,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


def _extract_atif_steps(trajectory: dict[str, Any]) -> list[dict[str, Any]]:
    raw_steps = trajectory.get("steps")
    if not isinstance(raw_steps, list):
        return []

    parsed_ts = [_parse_iso_ts(s.get("timestamp")) if isinstance(s, dict) else None for s in raw_steps]
    normalized: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or "").lower()
        if source and source != "agent":
            # User / system prompts are inputs, not agent decisions.
            continue

        raw_step_id = raw.get("step_id")
        base_step_id = (
            str(raw_step_id)
            if isinstance(raw_step_id, str) and raw_step_id.strip()
            else (f"step_{raw_step_id}" if isinstance(raw_step_id, int) else "")
        )

        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        metrics_extra = metrics.get("extra") if isinstance(metrics.get("extra"), dict) else {}
        step_extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}

        cost_usd = _as_float(metrics.get("cost_usd"))
        input_tokens = _as_int(metrics.get("prompt_tokens") if "prompt_tokens" in metrics else metrics.get("input_tokens"))
        output_tokens = _as_int(metrics.get("completion_tokens") if "completion_tokens" in metrics else metrics.get("output_tokens"))
        duration_ms = _as_int(
            step_extra.get("duration_ms")
            if "duration_ms" in step_extra
            else metrics_extra.get("duration_ms")
        )
        if duration_ms is None and idx > 0 and parsed_ts[idx] and parsed_ts[idx - 1]:
            delta = int((parsed_ts[idx] - parsed_ts[idx - 1]).total_seconds() * 1000)
            if delta >= 0:
                duration_ms = delta

        # Map observation results by source_call_id
        obs = raw.get("observation") if isinstance(raw.get("observation"), dict) else {}
        obs_results = obs.get("results") if isinstance(obs.get("results"), list) else []
        obs_by_call: dict[str, dict[str, Any]] = {}
        fallback_obs: dict[str, Any] | None = None
        for res in obs_results:
            if not isinstance(res, dict):
                continue
            scid = res.get("source_call_id")
            if isinstance(scid, str) and scid:
                obs_by_call[scid] = res
            elif fallback_obs is None:
                fallback_obs = res

        msg_text = _flatten_content(raw.get("message")).strip()
        reasoning_text = str(raw.get("reasoning_content") or "").strip()
        tool_calls = raw.get("tool_calls") if isinstance(raw.get("tool_calls"), list) else []

        if tool_calls:
            for tc_i, tc in enumerate(tool_calls):
                if not isinstance(tc, dict):
                    continue
                step_index = len(normalized) + 1
                fn_name = str(tc.get("function_name") or tc.get("name") or "tool")
                raw_args = tc.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        raw_args = {"raw": raw_args}
                tool_name, args = _normalize_tool_name(fn_name, raw_args if isinstance(raw_args, dict) else {})
                call_id = str(tc.get("tool_call_id") or tc.get("id") or "")
                matched_obs = obs_by_call.get(call_id) or (fallback_obs if tc_i == 0 else None)
                status = _observation_status(matched_obs)
                if status == "unknown" and step_extra.get("is_error") is True:
                    status = "error"
                step_id = (
                    (f"{base_step_id}" if len(tool_calls) == 1 else f"{base_step_id}_{tc_i + 1}")
                    if base_step_id
                    else f"step_{step_index}"
                )
                normalized.append(
                    _make_step(
                        step_index=step_index,
                        step_id=step_id,
                        action_kind="error" if status == "error" else "tool_call",
                        tool_name=tool_name,
                        action_signature=_build_tool_signature(tool_name, args),
                        summary=_format_tool_summary(tool_name, args, msg_text if tc_i == 0 else ""),
                        status=status,
                        duration_ms=duration_ms if tc_i == 0 else None,
                        cost_usd=cost_usd if tc_i == 0 else None,
                        input_tokens=input_tokens if tc_i == 0 else None,
                        output_tokens=output_tokens if tc_i == 0 else None,
                    )
                )
        elif msg_text:
            step_index = len(normalized) + 1
            status = "error" if step_extra.get("is_error") is True else "ok"
            action_kind = "error" if status == "error" else "message"
            step_id = base_step_id or f"step_{step_index}"
            normalized.append(
                _make_step(
                    step_index=step_index,
                    step_id=step_id,
                    action_kind=action_kind,
                    tool_name=None,
                    action_signature=f"message:{action_kind}",
                    summary=msg_text,
                    status=status,
                    duration_ms=duration_ms,
                    cost_usd=cost_usd,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )
        elif reasoning_text:
            step_index = len(normalized) + 1
            step_id = base_step_id or f"step_{step_index}"
            normalized.append(
                _make_step(
                    step_index=step_index,
                    step_id=step_id,
                    action_kind="thought",
                    tool_name=None,
                    action_signature="thought:reasoning",
                    summary=reasoning_text,
                    status="ok",
                    duration_ms=duration_ms,
                    cost_usd=cost_usd,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )

    return normalized


def _extract_events_jsonl_steps(path: Path) -> list[dict[str, Any]]:
    """Fallback parser for raw events.jsonl / conversation_trace.jsonl files."""
    if not path.is_file():
        return []
    steps: list[dict[str, Any]] = []
    # Track pending tool_call indices by call_id so subsequent tool_result events can update status.
    pending_by_call_id: dict[str, int] = {}

    def _add_tool(
        name: str,
        args: Any,
        *,
        call_id: str = "",
        status: str = "unknown",
        duration_ms: int | None = None,
        cost_usd: float | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        step_id: str | None = None,
    ) -> None:
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"raw": args}
        tool_name, norm_args = _normalize_tool_name(name, args if isinstance(args, dict) else {})
        idx = len(steps) + 1
        sid = step_id or f"step_{idx}"
        steps.append(
            _make_step(
                step_index=idx,
                step_id=sid,
                action_kind="error" if status == "error" else "tool_call",
                tool_name=tool_name,
                action_signature=_build_tool_signature(tool_name, norm_args),
                summary=_format_tool_summary(tool_name, norm_args),
                status=status,
                duration_ms=duration_ms,
                cost_usd=cost_usd,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        )
        if call_id:
            pending_by_call_id[call_id] = len(steps) - 1

    def _mark_result(call_id: str, is_error: bool) -> None:
        if call_id and call_id in pending_by_call_id:
            pos = pending_by_call_id[call_id]
            steps[pos]["status"] = "error" if is_error else "ok"
            if is_error:
                steps[pos]["action_kind"] = "error"

    def _add_message(kind: str, text: str, *, status: str = "ok") -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        idx = len(steps) + 1
        steps.append(
            _make_step(
                step_index=idx,
                step_id=f"step_{idx}",
                action_kind=kind,
                tool_name=None,
                action_signature=f"{kind}:agent",
                summary=cleaned,
                status=status,
            )
        )

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue

        ev_type = str(ev.get("type") or "")
        kind = str(ev.get("kind") or "")
        role = ev.get("role")

        # 1) Generic / simple tool_call event (used by synthetic traces & simple adapters)
        if ev_type in {"tool_call", "tool_use"} or ("tool_name" in ev and ev_type not in {"tool_result", "tool/result"}):
            status = "error" if ev.get("is_error") else ("ok" if "result" in ev or ev.get("status") == "ok" else "unknown")
            _add_tool(
                str(ev.get("tool_name") or ev.get("name") or "tool"),
                ev.get("arguments") or ev.get("input") or {},
                call_id=str(ev.get("tool_call_id") or ev.get("id") or ""),
                status=status,
                duration_ms=_as_int(ev.get("duration_ms")),
                cost_usd=_as_float(ev.get("cost_usd")),
                input_tokens=_as_int(ev.get("input_tokens")),
                output_tokens=_as_int(ev.get("output_tokens")),
                step_id=str(ev["step_id"]) if ev.get("step_id") else None,
            )
            continue

        if ev_type in {"tool_result"}:
            _mark_result(str(ev.get("tool_call_id") or ev.get("tool_use_id") or ""), bool(ev.get("is_error")))
            continue

        # 2) OpenCode / mimo-code `part` events
        if isinstance(ev.get("part"), dict):
            part = ev["part"]
            pt = part.get("type")
            if pt == "tool":
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                st_raw = str(state.get("status") or "")
                status = "error" if st_raw == "error" else ("ok" if st_raw == "completed" else "unknown")
                _add_tool(
                    str(part.get("tool") or "tool"),
                    state.get("input") or {},
                    call_id=str(part.get("callID") or ""),
                    status=status,
                )
            elif pt == "text":
                _add_message("message", str(part.get("text") or ""))
            continue

        # 3) DSH slash-namespaced events
        if "/" in ev_type:
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            if ev_type == "tool/call":
                _add_tool(str(data.get("name") or "tool"), data.get("arguments") or {}, call_id=str(data.get("callId") or ""))
            elif ev_type == "tool/result":
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                content = msg.get("content") if isinstance(msg.get("content"), list) else []
                first = content[0] if content and isinstance(content[0], dict) else {}
                has_err = bool(first.get("isError")) or data.get("error") is not None
                _mark_result(str(first.get("toolCallId") or ""), has_err)
            elif ev_type == "assistant/message":
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                text = _flatten_content(msg.get("content"))
                if text.strip():
                    _add_message("message", text)
            continue

        # 4) Codex `item.completed`
        if ev_type == "item.completed" and isinstance(ev.get("item"), dict):
            item = ev["item"]
            it = item.get("type")
            if it == "mcp_tool_call":
                name = f"{item.get('server') or ''}__{item.get('tool') or 'tool'}"
                res = item.get("result") if isinstance(item.get("result"), dict) else None
                status = ("error" if res.get("isError") else "ok") if res else "unknown"
                _add_tool(name, item.get("arguments") or {}, call_id=str(item.get("id") or ""), status=status)
            elif it == "command_execution":
                cmd = str(item.get("command") or "")
                ec = _as_int(item.get("exit_code"))
                status = "error" if (ec is not None and ec != 0) else ("ok" if ec == 0 else "unknown")
                _add_tool("bash", {"command": cmd}, call_id=str(item.get("id") or ""), status=status)
            elif it == "agent_message":
                _add_message("message", str(item.get("text") or ""))
            continue

        # 5) Claude Code `assistant` / `user` content blocks
        if ev_type in {"assistant", "user"} and isinstance(ev.get("message"), dict):
            content = ev["message"].get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    bt = block.get("type")
                    if bt == "tool_use":
                        _add_tool(
                            str(block.get("name") or block.get("tool_name") or "tool"),
                            block.get("input") or {},
                            call_id=str(block.get("id") or block.get("tool_call_id") or ""),
                        )
                    elif bt == "tool_result":
                        _mark_result(str(block.get("tool_use_id") or block.get("tool_call_id") or ""), bool(block.get("is_error")))
                    elif bt == "text" and ev_type == "assistant":
                        _add_message("message", str(block.get("text") or ""))
            continue

        # 6) Blade `turn:*` events
        if kind.startswith("turn:") and isinstance(ev.get("raw"), dict):
            raw = ev["raw"]
            msg = raw.get("message") if isinstance(raw.get("message"), dict) else None
            if msg and msg.get("role") == "assistant":
                m_blocks = msg.get("_blocks") if isinstance(msg.get("_blocks"), list) else []
                if m_blocks:
                    for b in m_blocks:
                        if not isinstance(b, dict):
                            continue
                        bt = b.get("type")
                        if bt in {"tool_call", "tool_use"}:
                            _add_tool(str(b.get("name") or "tool"), b.get("arguments") or b.get("input") or {}, call_id=str(b.get("id") or ""))
                        elif bt == "text":
                            _add_message("message", str(b.get("text") or b.get("content") or ""))
                else:
                    for tc in msg.get("tool_calls") or []:
                        if isinstance(tc, dict):
                            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                            _add_tool(str(fn.get("name") or "tool"), fn.get("arguments") or {}, call_id=str(tc.get("id") or ""))
                    if isinstance(msg.get("content"), str) and msg["content"].strip():
                        _add_message("message", msg["content"])
            elif msg and msg.get("role") == "tool":
                _mark_result(str(msg.get("tool_call_id") or ""), bool(msg.get("is_error")))
            continue

        # 7) Kimi / OpenAI role-based top-level messages
        if isinstance(role, str):
            if role == "assistant":
                for tc in ev.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        _add_tool(str(fn.get("name") or "tool"), fn.get("arguments") or {}, call_id=str(tc.get("id") or ""))
                if isinstance(ev.get("content"), str) and ev["content"].strip() and not ev.get("tool_calls"):
                    _add_message("message", ev["content"])
            elif role == "tool":
                _mark_result(str(ev.get("tool_call_id") or ""), bool(ev.get("is_error")))
            continue

        # 8) Generic assistant message event
        if ev_type in {"message", "assistant_message", "error"}:
            text = _flatten_content(ev.get("content") or ev.get("message") or ev.get("text"))
            if text:
                _add_message("error" if ev_type == "error" else "message", text, status="error" if ev_type == "error" else "ok")

    return steps


def load_attempt_steps(data_path: Path, attempt_id: str) -> list[dict[str, Any]]:
    """Load normalized canonical steps for an attempt (ATIF first, then JSONL fallback)."""
    data_path = Path(data_path)
    attempt_dir = data_path / "attempts" / attempt_id

    # 1) Canonical ATIF trajectory (`data/attempts/<aid>/atif/trajectory.json` or `trajectory.json`)
    for candidate in (atif_path(data_path, attempt_id), attempt_dir / "trajectory.json"):
        if candidate.is_file():
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = None
            if isinstance(payload, dict):
                steps = _extract_atif_steps(payload)
                if steps:
                    return steps

    # 2) Fallback to raw event logs (strictly read-only)
    for rel in ("events.jsonl", "conversation_trace.jsonl", "blade_events.jsonl", "trace.jsonl"):
        candidate = attempt_dir / rel
        if candidate.is_file():
            steps = _extract_events_jsonl_steps(candidate)
            if steps:
                return steps

    return []


def _resolve_step_index(
    raw_step_index: Any,
    raw_step_id: Any,
    text_fallback: str,
    step_id_to_index: dict[str, int],
) -> tuple[int | None, str | None]:
    step_index = _as_int(raw_step_index)
    step_id = str(raw_step_id).strip() if raw_step_id is not None and str(raw_step_id).strip() else None

    if step_index is None and step_id:
        if step_id in step_id_to_index:
            step_index = step_id_to_index[step_id]
        elif f"step_{step_id}" in step_id_to_index:
            step_index = step_id_to_index[f"step_{step_id}"]
        else:
            m = _STEP_REF_RE.search(step_id)
            if m:
                step_index = _as_int(m.group(1))
            elif step_id.isdigit():
                step_index = int(step_id)

    if step_index is None and text_fallback:
        m = _STEP_REF_RE.search(text_fallback)
        if m:
            step_index = _as_int(m.group(1))

    if step_index is not None and step_index < 1:
        step_index = None
    if step_id is None and step_index is not None:
        step_id = f"step_{step_index}"
    return step_index, step_id


def _normalize_evidence_items(
    raw_items: Any,
    *,
    attempt_id: str,
    default_reason: str,
    step_id_to_index: dict[str, int],
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict):
            quote = str(
                item.get("quote")
                or item.get("excerpt")
                or item.get("snippet")
                or item.get("text")
                or item.get("content")
                or ""
            ).strip()
            reason = str(item.get("reason") or item.get("detail") or item.get("explanation") or default_reason).strip()
            step_index, step_id = _resolve_step_index(
                item.get("step_index") if "step_index" in item else item.get("step"),
                item.get("step_id"),
                f"{quote} {reason}",
                step_id_to_index,
            )
            anchor = f"fork-step-{attempt_id}-{step_index}" if step_index is not None else ""
            out.append(
                {
                    "step_index": step_index,
                    "step_id": step_id,
                    "quote": _truncate(quote, 240),
                    "reason": _truncate(reason, 240),
                    "target_anchor": anchor,
                }
            )
        elif isinstance(item, str) and item.strip():
            step_index, step_id = _resolve_step_index(None, None, item, step_id_to_index)
            anchor = f"fork-step-{attempt_id}-{step_index}" if step_index is not None else ""
            out.append(
                {
                    "step_index": step_index,
                    "step_id": step_id,
                    "quote": _truncate(item.strip(), 240),
                    "reason": _truncate(default_reason, 240),
                    "target_anchor": anchor,
                }
            )
    return out


def load_attempt_attribution(
    data_path: Path,
    attempt_id: str,
    *,
    steps: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Read persisted attribution files and normalize root causes + deep-link evidence."""
    records = read_attributions(Path(data_path), attempt_id)
    if not records:
        return []

    step_id_to_index: dict[str, int] = {}
    for s in steps or []:
        sid = str(s.get("step_id") or "")
        sidx = _as_int(s.get("step_index"))
        if sid and sidx is not None:
            step_id_to_index[sid] = sidx
            step_id_to_index[str(sidx)] = sidx

    findings: list[dict[str, Any]] = []
    for record in records:
        dimension = str(record.get("dimension") or "").strip() or None
        score_value = _as_int(record.get("score_value"))
        attr = record.get("attribution") if isinstance(record.get("attribution"), dict) else record
        phenomenon = str(attr.get("phenomenon") or attr.get("summary") or "").strip()
        top_evidence = _normalize_evidence_items(
            attr.get("evidence") or attr.get("evidence_refs") or [],
            attempt_id=attempt_id,
            default_reason=phenomenon,
            step_id_to_index=step_id_to_index,
        )

        root_causes = attr.get("root_causes")
        if isinstance(root_causes, list) and root_causes:
            for rc in root_causes:
                if not isinstance(rc, dict):
                    continue
                rc_desc = str(rc.get("description") or rc.get("root_cause") or rc.get("summary") or phenomenon).strip()
                category = str(rc.get("category") or attr.get("category") or "uncategorized")
                severity = str(rc.get("severity") or rc.get("confidence") or attr.get("severity") or "medium").lower()
                rc_ev = _normalize_evidence_items(
                    rc.get("evidence") or rc.get("evidence_refs") or [],
                    attempt_id=attempt_id,
                    default_reason=rc_desc or phenomenon,
                    step_id_to_index=step_id_to_index,
                )
                # Direct step reference on the root_cause object itself
                if not rc_ev and (rc.get("step_index") is not None or rc.get("step_id") is not None):
                    sidx, sid = _resolve_step_index(rc.get("step_index"), rc.get("step_id"), rc_desc, step_id_to_index)
                    if sidx is not None:
                        rc_ev = [
                            {
                                "step_index": sidx,
                                "step_id": sid,
                                "quote": _truncate(str(rc.get("quote") or rc_desc), 240),
                                "reason": _truncate(rc_desc, 240),
                                "target_anchor": f"fork-step-{attempt_id}-{sidx}",
                            }
                        ]
                combined_ev = rc_ev if rc_ev else list(top_evidence)
                if not combined_ev and rc_desc:
                    sidx, sid = _resolve_step_index(None, None, f"{phenomenon} {rc_desc}", step_id_to_index)
                    if sidx is not None:
                        combined_ev = [
                            {
                                "step_index": sidx,
                                "step_id": sid,
                                "quote": _truncate(rc_desc, 240),
                                "reason": _truncate(phenomenon or rc_desc, 240),
                                "target_anchor": f"fork-step-{attempt_id}-{sidx}",
                            }
                        ]
                findings.append(
                    {
                        "dimension": dimension,
                        "score_value": score_value,
                        "root_cause": _truncate(rc_desc or phenomenon or "Unspecified root cause", 240),
                        "category": category,
                        "severity": severity,
                        "summary": _truncate(phenomenon or rc_desc, 240),
                        "evidence": combined_ev,
                    }
                )
        else:
            rc_text = str(attr.get("root_cause") or phenomenon or "").strip()
            if rc_text or top_evidence:
                findings.append(
                    {
                        "dimension": dimension,
                        "score_value": score_value,
                        "root_cause": _truncate(rc_text or "Unspecified root cause", 240),
                        "category": str(attr.get("category") or "uncategorized"),
                        "severity": str(attr.get("severity") or attr.get("confidence") or "medium").lower(),
                        "summary": _truncate(phenomenon or rc_text, 240),
                        "evidence": top_evidence,
                    }
                )

    return findings


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def load_run_pairwise(db_path: Path, run_id: str) -> dict[str, Any]:
    """Load pairwise comparison outcomes for a run from SQLite.

    Supports Octagon's canonical ``run_comparison_jobs`` table as well as any
    explicit ``comparisons`` table if present.
    """
    db_path = Path(db_path)
    wins_by_attempt: dict[str, int] = {}
    pair_verdicts: dict[tuple[str, str], dict[str, Any]] = {}
    dimension_verdicts: list[dict[str, Any]] = []

    if not db_path.is_file():
        return {
            "wins_by_attempt": wins_by_attempt,
            "pair_verdicts": pair_verdicts,
            "dimension_verdicts": dimension_verdicts,
        }

    with _open_sync(db_path) as conn:
        conn.row_factory = sqlite3.Row

        # 1) Canonical `run_comparison_jobs` table (see backend/comparison_scorer.py)
        if _table_exists(conn, "run_comparison_jobs"):
            rows = conn.execute(
                "SELECT dimension, method, conversion, candidate_ids_json, status, result_json "
                "FROM run_comparison_jobs WHERE run_id=? AND status='completed' ORDER BY dimension",
                (run_id,),
            ).fetchall()
            pair_accum: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for row in rows:
                try:
                    result = json.loads(row["result_json"] or "{}")
                except json.JSONDecodeError:
                    result = {}
                try:
                    cands = json.loads(row["candidate_ids_json"] or "[]")
                except json.JSONDecodeError:
                    cands = []
                if not isinstance(result, dict):
                    continue
                scored_ids = [
                    str(aid)
                    for aid in (cands or list(result.keys()))
                    if aid in result and _as_float(result.get(aid)) is not None
                ]
                dim = str(row["dimension"])
                method = str(row["method"] or "pairwise")
                for a_id, b_id in combinations(scored_ids, 2):
                    sa = _as_float(result.get(a_id))
                    sb = _as_float(result.get(b_id))
                    if sa is None or sb is None:
                        continue
                    margin = abs(sa - sb)
                    if sa > sb:
                        winner: str | None = a_id
                        loser: str | None = b_id
                        wins_by_attempt[a_id] = wins_by_attempt.get(a_id, 0) + 1
                    elif sb > sa:
                        winner = b_id
                        loser = a_id
                        wins_by_attempt[b_id] = wins_by_attempt.get(b_id, 0) + 1
                    else:
                        winner = None
                        loser = None
                    entry = {
                        "dimension": dim,
                        "method": method,
                        "attempt_a_id": a_id,
                        "attempt_b_id": b_id,
                        "winner_attempt_id": winner,
                        "loser_attempt_id": loser,
                        "score_a": sa,
                        "score_b": sb,
                        "margin": round(margin, 2),
                        "rationale": (
                            f"{dim}: {winner} won ({sa:g} vs {sb:g})"
                            if winner
                            else f"{dim}: tie ({sa:g} vs {sb:g})"
                        ),
                    }
                    dimension_verdicts.append(entry)
                    key = tuple(sorted((a_id, b_id)))
                    pair_accum.setdefault(key, []).append(entry)

            for key, entries in pair_accum.items():
                a_id, b_id = key
                a_wins = sum(1 for e in entries if e["winner_attempt_id"] == a_id)
                b_wins = sum(1 for e in entries if e["winner_attempt_id"] == b_id)
                ties = sum(1 for e in entries if e["winner_attempt_id"] is None)
                if a_wins > b_wins:
                    winner = a_id
                    margin_val: float | None = float(a_wins - b_wins)
                elif b_wins > a_wins:
                    winner = b_id
                    margin_val = float(b_wins - a_wins)
                else:
                    # Tie-break by cumulative score margin if 1 dimension or equal wins
                    avg_delta = sum(
                        (e["score_a"] - e["score_b"]) if e["attempt_a_id"] == a_id else (e["score_b"] - e["score_a"])
                        for e in entries
                    )
                    if avg_delta > 0:
                        winner = a_id
                        margin_val = round(abs(avg_delta), 2)
                    elif avg_delta < 0:
                        winner = b_id
                        margin_val = round(abs(avg_delta), 2)
                    else:
                        winner = None
                        margin_val = 0.0
                if len(entries) == 1:
                    summary = entries[0]["rationale"]
                    margin_val = entries[0]["margin"]
                else:
                    summary = f"{a_wins}-{b_wins}" + (f"-{ties} tie" if ties else "") + f" across {len(entries)} comparison dims"
                pair_verdicts[key] = {
                    "winner_attempt_id": winner,
                    "summary": summary,
                    "margin": margin_val,
                    "dimension_verdicts": entries,
                }

        # 2) Optional explicit `comparisons` table (if present in DB)
        if _table_exists(conn, "comparisons"):
            cols = _table_columns(conn, "comparisons")
            if {"run_id", "attempt_a_id", "attempt_b_id"}.issubset(cols):
                select_cols = [
                    c
                    for c in (
                        "attempt_a_id",
                        "attempt_b_id",
                        "winner_attempt_id",
                        "winner",
                        "rationale",
                        "summary",
                        "margin",
                        "dimension",
                        "dimension_verdicts_json",
                    )
                    if c in cols
                ]
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM comparisons WHERE run_id=?",
                    (run_id,),
                ).fetchall()
                for row in rows:
                    rdict = dict(row)
                    a_id = str(rdict["attempt_a_id"])
                    b_id = str(rdict["attempt_b_id"])
                    winner_raw = rdict.get("winner_attempt_id") or rdict.get("winner")
                    if winner_raw == "a":
                        winner = a_id
                    elif winner_raw == "b":
                        winner = b_id
                    elif winner_raw in {None, "", "tie", "draw"}:
                        winner = None
                    else:
                        winner = str(winner_raw)
                    if winner:
                        wins_by_attempt[winner] = wins_by_attempt.get(winner, 0) + 1
                    dim_verdicts_parsed: list[dict[str, Any]] = []
                    if rdict.get("dimension_verdicts_json"):
                        try:
                            parsed = json.loads(rdict["dimension_verdicts_json"])
                            if isinstance(parsed, list):
                                dim_verdicts_parsed = parsed
                        except json.JSONDecodeError:
                            pass
                    key = tuple(sorted((a_id, b_id)))
                    verdict = {
                        "winner_attempt_id": winner,
                        "summary": str(rdict.get("summary") or rdict.get("rationale") or (f"{winner} won" if winner else "Tie")),
                        "margin": _as_float(rdict.get("margin")),
                        "dimension_verdicts": dim_verdicts_parsed,
                    }
                    pair_verdicts[key] = verdict
                    dimension_verdicts.append(
                        {
                            "dimension": str(rdict.get("dimension") or "overall"),
                            "attempt_a_id": a_id,
                            "attempt_b_id": b_id,
                            "winner_attempt_id": winner,
                            "rationale": verdict["summary"],
                            "margin": verdict["margin"],
                        }
                    )

    return {
        "wins_by_attempt": wins_by_attempt,
        "pair_verdicts": pair_verdicts,
        "dimension_verdicts": dimension_verdicts,
    }


def _describe_divergence(
    step_index: int,
    left: dict[str, Any] | None,
    right: dict[str, Any] | None,
) -> str:
    if left is None and right is not None:
        label = right.get("tool_name") or right.get("action_kind") or "action"
        return f"Trajectory length diverged at step {step_index}: Attempt B continued with {label}"
    if right is None and left is not None:
        label = left.get("tool_name") or left.get("action_kind") or "action"
        return f"Trajectory length diverged at step {step_index}: Attempt A continued with {label}"
    assert left is not None and right is not None
    lt = left.get("tool_name")
    rt = right.get("tool_name")
    if lt and rt:
        if lt != rt:
            return f"Tool choice diverged at step {step_index}: {lt} vs {rt}"
        return f"Tool arguments diverged at step {step_index} for {lt}: {left.get('action_signature')} vs {right.get('action_signature')}"
    lk = left.get("action_kind") or "action"
    rk = right.get("action_kind") or "action"
    left_label = lt or lk
    right_label = rt or rk
    return f"Action diverged at step {step_index}: {left_label} vs {right_label}"


def _align_pair_steps(
    steps_a: list[dict[str, Any]],
    steps_b: list[dict[str, Any]],
    *,
    max_aligned_steps: int = DEFAULT_MAX_ALIGNED_STEPS,
) -> tuple[int, int | None, str, list[dict[str, Any]], bool]:
    total_len = max(len(steps_a), len(steps_b))
    shared_prefix = 0
    first_divergence: int | None = None
    divergence_reason = "Identical action sequence"

    for i in range(total_len):
        left = steps_a[i] if i < len(steps_a) else None
        right = steps_b[i] if i < len(steps_b) else None
        if left is not None and right is not None and left["action_signature"] == right["action_signature"]:
            if first_divergence is None:
                shared_prefix += 1
        else:
            if first_divergence is None:
                first_divergence = i + 1
                divergence_reason = _describe_divergence(first_divergence, left, right)

    if total_len == 0:
        divergence_reason = "No recorded steps"

    cap = max(1, int(max_aligned_steps))
    truncated = total_len > cap
    aligned_steps: list[dict[str, Any]] = []
    for i in range(min(total_len, cap)):
        step_num = i + 1
        left = steps_a[i] if i < len(steps_a) else None
        right = steps_b[i] if i < len(steps_b) else None
        is_divergent = (
            left is None
            or right is None
            or left["action_signature"] != right["action_signature"]
            or (first_divergence is not None and step_num >= first_divergence)
        )
        aligned_steps.append(
            {
                "step_index": step_num,
                "is_divergent": is_divergent,
                "is_first_divergence": first_divergence == step_num,
                "left": left,
                "right": right,
            }
        )

    return shared_prefix, first_divergence, divergence_reason, aligned_steps, truncated


def _load_attempt_costs(conn: sqlite3.Connection, run_id: str, attempt_rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """Resolve per-attempt cost_usd (preferring settled upstream ledger over estimate)."""
    settled: dict[str, float] = {}
    if _table_exists(conn, "cost_key_ledgers"):
        for row in conn.execute(
            "SELECT scope_id, cost_usd FROM cost_key_ledgers "
            "WHERE run_id=? AND scope='attempt' AND cost_usd IS NOT NULL",
            (run_id,),
        ).fetchall():
            val = _as_float(row["cost_usd"])
            if val is not None:
                settled[str(row["scope_id"])] = val

    out: dict[str, float | None] = {}
    for row in attempt_rows:
        aid = str(row["id"])
        if aid in settled:
            out[aid] = settled[aid]
            continue
        cost_usd = _as_float(row.get("cost_usd"))
        if cost_usd is not None:
            out[aid] = cost_usd
            continue
        cost_est = _as_float(row.get("cost_estimate"))
        out[aid] = cost_est
    return out


def compute_decision_forks(
    db_path: Path,
    data_path: Path,
    run_id: str,
    *,
    max_aligned_steps: int = DEFAULT_MAX_ALIGNED_STEPS,
) -> dict[str, Any] | None:
    """Compute decision fork diffs, deltas, pairwise verdicts, and attribution evidence for a run.

    Returns ``None`` if ``run_id`` does not exist in DB.
    """
    db_path = Path(db_path)
    data_path = Path(data_path)
    if not db_path.is_file():
        return None

    with _open_sync(db_path) as conn:
        conn.row_factory = sqlite3.Row
        run_row = conn.execute(
            "SELECT id, task_id, env_name, status, compare_mode FROM runs WHERE id=?",
            (run_id,),
        ).fetchone()
        if run_row is None:
            return None

        attempt_cols = _table_columns(conn, "attempts")
        base_cols = [
            "id",
            "agent_name",
            "model",
            "status",
            "score_total",
            "duration_ms",
            "cost_estimate",
            "created_at",
        ]
        if "cost_usd" in attempt_cols:
            base_cols.append("cost_usd")
        rows = conn.execute(
            f"SELECT {', '.join(base_cols)} FROM attempts WHERE run_id=? ORDER BY created_at, id",
            (run_id,),
        ).fetchall()
        attempt_rows = [dict(r) for r in rows]
        costs_by_attempt = _load_attempt_costs(conn, run_id, attempt_rows)

        # Fallback mean score from `scores` table if score_total is NULL
        scores_by_attempt: dict[str, list[dict[str, Any]]] = {}
        if attempt_rows and _table_exists(conn, "scores"):
            placeholders = ",".join("?" for _ in attempt_rows)
            aids = [str(r["id"]) for r in attempt_rows]
            for srow in conn.execute(
                f"SELECT attempt_id, dimension, value, detail FROM scores WHERE attempt_id IN ({placeholders})",
                aids,
            ).fetchall():
                scores_by_attempt.setdefault(str(srow["attempt_id"]), []).append(dict(srow))

    pairwise = load_run_pairwise(db_path, run_id)
    wins_by_attempt: dict[str, int] = pairwise["wins_by_attempt"]
    pair_verdicts: dict[tuple[str, str], dict[str, Any]] = pairwise["pair_verdicts"]

    steps_by_attempt: dict[str, list[dict[str, Any]]] = {}
    attempts_summary: list[dict[str, Any]] = []

    for row in attempt_rows:
        aid = str(row["id"])
        steps = load_attempt_steps(data_path, aid)
        steps_by_attempt[aid] = steps
        attribution = load_attempt_attribution(data_path, aid, steps=steps)

        cost_usd = costs_by_attempt.get(aid)
        if cost_usd is None:
            step_costs = [s["cost_usd"] for s in steps if isinstance(s.get("cost_usd"), (int, float))]
            if step_costs:
                cost_usd = round(sum(step_costs), 6)

        score = _as_float(row.get("score_total"))
        duration_ms = _as_int(row.get("duration_ms"))

        attempts_summary.append(
            {
                "attempt_id": aid,
                "agent": str(row.get("agent_name") or ""),
                "model": row.get("model"),
                "status": str(row.get("status") or ""),
                "score": score,
                "duration_ms": duration_ms,
                "cost_usd": cost_usd,
                "step_count": len(steps),
                "attribution": attribution,
                "pairwise_wins": int(wins_by_attempt.get(aid, 0)),
            }
        )

    attempt_map = {a["attempt_id"]: a for a in attempts_summary}
    pairs: list[dict[str, Any]] = []

    for att_a, att_b in combinations(attempts_summary, 2):
        aid_a = att_a["attempt_id"]
        aid_b = att_b["attempt_id"]
        shared_prefix, first_div, div_reason, aligned, truncated = _align_pair_steps(
            steps_by_attempt[aid_a],
            steps_by_attempt[aid_b],
            max_aligned_steps=max_aligned_steps,
        )

        cost_a = attempt_map[aid_a]["cost_usd"]
        cost_b = attempt_map[aid_b]["cost_usd"]
        cost_delta = round(cost_b - cost_a, 6) if (cost_a is not None and cost_b is not None) else None

        dur_a = attempt_map[aid_a]["duration_ms"]
        dur_b = attempt_map[aid_b]["duration_ms"]
        dur_delta = (dur_b - dur_a) if (dur_a is not None and dur_b is not None) else None

        score_a = attempt_map[aid_a]["score"]
        score_b = attempt_map[aid_b]["score"]
        score_delta = round(score_b - score_a, 2) if (score_a is not None and score_b is not None) else None

        verdict = pair_verdicts.get(tuple(sorted((aid_a, aid_b))))

        pairs.append(
            {
                "attempt_a_id": aid_a,
                "attempt_b_id": aid_b,
                "agent_a": att_a["agent"],
                "agent_b": att_b["agent"],
                "model_a": att_a["model"],
                "model_b": att_b["model"],
                "shared_prefix_steps": shared_prefix,
                "first_divergence_step": first_div,
                "divergence_reason": div_reason,
                "cost_delta_usd": cost_delta,
                "duration_delta_ms": dur_delta,
                "score_delta": score_delta,
                "pairwise_verdict": verdict,
                "aligned_steps": aligned,
                "truncated": truncated,
            }
        )

    return {
        "run_id": run_id,
        "env_name": run_row["env_name"],
        "task_id": run_row["task_id"],
        "status": run_row["status"],
        "attempts": attempts_summary,
        "pairs": pairs,
    }


def _resolve_paths(request: Request, explicit_data_path: Path | None, explicit_db_path: Path | None) -> tuple[Path, Path]:
    if explicit_data_path is not None:
        data_path = Path(explicit_data_path)
        db_path = Path(explicit_db_path) if explicit_db_path is not None else resolve_db_path(data_path)
        return db_path, data_path
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        data_path = Path(settings.octagon.data_path)
        return resolve_db_path(data_path), data_path
    state = runtime_state.get()
    return Path(state.db_path), Path(state.data_path)


def build_router(
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
) -> APIRouter:
    router = APIRouter(tags=["decision-fork"])

    @router.get("/runs/{run_id}/decision-forks")
    async def get_run_decision_forks(run_id: str, request: Request) -> dict[str, Any]:
        resolved_db, resolved_data = _resolve_paths(request, data_path, db_path)
        result = await asyncio.to_thread(
            compute_decision_forks,
            resolved_db,
            resolved_data,
            run_id,
        )
        if result is None:
            raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
        return result

    return router


def register_routes(
    app: FastAPI,
    *,
    data_path: Path | None = None,
    db_path: Path | None = None,
) -> None:
    app.include_router(build_router(data_path=data_path, db_path=db_path), prefix="/api")
