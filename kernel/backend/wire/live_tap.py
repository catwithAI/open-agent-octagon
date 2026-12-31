"""桌面客户端（WorkBuddy Desktop 等）本机被动实时双向流量跟采网关。

路由：
    POST /live-wire/{provider}/{path:path}  （以及 GET /models 等透传）

设计目标：
1. **零侵入桌面端原配置**：支持 `wire::<upstream_model>` 模型别名（如在
   `~/.workbuddy/models.json` 新增 `id: "wire::Qwen4-35B-A3B-FP8"`，转发前自动剥离
   `wire::` 前缀，不触碰用户原有模型条目，Kernel 停机也不影响原条目正常使用）。
2. **严格安全边界**：
   - 默认关闭（`octagon.wire_live_tap_enabled=False` → 404）；
   - 仅允许本机回环地址（`127.0.0.1` / `::1` / `localhost`）访问；
   - 强制校验 `octagon.wire_live_tap_token`（通过 `models.json` 的 `apiKey` →
     `Authorization: Bearer <token>` 或 `X-Octagon-Live-Tap-Token` 传入，常量时间比对）；
   - `provider` 仅从服务端 `settings.model_providers` 查表，杜绝 SSRF；
   - 采集档位同样受 `octagon.wire_capture_max_policy` 硬上限夹取，正文写盘走
     `http_proxy` 同一套三层强制脱敏。
3. **同会话自动归并与控制台实时可见**：
   - 优先提取显式会话标识（`baggage` 中的 `session_id`、`x-session-id`、
     `prompt_cache_key`），否则按 `(provider, model, system_hash, first_user_msg_hash)`
     在滑动活跃窗口内自动归并为同一个 `__adhoc__` `Run` + `Attempt`；
   - 每一跳 SSE 流原样实时透传给桌面端（零缓冲），流结束后增量合入 `events.jsonl`、
     `thinking.jsonl`、`wire.jsonl` 与 `wire-manifest.json`，刷新 Octagon Web 控制台即可看到
     桌面端会话的完整对话轨迹（Trace / ATIF）与双向原始报文（Wire / Blobs）。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse

from .. import runtime_state
from ..adhoc_env import ADHOC_ENV_NAME
from ..db import _open_sync
from . import aggregate, finalize, paths
from .normalizers.runner import run_native_normalizer
from .policy import EffectivePolicy, resolve_effective_policy
from .sources import http_proxy

logger = logging.getLogger(__name__)

_PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
_WIRE_MODEL_ALIAS_PREFIX = "wire::"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_SESSION_IDLE_TTL_SECONDS = 2 * 3600.0
# 对齐 http_proxy._MAX_CAPTURE_RESPONSE_BYTES（16 MiB）：长推理模型的单跳 SSE
# 可超过 2 MiB，截断会丢失尾部的 tool_calls（如 AskUserQuestion）与 finish_reason。
_MAX_SSE_PARSE_BUFFER_BYTES = 16 * 1024 * 1024
# tool_calls 跳结束后若超过该秒数仍无下一跳到达（典型如桌面端弹出权限确认/提问卡片），
# 自动将状态从 running 切为 waiting_for_input，如实反映「等用户操作」。
_TOOL_APPROVAL_WAIT_SECONDS = 12.0
_BAGGAGE_SESSION_RE = re.compile(
    r"(?:codebuddy|workbuddy)\.session_id=([A-Za-z0-9._:-]+)"
)
_SYSTEM_REMINDER_BLOCK_RE = re.compile(
    r"<system-reminder\b[^>]*>.*?</system-reminder>\s*",
    re.DOTALL,
)
_INTERACTIVE_USER_TOOLS = frozenset({
    "askuserquestion",
    "ask_user_question",
    "ask_question",
    "request_human_approval",
})


@dataclass
class _LiveSessionEntry:
    session_key: str
    run_id: str
    attempt_id: str
    task_id: str
    provider: str
    upstream_model: str
    started_mono: float
    last_active_mono: float
    recorded_msg_count: int = 0
    hop_count: int = 0
    event_count: int = 0
    thinking_count: int = 0
    tool_call_count: int = 0
    is_auxiliary: bool = False
    wait_timer: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_SESSIONS: dict[str, _LiveSessionEntry] = {}
_SESSIONS_GUARD = asyncio.Lock()


def reset_live_sessions() -> None:
    """测试清理钩子。"""
    for entry in list(_SESSIONS.values()):
        if entry.wait_timer is not None and not entry.wait_timer.done():
            entry.wait_timer.cancel()
    _SESSIONS.clear()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def _extract_live_token(request: Request) -> str | None:
    explicit = request.headers.get("x-octagon-live-tap-token")
    if explicit:
        return explicit.strip()
    auth = request.headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _is_loopback_client(request: Request) -> bool:
    client = request.client
    if client is None:
        return True
    host = (client.host or "").strip().lower()
    if host.startswith("::ffff:"):
        host = host[7:]
    return host in _LOOPBACK_HOSTS


def _normalize_subpath(provider_base_url: str, path: str) -> str:
    """避免 models.json 末尾带 `/v1` 且 provider.base_url 也带 `/v1` 时拼出 `/v1/v1/...`。"""
    clean = path.lstrip("/")
    if provider_base_url.rstrip("/").lower().endswith("/v1"):
        if clean.lower() == "v1":
            return ""
        if clean.lower().startswith("v1/"):
            return clean[3:]
    return clean


def _strip_wire_model_alias(raw_body: bytes) -> tuple[bytes, dict[str, Any] | None, str | None]:
    """解析 JSON 请求体并剥离 `model` 字段可选的 `wire::` 别名前缀。"""
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return raw_body, None, None
    if not isinstance(payload, dict):
        return raw_body, None, None
    raw_model = payload.get("model")
    if not isinstance(raw_model, str) or not raw_model.strip():
        return raw_body, payload, None
    model = raw_model.strip()
    if model.startswith(_WIRE_MODEL_ALIAS_PREFIX):
        upstream_model = model[len(_WIRE_MODEL_ALIAS_PREFIX):].strip()
        if upstream_model:
            payload = dict(payload)
            payload["model"] = upstream_model
            rewritten = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            return rewritten, payload, upstream_model
    return raw_body, payload, model


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("input_text") or item.get("content")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts).strip()
    if content is None:
        return ""
    return str(content).strip()


def _clean_user_display_text(text: str) -> str:
    """剥离桌面端自动注入在 user 消息头部的 `<system-reminder>...</system-reminder>` 块。"""
    cleaned = _SYSTEM_REMINDER_BLOCK_RE.sub("", text).strip()
    return cleaned or text.strip()


def _is_auxiliary_system_prompt(system_text: str) -> str | None:
    low = system_text.lower()
    if "generate a concise, sentence-case title" in low or "generate a concise title" in low:
        return "标题生成"
    return None


def _derive_session_key_and_prompt(
    *,
    provider: str,
    upstream_model: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[str, str, bool]:
    """提取或派生稳定的桌面端对话归并键、首条用户 Prompt 标题，以及是否为辅助子请求。"""
    messages = payload.get("messages")
    msgs = messages if isinstance(messages, list) else []

    first_user_raw = ""
    first_system_text = ""
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "system" and not first_system_text:
            first_system_text = _message_text(m.get("content"))
        elif role == "user" and not first_user_raw:
            first_user_raw = _message_text(m.get("content"))

    aux_label = _is_auxiliary_system_prompt(first_system_text)
    display_user = _clean_user_display_text(first_user_raw)
    if aux_label:
        prompt_preview = f"[辅助请求·{aux_label}] {display_user or upstream_model}"[:2000]
    else:
        prompt_preview = (display_user or f"[WorkBuddy Live] {upstream_model}")[:2000]

    # 1. 优先读显式会话头或请求体标识
    low_headers = {k.lower(): v for k, v in headers.items()}
    explicit_id: str | None = None
    baggage = low_headers.get("baggage") or ""
    m_bag = _BAGGAGE_SESSION_RE.search(baggage)
    if m_bag:
        explicit_id = m_bag.group(1)
    if not explicit_id:
        for h_key in ("x-session-id", "x-conversation-id", "x-workbuddy-session-id"):
            val = (low_headers.get(h_key) or "").strip()
            if val:
                explicit_id = val
                break
    if not explicit_id:
        pck = payload.get("prompt_cache_key")
        if isinstance(pck, str) and pck.strip():
            explicit_id = pck.strip()
        elif isinstance(payload.get("metadata"), dict):
            msid = payload["metadata"].get("session_id")
            if isinstance(msid, str) and msid.strip():
                explicit_id = msid.strip()

    if explicit_id:
        raw_anchor = f"explicit:{provider}:{upstream_model}:{aux_label or 'main'}:{explicit_id}"
    else:
        sys_digest = hashlib.sha256(first_system_text.encode("utf-8")).hexdigest()[:16]
        usr_digest = hashlib.sha256(first_user_raw.encode("utf-8")).hexdigest()[:24]
        raw_anchor = f"prefix:{provider}:{upstream_model}:{sys_digest}:{usr_digest}"

    digest = hashlib.sha256(raw_anchor.encode("utf-8")).hexdigest()[:16]
    return digest, prompt_preview, bool(aux_label)


def _ensure_db_records_sync(
    *,
    db_path: Path,
    data_path: Path,
    entry: _LiveSessionEntry,
    prompt_preview: str,
    effective_policy: str,
) -> None:
    """在 SQLite 中幂等创建对应此桌面端会话的 task / run / attempt 及 phase-state。"""
    now = _now_iso()
    full_model = f"{entry.provider}/{entry.upstream_model}"
    ext_refs = json.dumps(
        {
            "capture_mode": "workbuddy_live_tap",
            "model_used": entry.upstream_model,
            "session_key": entry.session_key,
        },
        ensure_ascii=False,
    )
    with _open_sync(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id, env_name, prompt, source, created_at) "
            "VALUES (?, ?, ?, 'adhoc', ?)",
            (entry.task_id, ADHOC_ENV_NAME, prompt_preview, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO runs "
            "(id, task_id, env_name, status, compare_mode, model, execution, created_at, started_at) "
            "VALUES (?, ?, ?, 'running', 'multi-agent', ?, 'serial', ?, ?)",
            (entry.run_id, entry.task_id, ADHOC_ENV_NAME, full_model, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO attempts "
            "(id, run_id, task_id, env_name, agent_name, model, status, transport_status, "
            "env_session_id, env_token_hash, external_refs_json, created_at, started_at, "
            "execution_locus, execution_status, execution_started_at, scoring_status) "
            "VALUES (?, ?, ?, ?, 'workbuddy', ?, 'running', 'not_applicable', "
            "?, 'live-tap', ?, ?, ?, 'host', 'running', ?, 'skipped')",
            (
                entry.attempt_id,
                entry.run_id,
                entry.task_id,
                ADHOC_ENV_NAME,
                full_model,
                f"live-{entry.session_key}",
                ext_refs,
                now,
                now,
                now,
            ),
        )
        conn.execute(
            "UPDATE runs SET status='running', ended_at=NULL WHERE id=?",
            (entry.run_id,),
        )
        conn.execute(
            "UPDATE attempts SET status='running', execution_status='running', "
            "ended_at=NULL, execution_ended_at=NULL WHERE id=?",
            (entry.attempt_id,),
        )
        conn.commit()

    # 写入 phase-state.json，使 http_proxy.snapshot_capture_state 按 agent_run + effective_policy 采集。
    state_file = paths.phase_state_file(data_path, entry.attempt_id)
    _write_json_atomic(
        state_file,
        {
            "attempt_id": entry.attempt_id,
            "phase": "agent_run",
            "sequence": entry.hop_count + 1,
            "updated_at": now,
            "capture_enabled": effective_policy != "off",
            "policy": effective_policy,
        },
    )


def _parse_response_for_events(raw_bytes: bytes) -> dict[str, Any]:
    """从 OpenAI SSE 流或非流式 JSON 响应中提取文本、思考、tool_calls 与 usage，
    供合成 `events.jsonl` 与 `thinking.jsonl`（使控制台 Trace / ATIF 页面可直接阅读）。
    """
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict[str, Any]] = {}
    resp_id: str | None = None
    model_name: str | None = None
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None

    decoded = raw_bytes.decode("utf-8", errors="replace")
    stripped = decoded.strip()

    # 1. 非流式 JSON
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict) and "choices" in obj:
                resp_id = obj.get("id") if isinstance(obj.get("id"), str) else None
                model_name = obj.get("model") if isinstance(obj.get("model"), str) else None
                if isinstance(obj.get("usage"), dict):
                    usage = obj["usage"]
                choices = obj.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    finish_reason = choices[0].get("finish_reason")
                    msg = choices[0].get("message") or {}
                    if isinstance(msg, dict):
                        if isinstance(msg.get("content"), str) and msg["content"]:
                            text_parts.append(msg["content"])
                        rc = msg.get("reasoning_content") or msg.get("reasoning")
                        if isinstance(rc, str) and rc:
                            reasoning_parts.append(rc)
                        for idx, tc in enumerate(msg.get("tool_calls") or []):
                            if isinstance(tc, dict):
                                fn = tc.get("function") or {}
                                tool_calls_by_idx[idx] = {
                                    "id": tc.get("id") or f"call_{idx}",
                                    "name": fn.get("name") or "",
                                    "args_str": fn.get("arguments") or "{}",
                                }
        except json.JSONDecodeError:
            pass
    else:
        # 2. SSE text/event-stream
        for line in decoded.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if not resp_id and isinstance(chunk.get("id"), str):
                resp_id = chunk["id"]
            if not model_name and isinstance(chunk.get("model"), str):
                model_name = chunk["model"]
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            choices = chunk.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            c0 = choices[0]
            if not isinstance(c0, dict):
                continue
            if c0.get("finish_reason"):
                finish_reason = c0["finish_reason"]
            delta = c0.get("delta")
            if not isinstance(delta, dict):
                continue
            rc = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(rc, str) and rc:
                reasoning_parts.append(rc)
            ct = delta.get("content")
            if isinstance(ct, str) and ct:
                text_parts.append(ct)
            tcs = delta.get("tool_calls")
            if isinstance(tcs, list):
                for pos, tc in enumerate(tcs):
                    if not isinstance(tc, dict):
                        continue
                    idx = tc.get("index") if isinstance(tc.get("index"), int) else pos
                    slot = tool_calls_by_idx.setdefault(
                        idx, {"id": "", "name": "", "args_str": ""}
                    )
                    if isinstance(tc.get("id"), str) and tc["id"]:
                        slot["id"] = tc["id"]
                    fn = tc.get("function")
                    if isinstance(fn, dict):
                        if isinstance(fn.get("name"), str) and fn["name"]:
                            slot["name"] += fn["name"]
                        if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                            slot["args_str"] += fn["arguments"]

    tool_blocks: list[dict[str, Any]] = []
    for idx in sorted(tool_calls_by_idx):
        slot = tool_calls_by_idx[idx]
        raw_args = slot["args_str"]
        try:
            parsed_args = json.loads(raw_args) if raw_args else {}
        except json.JSONDecodeError:
            parsed_args = {"_raw": raw_args}
        if not isinstance(parsed_args, dict):
            parsed_args = {"value": parsed_args}
        tool_blocks.append({
            "type": "tool_use",
            "id": slot["id"] or f"call_{idx}",
            "name": slot["name"] or "tool",
            "input": parsed_args,
        })

    norm_usage: dict[str, int] = {}
    if isinstance(usage, dict):
        p_tok = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else usage.get("input_tokens")
        c_tok = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else usage.get("output_tokens")
        p_det = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
        cached = p_det.get("cached_tokens") if isinstance(p_det.get("cached_tokens"), int) else 0
        if isinstance(p_tok, int):
            norm_usage["input_tokens"] = max(0, p_tok - cached)
        if isinstance(c_tok, int):
            norm_usage["output_tokens"] = c_tok
        if cached:
            norm_usage["cache_read_input_tokens"] = cached

    return {
        "id": resp_id,
        "model": model_name,
        "reasoning": "".join(reasoning_parts),
        "text": "".join(text_parts),
        "tool_blocks": tool_blocks,
        "finish_reason": finish_reason,
        "usage": norm_usage,
    }


def _determine_post_hop_status(
    *,
    entry: _LiveSessionEntry,
    parsed: dict[str, Any],
) -> str:
    """根据本跳结束时的模型行为判定会话实时状态（避免中途提问/跑工具被误标为 completed）。

    - 辅助单跳请求（如后台自动起标题）→ 直接 `completed`；
    - 调用了提问/审批交互工具（如 `AskUserQuestion`，或 `DeferExecuteTool` 内嵌提问）
      → `waiting_for_input`（「等待用户输入」）；
    - `finish_reason == "tool_calls"`（普通工具循环尚未跑完）→ `running`（「运行中」，
      外层另挂超时兜底：若工具在桌面端弹出了确认框迟迟无下一跳，自动转为 `waiting_for_input`）；
    - 模型以文本向用户发问收尾（末尾含 `?` / `？`）→ `waiting_for_input`；
    - 其余正常 `stop` 结束当前轮 → `completed`（若用户后续继续追问，下一跳到达时自动切回 `running`）。
    """
    if entry.is_auxiliary:
        return "completed"

    for tb in parsed.get("tool_blocks") or []:
        t_name = str(tb.get("name") or "").strip().lower()
        if t_name in _INTERACTIVE_USER_TOOLS:
            return "waiting_for_input"
        if t_name == "deferexecutetool":
            inp_str = json.dumps(tb.get("input") or {}, ensure_ascii=False).lower()
            if any(k in inp_str for k in _INTERACTIVE_USER_TOOLS):
                return "waiting_for_input"

    finish_reason = parsed.get("finish_reason")
    if finish_reason == "tool_calls":
        return "running"

    text = str(parsed.get("text") or "").strip()
    if text:
        tail = text[-120:]
        if "?" in tail or "？" in tail:
            return "waiting_for_input"

    if finish_reason is None:
        return "waiting_for_input"

    return "completed"


def _set_session_status_sync(
    db_path: Path,
    entry: _LiveSessionEntry,
    status: str,
) -> None:
    ts = _now_iso()
    ended = ts if status == "completed" else None
    exec_status = "completed" if status == "completed" else "running"
    with _open_sync(db_path) as conn:
        conn.execute(
            "UPDATE attempts SET status=?, execution_status=?, ended_at=?, execution_ended_at=? "
            "WHERE id=? AND status='running'",
            (status, exec_status, ended, ended, entry.attempt_id),
        )
        conn.execute(
            "UPDATE runs SET status=?, ended_at=? WHERE id=? AND status='running'",
            (status, ended, entry.run_id),
        )
        conn.commit()


def _record_hop_events_and_finalize_sync(
    *,
    db_path: Path,
    data_path: Path,
    entry: _LiveSessionEntry,
    req_payload: dict[str, Any],
    resp_bytes: bytes,
    policy: EffectivePolicy,
) -> str:
    """将本跳新增的 user/tool 消息与 assistant 响应增量追加进 events.jsonl，并重跑 finalize。"""
    attempt_dir = paths.attempt_dir(data_path, entry.attempt_id)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    events_path = attempt_dir / "events.jsonl"
    thinking_path = attempt_dir / "thinking.jsonl"
    ts = _now_iso()

    if entry.hop_count == 0:
        _append_jsonl(
            events_path,
            {
                "timestamp": ts,
                "type": "system",
                "subtype": "init",
                "session_id": f"live-{entry.session_key}",
                "model": entry.upstream_model,
            },
        )
        entry.event_count += 1

    # 增量落盘本跳请求 messages 中新增的 user / tool 消息（如桌面端工具返回结果或追问）。
    messages = req_payload.get("messages")
    msgs = messages if isinstance(messages, list) else []
    new_msgs = msgs[entry.recorded_msg_count:] if entry.recorded_msg_count <= len(msgs) else msgs[-1:]
    for m in new_msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "user":
            txt = _message_text(m.get("content"))
            if txt:
                _append_jsonl(
                    events_path,
                    {
                        "timestamp": ts,
                        "type": "user",
                        "session_id": f"live-{entry.session_key}",
                        "message": {"role": "user", "content": txt},
                    },
                )
                entry.event_count += 1
        elif role == "tool":
            t_call_id = m.get("tool_call_id") or ""
            t_content = _message_text(m.get("content"))
            _append_jsonl(
                events_path,
                {
                    "timestamp": ts,
                    "type": "user",
                    "session_id": f"live-{entry.session_key}",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": t_call_id,
                                "content": t_content,
                            }
                        ],
                    },
                },
            )
            entry.event_count += 1

    parsed = _parse_response_for_events(resp_bytes)
    content_blocks: list[dict[str, Any]] = []
    if parsed["reasoning"]:
        entry.thinking_count += 1
        content_blocks.append({"type": "thinking", "thinking": parsed["reasoning"]})
        _append_jsonl(
            thinking_path,
            {
                "timestamp": ts,
                "sequence": entry.thinking_count,
                "content": parsed["reasoning"],
                "type": "thinking",
            },
        )
    for tb in parsed["tool_blocks"]:
        entry.tool_call_count += 1
        content_blocks.append(tb)
    if parsed["text"]:
        content_blocks.append({"type": "text", "text": parsed["text"]})

    entry.hop_count += 1
    msg_id = parsed["id"] or f"live_msg_{entry.hop_count}"
    _append_jsonl(
        events_path,
        {
            "timestamp": ts,
            "type": "assistant",
            "session_id": f"live-{entry.session_key}",
            "message": {
                "id": msg_id,
                "model": parsed["model"] or entry.upstream_model,
                "role": "assistant",
                "stop_reason": parsed["finish_reason"],
                "content": content_blocks,
                "usage": parsed["usage"],
            },
        },
    )
    entry.event_count += 1
    # 记录已消费的请求消息水位（+1 代表本次刚生成的 assistant 回复在下轮请求中出现的位置）。
    entry.recorded_msg_count = len(msgs) + 1

    # 跑 WorkBuddy native normalizer + Wire finalize + DB 汇总回填。
    run_native_normalizer(
        agent_name="workbuddy",
        attempt_id=entry.attempt_id,
        data_path=data_path,
    )
    manifest = finalize.finalize_attempt(
        data_path=data_path,
        attempt_id=entry.attempt_id,
        policy=policy,
        strict=False,
        declared_sources=[
            {"kind": "octagon-http", "instance": entry.provider},
            {"kind": "native-event", "instance": "native-event"},
        ],
        gaps=[],
        phase_attribution="explicit",
        started_at=None,
        finished_at=ts,
    )
    finalize.update_db_summary(db_path, entry.attempt_id, manifest)
    aggregate.backfill_token_usage(db_path, data_path, entry.attempt_id)

    # 更新 external_refs_json 中的增量游标（供进程重启后无缝恢复，不重放已记过的历史消息）。
    ext_refs = json.dumps(
        {
            "capture_mode": "workbuddy_live_tap",
            "model_used": entry.upstream_model,
            "session_key": entry.session_key,
            "recorded_msg_count": entry.recorded_msg_count,
            "hop_count": entry.hop_count,
        },
        ensure_ascii=False,
    )
    next_status = _determine_post_hop_status(entry=entry, parsed=parsed)
    ended_val = ts if next_status == "completed" else None
    exec_status = "completed" if next_status == "completed" else "running"
    elapsed_ms = max(1, int((time.monotonic() - entry.started_mono) * 1000))
    with _open_sync(db_path) as conn:
        conn.execute(
            "UPDATE attempts SET status=?, execution_status=?, "
            "scoring_status='skipped', external_refs_json=?, event_count=?, last_event_at=?, "
            "thinking_count=?, tool_call_count=?, duration_ms=?, ended_at=?, execution_ended_at=? "
            "WHERE id=?",
            (
                next_status,
                exec_status,
                ext_refs,
                entry.event_count,
                ts,
                entry.thinking_count,
                entry.tool_call_count,
                elapsed_ms,
                ended_val,
                ended_val,
                entry.attempt_id,
            ),
        )
        conn.execute(
            "UPDATE runs SET status=?, ended_at=? WHERE id=?",
            (next_status, ended_val, entry.run_id),
        )
        conn.commit()
    return next_status


def _recover_recent_session_from_db_sync(
    *,
    db_path: Path,
    data_path: Path,
    session_key: str,
    provider: str,
    upstream_model: str,
    is_auxiliary: bool,
) -> _LiveSessionEntry | None:
    """进程重启后按 `env_session_id = live-<session_key>` 从 SQLite 找回活跃会话，避免跨重启断链。"""
    try:
        with _open_sync(db_path) as conn:
            row = conn.execute(
                "SELECT id, run_id, task_id, event_count, thinking_count, tool_call_count, external_refs_json "
                "FROM attempts WHERE env_session_id=? ORDER BY created_at DESC LIMIT 1",
                (f"live-{session_key}",),
            ).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    att_id, run_id, task_id, ev_cnt, th_cnt, tc_cnt, ext_raw = row
    try:
        ext_dict = json.loads(ext_raw or "{}")
    except json.JSONDecodeError:
        ext_dict = {}
    rec_msg_cnt = int(ext_dict.get("recorded_msg_count") or 0)
    hop_cnt = int(ext_dict.get("hop_count") or 0)
    if hop_cnt == 0:
        events_file = paths.attempt_dir(data_path, att_id) / "events.jsonl"
        if events_file.is_file():
            try:
                for ln in events_file.read_text(encoding="utf-8").splitlines():
                    if '"type": "assistant"' in ln or '"type":"assistant"' in ln:
                        hop_cnt += 1
            except OSError:
                pass
    now_mono = time.monotonic()
    return _LiveSessionEntry(
        session_key=session_key,
        run_id=str(run_id),
        attempt_id=str(att_id),
        task_id=str(task_id),
        provider=provider,
        upstream_model=upstream_model,
        started_mono=now_mono,
        last_active_mono=now_mono,
        recorded_msg_count=rec_msg_cnt,
        hop_count=hop_cnt,
        event_count=int(ev_cnt or 0),
        thinking_count=int(th_cnt or 0),
        tool_call_count=int(tc_cnt or 0),
        is_auxiliary=is_auxiliary,
    )


async def _get_or_create_session(
    *,
    db_path: Path,
    data_path: Path,
    session_key: str,
    provider: str,
    upstream_model: str,
    is_auxiliary: bool = False,
) -> _LiveSessionEntry:
    now_mono = time.monotonic()
    async with _SESSIONS_GUARD:
        existing = _SESSIONS.get(session_key)
        if (
            existing is not None
            and (now_mono - existing.last_active_mono) <= _SESSION_IDLE_TTL_SECONDS
        ):
            existing.last_active_mono = now_mono
            return existing

        recovered = await asyncio.to_thread(
            _recover_recent_session_from_db_sync,
            db_path=db_path,
            data_path=data_path,
            session_key=session_key,
            provider=provider,
            upstream_model=upstream_model,
            is_auxiliary=is_auxiliary,
        )
        if recovered is not None:
            _SESSIONS[session_key] = recovered
            return recovered

        suffix = hashlib.sha256(
            f"{session_key}:{time.time_ns()}".encode("utf-8")
        ).hexdigest()[:10]
        entry = _LiveSessionEntry(
            session_key=session_key,
            run_id=f"run_wb_live_{suffix}",
            attempt_id=f"att_wb_live_{suffix}",
            task_id=f"task_wb_live_{suffix}",
            provider=provider,
            upstream_model=upstream_model,
            started_mono=now_mono,
            last_active_mono=now_mono,
            is_auxiliary=is_auxiliary,
        )
        _SESSIONS[session_key] = entry
        return entry


def build_live_tap_router() -> APIRouter:
    router = APIRouter(tags=["wire-live-tap"])

    @router.api_route(
        "/live-wire/{provider}/{path:path}",
        methods=_PROXY_METHODS,
    )
    async def live_wire_proxy(
        request: Request,
        provider: str,
        path: str,
    ) -> Response:
        settings = getattr(request.app.state, "settings", None)
        octagon_cfg = getattr(settings, "octagon", None)
        if not getattr(octagon_cfg, "wire_live_tap_enabled", False):
            return Response(status_code=404, content=b"live wire tap disabled")

        if not _is_loopback_client(request):
            return Response(status_code=403, content=b"loopback access only")

        configured_secret = getattr(octagon_cfg, "wire_live_tap_token", None)
        expected_token = (
            configured_secret.get_secret_value()
            if configured_secret is not None
            else ""
        )
        inbound_token = _extract_live_token(request) or ""
        if not expected_token or not hmac.compare_digest(inbound_token, expected_token):
            return Response(status_code=401, content=b"invalid live tap token")

        providers = getattr(settings, "model_providers", {}) or {}
        provider_cfg = providers.get(provider)
        if provider_cfg is None:
            return Response(status_code=404, content=b"unknown provider")

        norm_path = _normalize_subpath(provider_cfg.base_url, path)
        client: httpx.AsyncClient = request.app.state.wire_proxy_client

        raw_buf = bytearray()
        async for chunk in request.stream():
            raw_buf.extend(chunk)
            if len(raw_buf) > 100 * 1024 * 1024:
                return Response(status_code=413, content=b"request body too large")
        inbound_body = bytes(raw_buf)
        inbound_headers = {k: v for k, v in request.headers.items()}

        # 非模型推理请求（如桌面端探测 GET /models）：直通转发，不创建空 Run。
        if not http_proxy._is_llm_request(request.method, norm_path):
            upstream_url = http_proxy._build_upstream_url(provider_cfg, norm_path)
            if request.url.query:
                upstream_url = f"{upstream_url}?{request.url.query}"
            fwd_headers = http_proxy._forward_headers(inbound_headers, provider_cfg)
            resp = await client.request(
                request.method,
                upstream_url,
                headers=fwd_headers,
                content=inbound_body,
            )
            out_headers = http_proxy._upstream_response_headers(resp)
            passthrough = Response(content=resp.content, status_code=resp.status_code)
            passthrough.raw_headers = [
                (k.encode("latin-1"), v.encode("latin-1")) for k, v in out_headers
            ]
            return passthrough

        rewritten_body, payload, upstream_model = _strip_wire_model_alias(inbound_body)
        if payload is None or not upstream_model:
            return Response(status_code=400, content=b"json body with model required")

        state = runtime_state.get()
        session_key, prompt_preview, is_auxiliary = _derive_session_key_and_prompt(
            provider=provider,
            upstream_model=upstream_model,
            headers=inbound_headers,
            payload=payload,
        )
        entry = await _get_or_create_session(
            db_path=state.db_path,
            data_path=state.data_path,
            session_key=session_key,
            provider=provider,
            upstream_model=upstream_model,
            is_auxiliary=is_auxiliary,
        )
        effective_policy = resolve_effective_policy(
            server_max=getattr(octagon_cfg, "wire_capture_max_policy", None),
            run_requested=getattr(octagon_cfg, "wire_live_tap_policy", "full"),
        )

        await entry.lock.acquire()
        if entry.wait_timer is not None and not entry.wait_timer.done():
            entry.wait_timer.cancel()
            entry.wait_timer = None
        try:
            await asyncio.to_thread(
                _ensure_db_records_sync,
                db_path=state.db_path,
                data_path=state.data_path,
                entry=entry,
                prompt_preview=prompt_preview,
                effective_policy=effective_policy.effective,
            )
            result = await http_proxy.forward(
                data_path=state.data_path,
                attempt_id=entry.attempt_id,
                provider=provider,
                provider_cfg=provider_cfg,
                method=request.method,
                path=norm_path,
                query_string=request.url.query,
                headers=inbound_headers,
                body=rewritten_body,
                phase="agent_run",
                policy=effective_policy.effective,
                client=client,
                is_disconnected=request.is_disconnected,
            )
        except http_proxy.ProxyError as exc:
            entry.lock.release()
            return Response(status_code=exc.status_code, content=exc.reason.encode())
        except BaseException:
            entry.lock.release()
            raise

        async def _streaming_and_finalize() -> AsyncIterator[bytes]:
            captured_resp = bytearray()
            try:
                async for chunk in result.body:  # type: ignore[union-attr]
                    if len(captured_resp) < _MAX_SSE_PARSE_BUFFER_BYTES:
                        remain = _MAX_SSE_PARSE_BUFFER_BYTES - len(captured_resp)
                        captured_resp.extend(chunk[:remain])
                    yield chunk
            finally:
                try:
                    await http_proxy.checkpoint_attempt(state.data_path, entry.attempt_id)
                    next_status = await asyncio.to_thread(
                        _record_hop_events_and_finalize_sync,
                        db_path=state.db_path,
                        data_path=state.data_path,
                        entry=entry,
                        req_payload=payload,
                        resp_bytes=bytes(captured_resp),
                        policy=effective_policy,
                    )
                    if next_status == "running":
                        expected_hop = entry.hop_count

                        async def _promote_to_waiting_if_idle() -> None:
                            await asyncio.sleep(_TOOL_APPROVAL_WAIT_SECONDS)
                            async with entry.lock:
                                if entry.hop_count == expected_hop:
                                    await asyncio.to_thread(
                                        _set_session_status_sync,
                                        state.db_path,
                                        entry,
                                        "waiting_for_input",
                                    )

                        entry.wait_timer = asyncio.create_task(_promote_to_waiting_if_idle())
                except Exception:
                    logger.exception(
                        "live-wire post-hop finalize failed attempt=%s",
                        entry.attempt_id,
                    )
                finally:
                    entry.lock.release()

        response = StreamingResponse(
            _streaming_and_finalize(),
            status_code=result.status_code,
        )
        out_headers = list(result.headers) + [
            ("x-octagon-run-id", entry.run_id),
            ("x-octagon-attempt-id", entry.attempt_id),
        ]
        response.raw_headers = [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in out_headers
        ]
        return response

    return router
