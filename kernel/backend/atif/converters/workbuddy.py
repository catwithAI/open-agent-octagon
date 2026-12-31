"""WorkBuddy 会话与事件流 → ATIF-v1.7 trajectory。

支持双源融合还原：
1. 主源 ``attempt_dir/events.jsonl``（CLI `stream-json` 实时落盘流，包含完整的
   ``system/init``、``assistant`` message/thinking/tool_use/usage、``user`` tool_result
   与 ``result`` 汇总）；
2. 补充/回退源 ``<wb_home>/.codebuddy/projects/<slug>/<session>.jsonl``：
   - WorkBuddy `-p` 非交互模式默认不在 stdout 回显初始 user prompt，但会在
     ``.codebuddy/projects`` 会话转录里写 ``type="message", role="user",
     content=[{"type":"input_text","text":...}]``；转换器从中提取首轮/多轮 user
     prompt 补齐 ATIF 的 ``source="user"`` 步骤；
   - 若 ``events.jsonl`` 缺失（如离线导入原生会话目录），直接从 ``.codebuddy/projects``
     转录还原完整轨迹。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.adapters.workbuddy import strip_custom_local_prefix

from ..schema import (
    Agent,
    FinalMetrics,
    Observation,
    ObservationResult,
    Step,
    ToolCall,
    Trajectory,
)
from .claude_code import (
    _convert_event_to_step,
    _normalize,
    build_metrics,
    extract_text_reasoning_tool_uses,
    format_tool_result,
)


def _millis_or_iso(ts: Any) -> str | None:
    if isinstance(ts, str) and ts.strip():
        return ts.strip()
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        try:
            return datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).isoformat()
        except (OSError, ValueError, OverflowError):
            return None
    return None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _select_project_transcript_events(
    wb_home: Path | None,
    attempt_dir: Path,
) -> list[dict[str, Any]]:
    """读取 `.codebuddy/projects/<slug>/*.jsonl` 会话转录。"""
    if wb_home is None:
        return []
    projects = wb_home / ".codebuddy" / "projects"
    if not projects.is_dir():
        return []
    candidates: list[Path] = []
    for slug in sorted(projects.iterdir()):
        if slug.is_dir():
            candidates.extend(sorted(slug.glob("*.jsonl")))
    if not candidates:
        return []

    workspace = (attempt_dir / "skill_workspace").resolve()
    selected: Path | None = None
    fallback: Path | None = None
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True):
        if fallback is None:
            fallback = path
        for ev in _read_jsonl(path):
            cwd = ev.get("cwd")
            if isinstance(cwd, str) and cwd and workspace.as_posix() in cwd:
                selected = path
                break
        if selected is not None:
            break
    target = selected or fallback or candidates[0]
    return _read_jsonl(target)


def _extract_input_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in ("input_text", "text", "output_text"):
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
    return "\n\n".join(parts)


def _project_event_to_cc_shape(ev: dict[str, Any]) -> dict[str, Any] | None:
    """把 `.codebuddy/projects/*.jsonl` 的 `type=message` 转成 `stream-json` 同构字典。"""
    if ev.get("type") != "message":
        return None
    role = ev.get("role")
    ts = _millis_or_iso(ev.get("timestamp"))
    sid = ev.get("sessionId") or ev.get("session_id")
    cwd = ev.get("cwd")

    if role == "user":
        content = ev.get("content")
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            return {
                "type": "user",
                "timestamp": ts,
                "session_id": sid,
                "cwd": cwd,
                "message": {"role": "user", "content": content},
            }
        text = _extract_input_text(content)
        if not text:
            return None
        return {
            "type": "user",
            "timestamp": ts,
            "session_id": sid,
            "cwd": cwd,
            "message": {"role": "user", "content": text},
        }

    if role == "assistant":
        raw_content = ev.get("content")
        blocks: list[dict[str, Any]] = []
        if isinstance(raw_content, str):
            blocks.append({"type": "text", "text": raw_content})
        elif isinstance(raw_content, list):
            for item in raw_content:
                if not isinstance(item, dict):
                    continue
                btype = item.get("type")
                if btype in ("output_text", "text"):
                    blocks.append({"type": "text", "text": item.get("text", "")})
                elif btype in ("thinking", "reasoning"):
                    blocks.append({
                        "type": "thinking",
                        "thinking": item.get("thinking") or item.get("text") or "",
                    })
                elif btype == "tool_use":
                    blocks.append(item)
        return {
            "type": "assistant",
            "timestamp": ts,
            "session_id": sid,
            "cwd": cwd,
            "message": {
                "id": ev.get("id"),
                "role": "assistant",
                "model": strip_custom_local_prefix(ev.get("model")),
                "content": blocks,
                "usage": ev.get("usage"),
            },
        }
    return None


def find_session_events(
    attempt_dir: Path,
    wb_home: Path | None = None,
) -> list[dict[str, Any]]:
    """融合 `attempt_dir/events.jsonl` 与 `<wb_home>/.codebuddy/projects/*.jsonl`。"""
    stream_events = _read_jsonl(attempt_dir / "events.jsonl")
    project_raw = _select_project_transcript_events(wb_home, attempt_dir)

    if not stream_events and not project_raw:
        return []

    if not stream_events:
        converted = [
            mapped
            for raw in project_raw
            if (mapped := _project_event_to_cc_shape(raw)) is not None
        ]
        return converted

    # 清洗 stream_events 中的 custom-local: 模型前缀，确保下游拿到干净 model_name。
    cleaned_stream: list[dict[str, Any]] = []
    has_user_prompt = False
    for ev in stream_events:
        ev_copy = dict(ev)
        if ev_copy.get("type") == "system" and ev_copy.get("subtype") == "init":
            if isinstance(ev_copy.get("model"), str):
                ev_copy["model"] = strip_custom_local_prefix(ev_copy["model"])
        elif ev_copy.get("type") == "assistant" and isinstance(ev_copy.get("message"), dict):
            msg = dict(ev_copy["message"])
            if isinstance(msg.get("model"), str):
                msg["model"] = strip_custom_local_prefix(msg["model"])
            ev_copy["message"] = msg
        elif ev_copy.get("type") == "user" and isinstance(ev_copy.get("message"), dict):
            if isinstance(ev_copy["message"].get("content"), str) and ev_copy["message"]["content"].strip():
                has_user_prompt = True
        cleaned_stream.append(ev_copy)

    # 若 stream-json 未回显首条用户 prompt，则从 .codebuddy/projects 会话头补入。
    if not has_user_prompt and project_raw:
        user_prompts: list[dict[str, Any]] = []
        for raw in project_raw:
            mapped = _project_event_to_cc_shape(raw)
            if (
                mapped is not None
                and mapped.get("type") == "user"
                and isinstance(mapped.get("message", {}).get("content"), str)
            ):
                user_prompts.append(mapped)
                break
        if user_prompts:
            cleaned_stream = [*user_prompts, *cleaned_stream]

    return cleaned_stream


def describe_empty(events: list[dict[str, Any]]) -> str | None:
    """当轨迹无可用步骤时，从 result 事件提取明确错误说明（区分执行报错与缺转录）。"""
    for ev in reversed(events):
        if ev.get("type") == "result" and ev.get("is_error"):
            errors = ev.get("errors")
            if isinstance(errors, list) and errors:
                return f"workbuddy turn ended with error: {errors[0]}"
            subtype = ev.get("subtype") or "error"
            return f"workbuddy turn ended with {subtype}"
    return None


def convert_events_to_trajectory(
    events: list[dict[str, Any]],
    *,
    attempt_id: str,
) -> Trajectory | None:
    """WorkBuddy 事件序列 → ATIF-v1.7 Trajectory。"""
    if not events:
        return None

    session_id = attempt_id
    for ev in events:
        sid = ev.get("session_id") or ev.get("sessionId")
        if isinstance(sid, str) and sid:
            session_id = sid
            break

    agent_version = "unknown"
    for ev in events:
        ver = ev.get("version")
        if isinstance(ver, str) and ver:
            agent_version = ver
            break

    cwds = {
        ev.get("cwd")
        for ev in events
        if isinstance(ev.get("cwd"), str) and ev.get("cwd")
    }
    agent_extra: dict[str, Any] | None = {"cwds": sorted(cwds)} if cwds else None

    default_model_name: str | None = None
    for ev in events:
        if ev.get("type") == "assistant" and isinstance(ev.get("message"), dict):
            m = strip_custom_local_prefix(ev["message"].get("model"))
            if m:
                default_model_name = m
                break
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            m = strip_custom_local_prefix(ev.get("model"))
            if m:
                default_model_name = m

    normalized = _normalize(events, default_model_name=default_model_name)
    steps: list[Step] = []
    for norm_ev in normalized:
        try:
            step = _convert_event_to_step(norm_ev, len(steps) + 1)
        except (ValueError, TypeError):
            continue
        if step.model_name:
            step.model_name = strip_custom_local_prefix(step.model_name)
        elif step.source == "agent" and default_model_name:
            step.model_name = default_model_name
        steps.append(step)

    if not steps:
        return None

    # 汇总 FinalMetrics（优先读 result 事件，回退累加 step.metrics）。
    total_prompt = 0
    total_completion = 0
    total_cached = 0
    total_cost: float | None = None
    has_step_metrics = False
    for s in steps:
        if s.metrics is not None:
            has_step_metrics = True
            total_prompt += s.metrics.prompt_tokens or 0
            total_completion += s.metrics.completion_tokens or 0
            total_cached += s.metrics.cached_tokens or 0

    for ev in reversed(events):
        if ev.get("type") == "result":
            cost_val = ev.get("total_cost_usd")
            if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool):
                total_cost = float(cost_val)
            res_metrics = build_metrics(ev.get("usage"))
            if res_metrics is not None and not has_step_metrics:
                has_step_metrics = True
                total_prompt = res_metrics.prompt_tokens or 0
                total_completion = res_metrics.completion_tokens or 0
                total_cached = res_metrics.cached_tokens or 0
            break

    final_metrics = FinalMetrics(
        total_steps=len(steps),
        total_prompt_tokens=total_prompt if has_step_metrics else None,
        total_completion_tokens=total_completion if has_step_metrics else None,
        total_cached_tokens=total_cached if has_step_metrics else None,
        total_cost_usd=total_cost,
    )

    return Trajectory(
        schema_version="ATIF-v1.7",
        session_id=session_id,
        trajectory_id=attempt_id,
        agent=Agent(
            name="workbuddy",
            version=agent_version,
            model_name=default_model_name,
            extra=agent_extra,
        ),
        steps=steps,
        notes=(
            "reconstructed from WorkBuddy stream-json & session transcript "
            f"(producer=octagon-atif-v1, session={session_id})"
        ),
        final_metrics=final_metrics,
    )
