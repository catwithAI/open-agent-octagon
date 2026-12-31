"""WorkBuddy native normalizer。

输入：attempt 的 ``events.jsonl``（WorkBuddy / CodeBuddy CLI `stream-json` 逐行）。
输出：``native_llm_call`` / ``aggregate_usage`` WireEvidence + ``trajectory.json``。

与 Claude Code stream-json 的同构与差异：
1. 事件骨架同为 ``system/init``、``assistant``（含 ``message.id``、``content[]`` 内的
   ``text``/``thinking``/``tool_use``、``usage``）、``user``（``tool_result``）、``result``。
2. WorkBuddy 自定义模型的 ``model`` 字段带内部前缀 ``custom-local:<model_id>``，
   而发往 HTTP 反代的请求体 ``model`` 是剥离前缀后的 ``<model_id>``——normalizer 必须统一
   剥离 ``custom-local:``，确保 ``correlation_hints.model`` 与 ``http_exchange`` 一致。
3. WorkBuddy 额外输出 ``type="system", subtype="usage_update"``（``kind="stage"`` /
   ``"snapshot"``）：当自定义 OpenAI 兼容端点的 ``assistant.message.usage`` 首帧全 0 或
   ``result.usage`` 缺省时，用 ``usage_update`` 的 stage / snapshot 作为同源补充。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from backend.adapters.workbuddy import strip_custom_local_prefix
from backend.wire import correlate, hashing, ids
from backend.wire import turn_correlation as _turn
from backend.wire.evidence import (
    AggregateUsageEvidence,
    AggregateUsagePayload,
    CaptureEventEvidence,
    CaptureEventPayload,
    CorrelationHints,
    EvidenceProducer,
    EvidenceRawRef,
    EvidenceRedaction,
    EvidenceSource,
    EvidenceTime,
    NativeLlmCallEvidence,
    NativeLlmCallPayload,
    RequestSummary,
    ResponseSummary,
    UsagePayload,
)
from backend.wire.normalizers.base import (
    NormalizeResult,
    trajectory_validation_evidence,
)
from backend.wire.trajectory_schema import (
    TRAJECTORY_SCHEMA_VERSION,
    Trajectory,
    TrajectoryStep,
    empty_trajectory,
    trajectory_to_dict,
)

_TURN_ID_KEY = _turn.EXT_TURN_ID
_TURN_INDEX_KEY = _turn.EXT_TURN_INDEX

PRODUCER_NAME = "workbuddy"
PARSER_VERSION = "workbuddy-normalizer-v1"
SOURCE_KIND = "native-event"
SOURCE_INSTANCE = "native-event"
RAW_FILE = "events.jsonl"
_EPOCH_TS = "1970-01-01T00:00:00.000Z"

_SUBAGENT_TOOL_NAMES = frozenset({"Task", "Agent"})
_AMBIGUOUS_OWNER = "\x00ambiguous"


@dataclass
class _Call:
    message_id: str | None
    anchor: str
    confidence: str
    first_line: int
    last_line: int
    seq_no: int | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None
    stop_reason: str | None = None
    content_parts: list[dict[str, Any]] = field(default_factory=list)
    content_identity_counts: dict[tuple[str, str], int] = field(default_factory=dict)
    output_blocks: int = 0
    observed_at: str | None = None
    agent_id: str = "main"
    parent_agent_id: str | None = None
    turn_id: str | None = None
    turn_index: int | None = None


@dataclass
class _ParseState:
    calls: dict[str, _Call] = field(default_factory=dict)
    call_order: list[str] = field(default_factory=list)
    steps: list[TrajectoryStep] = field(default_factory=list)
    model_hint: str | None = None
    session_id: str | None = None
    cli_version: str | None = None
    result_usage: dict[str, Any] | None = None
    result_line: int | None = None
    result_ts: str | None = None
    snapshot_usage: dict[str, Any] | None = None
    snapshot_line: int | None = None
    snapshot_ts: str | None = None
    step_seq: int = 0
    task_owner: dict[str, str] = field(default_factory=dict)
    unresolved_parents: dict[str, str] = field(default_factory=dict)


def _iter_events(path: Path) -> Iterator[tuple[int, dict[str, Any] | None]]:
    with path.open("r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                yield lineno, json.loads(raw)
            except json.JSONDecodeError:
                yield lineno, None


def _content_to_ir_parts(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append({"type": "text", "text": block.get("text", "")})
        elif btype == "thinking":
            parts.append({"type": "text", "text": block.get("thinking", "")})
        elif btype == "tool_use":
            parts.append({
                "type": "tool_call",
                "name": block.get("name", ""),
                "arguments": block.get("input", {}),
            })
        elif btype == "tool_result":
            parts.append({
                "type": "tool_result",
                "content": block.get("content", ""),
            })
    return parts


def _opt_int(*values: Any) -> int | None:
    for v in values:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            return int(v)
    return None


def _usage_payload(usage: dict[str, Any] | None) -> UsagePayload:
    u = usage or {}
    return UsagePayload(
        input_tokens=_opt_int(u.get("input_tokens"), u.get("prompt_tokens")),
        output_tokens=_opt_int(u.get("output_tokens"), u.get("completion_tokens")),
        cache_read_tokens=_opt_int(
            u.get("cache_read_input_tokens"),
            u.get("cached_read_tokens"),
            u.get("cache_read_tokens"),
        ),
        cache_write_tokens=_opt_int(
            u.get("cache_creation_input_tokens"),
            u.get("cached_write_tokens"),
            u.get("cache_write_tokens"),
        ),
        reasoning_tokens=_opt_int(u.get("reasoning_tokens")),
        estimated=False,
    )


def _usage_completeness(usage: dict[str, Any] | None) -> tuple[int, int]:
    if not usage:
        return -1, -1
    numeric = [
        v for v in usage.values()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]
    return len(numeric), sum(1 for v in numeric if v != 0)


def _content_part_identity(
    part: dict[str, Any],
    raw_block: dict[str, Any] | None = None,
) -> tuple[str, str]:
    ptype = str(part.get("type") or "")
    raw_block = raw_block or {}
    if ptype == "tool_call":
        tool_id = raw_block.get("id")
        if isinstance(tool_id, str) and tool_id:
            return ptype, f"id:{tool_id}"
        args = json.dumps(
            part.get("arguments"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return ptype, f"value:{part.get('name') or ''}\x00{args}"
    if ptype == "tool_result":
        tool_id = raw_block.get("tool_use_id")
        if isinstance(tool_id, str) and tool_id:
            return ptype, f"id:{tool_id}"
        value = json.dumps(
            part.get("content"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return ptype, value
    return ptype, str(part.get("text") or "")


def _merge_content_parts(
    call: _Call,
    new_parts: list[dict[str, Any]],
    raw_blocks: list[dict[str, Any]],
) -> None:
    event_counts: dict[tuple[str, str], int] = {}
    for index, part in enumerate(new_parts):
        raw = raw_blocks[index] if index < len(raw_blocks) else None
        identity = _content_part_identity(part, raw)
        occurrence = event_counts.get(identity, 0) + 1
        event_counts[identity] = occurrence
        if occurrence <= call.content_identity_counts.get(identity, 0):
            continue
        call.content_parts.append(part)
    for identity, count in event_counts.items():
        call.content_identity_counts[identity] = max(
            call.content_identity_counts.get(identity, 0),
            count,
        )
    call.output_blocks = len(call.content_parts)


def _call_extensions(call: _Call) -> dict[str, Any]:
    ext: dict[str, Any] = {}
    if call.agent_id != "main":
        ext["x-octagon.agent-id"] = call.agent_id
        ext["x-octagon.parent-agent-id"] = call.parent_agent_id
    if call.turn_id is not None:
        ext[_TURN_ID_KEY] = call.turn_id
        if call.turn_index is not None:
            ext[_TURN_INDEX_KEY] = call.turn_index
    return ext


def _lc(attempt_id: str, anchor: str) -> str:
    return ids.logical_call_id(attempt_id=attempt_id, call_anchor=anchor)


def _register_task_owner(st: _ParseState, tool_use_id: str, owner: str) -> None:
    existing = st.task_owner.get(tool_use_id)
    if existing is None:
        st.task_owner[tool_use_id] = owner
        return
    if existing == owner:
        return
    st.task_owner[tool_use_id] = _AMBIGUOUS_OWNER
    st.unresolved_parents[tool_use_id] = "duplicate_tool_use_id"


def _agent_of(
    parent_tool_use_id: Any,
    st: _ParseState | None = None,
) -> tuple[str, str | None]:
    if not (isinstance(parent_tool_use_id, str) and parent_tool_use_id):
        return "main", None
    agent_id = f"sub-{parent_tool_use_id}"
    if st is None:
        return agent_id, "main"
    owner = st.task_owner.get(parent_tool_use_id)
    if owner is None:
        st.unresolved_parents.setdefault(
            parent_tool_use_id,
            "task_tool_use_not_seen",
        )
        return agent_id, None
    if owner == _AMBIGUOUS_OWNER:
        return agent_id, None
    return agent_id, owner


def _parent_unresolved_evidence(
    attempt_id: str,
    unresolved: dict[str, str],
    last_ts: str | None,
) -> CaptureEventEvidence:
    detail = "; ".join(
        f"{tuid}:{reason}" for tuid, reason in list(unresolved.items())[:10]
    )
    return CaptureEventEvidence(
        evidence_id=ids.evidence_id(
            attempt_id=attempt_id,
            source_kind=SOURCE_KIND,
            source_instance=SOURCE_INSTANCE,
            raw_ref=f"{RAW_FILE}:parent-agent-resolution",
            producer_id="normalizer",
        ),
        attempt_id=attempt_id,
        phase="agent_run",
        source=EvidenceSource(kind=SOURCE_KIND, instance=SOURCE_INSTANCE),
        producer=EvidenceProducer(name=PRODUCER_NAME, version=PARSER_VERSION),
        time=EvidenceTime(
            observed_at=last_ts or _EPOCH_TS,
            started_at=None,
            finished_at=None,
        ),
        raw_ref=EvidenceRawRef(kind="events-jsonl", file=RAW_FILE, line=None),
        correlation_hints=CorrelationHints(),
        capabilities={},
        redaction=EvidenceRedaction(policy="metadata", status="applied"),
        errors=[],
        extensions={},
        payload=CaptureEventPayload(
            event="error",
            source_instance=SOURCE_INSTANCE,
            status=None,
            reason_code="agent_parent_unresolved",
            message=detail,
            counters={"unresolved_parents": len(unresolved)},
            effective_capabilities=None,
        ),
    )


class WorkBuddyNormalizer:
    producer = PRODUCER_NAME
    parser_version = PARSER_VERSION
    raw_file = RAW_FILE

    def has_input(self, attempt_dir: Path) -> bool:
        return (Path(attempt_dir) / RAW_FILE).exists()

    def normalize(self, *, attempt_id: str, attempt_dir: Path) -> NormalizeResult:
        attempt_dir = Path(attempt_dir)
        events_path = attempt_dir / RAW_FILE
        result = NormalizeResult()
        if not events_path.exists():
            result.trajectory = empty_trajectory(attempt_id)
            return result

        st = _ParseState()
        for lineno, event in _iter_events(events_path):
            if event is None or not isinstance(event, dict):
                result.record_error(lineno)
                continue
            etype = event.get("type")
            ev_ts = event.get("timestamp")
            if isinstance(ev_ts, str) and ev_ts:
                result.last_ts = ev_ts

            if "raw_line" in event and etype is None:
                result.record_error(lineno)
                continue

            try:
                self._apply_event(event, etype, lineno, attempt_id, st)
            except Exception:
                result.record_error(lineno)
                continue

        for anchor in st.call_order:
            call = st.calls[anchor]
            result.evidence.append(
                self._call_evidence(
                    attempt_id,
                    call,
                    st.model_hint,
                    st.session_id,
                    st.cli_version,
                )
            )

        agg_usage = st.result_usage
        agg_line = st.result_line
        agg_ts = st.result_ts
        agg_event_type = "result"
        if (
            _usage_completeness(st.snapshot_usage) > _usage_completeness(agg_usage)
            and st.snapshot_usage is not None
        ):
            agg_usage = st.snapshot_usage
            agg_line = st.snapshot_line
            agg_ts = st.snapshot_ts
            agg_event_type = "usage_update"

        if agg_usage is not None:
            result.evidence.append(
                self._aggregate_evidence(
                    attempt_id,
                    agg_usage,
                    agg_line,
                    agg_ts,
                    st.session_id,
                    producer_event_type=agg_event_type,
                )
            )

        if st.unresolved_parents:
            result.evidence.append(
                _parent_unresolved_evidence(
                    attempt_id,
                    st.unresolved_parents,
                    result.last_ts,
                )
            )

        trajectory = Trajectory(
            schema_version=TRAJECTORY_SCHEMA_VERSION,
            attempt_id=attempt_id,
            steps=tuple(st.steps),
            producer=PRODUCER_NAME,
        )
        v_errors = trajectory.validate()
        if v_errors:
            result.evidence.append(
                trajectory_validation_evidence(
                    attempt_id=attempt_id,
                    producer=PRODUCER_NAME,
                    parser_version=PARSER_VERSION,
                    errors=v_errors,
                    last_ts=result.last_ts,
                    raw_file=RAW_FILE,
                )
            )
        result.trajectory = trajectory_to_dict(trajectory)
        return result

    def _apply_event(
        self,
        event: dict[str, Any],
        etype: Any,
        lineno: int,
        attempt_id: str,
        st: _ParseState,
    ) -> None:
        ts = event.get("timestamp")
        subtype = event.get("subtype")

        if etype == "system" and subtype == "init":
            st.session_id = event.get("session_id") or st.session_id
            st.model_hint = strip_custom_local_prefix(event.get("model")) or st.model_hint
            st.cli_version = event.get("version") or st.cli_version
            return

        if etype == "system" and subtype == "usage_update":
            meta = event.get("_meta")
            turn_usage = meta.get("codebuddy.ai/turnUsage") if isinstance(meta, dict) else None
            if isinstance(turn_usage, dict):
                kind = turn_usage.get("kind")
                if kind == "snapshot":
                    total = turn_usage.get("total")
                    usage = total.get("usage") if isinstance(total, dict) else None
                    if isinstance(usage, dict) and (
                        _usage_completeness(usage) > _usage_completeness(st.snapshot_usage)
                    ):
                        st.snapshot_usage = usage
                        st.snapshot_line = lineno
                        st.snapshot_ts = ts
                elif kind == "stage" and st.call_order:
                    stage = turn_usage.get("stage")
                    usage = stage.get("usage") if isinstance(stage, dict) else None
                    if not isinstance(usage, dict):
                        stages = turn_usage.get("stages")
                        if isinstance(stages, list) and stages and isinstance(stages[-1], dict):
                            usage = stages[-1].get("usage")
                    if isinstance(usage, dict):
                        latest_call = st.calls[st.call_order[-1]]
                        if _usage_completeness(usage) > _usage_completeness(latest_call.usage):
                            latest_call.usage = usage
            return

        parent_tuid = event.get("parent_tool_use_id")
        cur_agent_id, cur_parent = _agent_of(parent_tuid, st)

        if etype == "assistant":
            message = event.get("message")
            if not isinstance(message, dict):
                raise ValueError("assistant.message 非 object")
            msg_id = message.get("id")
            if msg_id:
                anchor = f"{correlate.ANCHOR_PRODUCER_CALL}:{msg_id}"
                confidence, seq_no = "explicit", None
            else:
                seq_no = len([a for a in st.call_order if not st.calls[a].message_id])
                anchor = correlate.sequence_anchor(SOURCE_KIND, SOURCE_INSTANCE, seq_no)
                confidence = "inferred"

            row_turn_id = event.get(_TURN_ID_KEY)
            row_turn_index = event.get(_TURN_INDEX_KEY)
            call = st.calls.get(anchor)
            if call is None:
                call = _Call(
                    message_id=msg_id,
                    anchor=anchor,
                    confidence=confidence,
                    first_line=lineno,
                    last_line=lineno,
                    agent_id=cur_agent_id,
                    parent_agent_id=cur_parent,
                    turn_id=row_turn_id if isinstance(row_turn_id, str) else None,
                    turn_index=row_turn_index if isinstance(row_turn_index, int) else None,
                )
                call.seq_no = seq_no
                st.calls[anchor] = call
                st.call_order.append(anchor)
            elif call.turn_id is None and isinstance(row_turn_id, str):
                call.turn_id = row_turn_id
                if isinstance(row_turn_index, int):
                    call.turn_index = row_turn_index

            call.last_line = lineno
            call.observed_at = ts or call.observed_at
            call.model = strip_custom_local_prefix(message.get("model")) or call.model
            call.stop_reason = message.get("stop_reason") or call.stop_reason
            content = message.get("content")
            content = content if isinstance(content, list) else []
            raw_blocks = [c for c in content if isinstance(c, dict)]
            new_parts = _content_to_ir_parts(raw_blocks)
            _merge_content_parts(call, new_parts, raw_blocks)
            usage = message.get("usage")
            usage = usage if isinstance(usage, dict) else None
            if _usage_completeness(usage) > _usage_completeness(call.usage):
                call.usage = usage

            text_parts = [
                p for p in _content_to_ir_parts(content) if p.get("type") == "text"
            ]
            a_hash, a_bytes = hashing.part_semantic_hash(text_parts)
            st.step_seq += 1
            st.steps.append(
                TrajectoryStep(
                    step_id=ids.trajectory_step_id(
                        attempt_id=attempt_id,
                        step_anchor=f"{RAW_FILE}:{lineno}:assistant",
                    ),
                    sequence=st.step_seq,
                    timestamp=ts,
                    kind="assistant",
                    producer_event_refs=({"file": RAW_FILE, "line": lineno},),
                    logical_call_id=_lc(attempt_id, anchor),
                    content_hash=a_hash,
                    content_bytes=a_bytes,
                    agent_id="main",
                    parent_agent_id=None,
                )
            )
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    if block.get("name") in _SUBAGENT_TOOL_NAMES and block.get("id"):
                        _register_task_owner(st, str(block["id"]), cur_agent_id)
                    tc_hash, tc_bytes = hashing.part_semantic_hash([{
                        "type": "tool_call",
                        "name": block.get("name", ""),
                        "arguments": block.get("input"),
                    }])
                    st.step_seq += 1
                    st.steps.append(
                        TrajectoryStep(
                            step_id=ids.trajectory_step_id(
                                attempt_id=attempt_id,
                                step_anchor=f"{RAW_FILE}:{lineno}:tool_use:{block.get('id')}",
                            ),
                            sequence=st.step_seq,
                            timestamp=ts,
                            kind="tool_call",
                            producer_event_refs=({"file": RAW_FILE, "line": lineno},),
                            tool_call_id=block.get("id"),
                            tool_name=block.get("name"),
                            logical_call_id=_lc(attempt_id, anchor),
                            content_hash=tc_hash,
                            content_bytes=tc_bytes,
                            agent_id=cur_agent_id,
                            parent_agent_id=cur_parent,
                        )
                    )
            return

        if etype == "user":
            message = event.get("message")
            if not isinstance(message, dict):
                raise ValueError("user.message 非 object")
            content = message.get("content")
            content = content if isinstance(content, list) else []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    st.step_seq += 1
                    st.steps.append(
                        TrajectoryStep(
                            step_id=ids.trajectory_step_id(
                                attempt_id=attempt_id,
                                step_anchor=f"{RAW_FILE}:{lineno}:tool_result:{block.get('tool_use_id')}",
                            ),
                            sequence=st.step_seq,
                            timestamp=ts,
                            kind="tool_result",
                            producer_event_refs=({"file": RAW_FILE, "line": lineno},),
                            tool_call_id=block.get("tool_use_id"),
                            agent_id=cur_agent_id,
                            parent_agent_id=cur_parent,
                        )
                    )
            return

        if etype == "result":
            usage = event.get("usage")
            st.result_usage = (usage if isinstance(usage, dict) else None) or st.result_usage
            st.result_line = lineno
            st.result_ts = ts
            return

    def _call_evidence(
        self,
        attempt_id: str,
        call: _Call,
        model_hint: str | None,
        session_id: str | None,
        cli_version: str | None,
    ) -> NativeLlmCallEvidence:
        model = call.model or model_hint
        content_hash, _ = hashing.part_semantic_hash(call.content_parts)
        hash_domain = hashing.DOMAIN_SEMANTIC if content_hash else None
        response_summary = ResponseSummary(
            content_hash=content_hash,
            hash_domain=hash_domain,
            message_bytes=None,
            output_blocks=call.output_blocks,
        )
        request_summary = RequestSummary(
            model=model,
            message_count=None,
            message_bytes=None,
            system_hash=None,
            messages_hash=None,
            tools_hash=None,
            hash_domain=None,
        )
        payload = NativeLlmCallPayload(
            producer_call_id=call.message_id,
            model=model,
            call_role="main" if call.agent_id == "main" else "subagent",
            request_summary=request_summary,
            response_summary=response_summary,
            usage=_usage_payload(call.usage),
            finish_reason=call.stop_reason,
        )
        return NativeLlmCallEvidence(
            evidence_id=ids.evidence_id(
                attempt_id=attempt_id,
                source_kind=SOURCE_KIND,
                source_instance=SOURCE_INSTANCE,
                raw_ref=f"{RAW_FILE}:{call.first_line}",
                producer_id=call.anchor,
            ),
            attempt_id=attempt_id,
            phase="agent_run",
            source=EvidenceSource(
                kind=SOURCE_KIND,
                instance=SOURCE_INSTANCE,
                version=cli_version,
            ),
            producer=EvidenceProducer(
                name=PRODUCER_NAME,
                version=PARSER_VERSION,
                event_id=call.message_id,
            ),
            time=EvidenceTime(
                observed_at=call.observed_at or "",
                started_at=None,
                finished_at=call.observed_at,
            ),
            raw_ref=EvidenceRawRef(
                kind="events-jsonl",
                file=RAW_FILE,
                line=call.first_line,
            ),
            correlation_hints=CorrelationHints(
                producer_session_id=session_id,
                producer_call_id=call.message_id,
                model=model,
                sequence=call.seq_no,
            ),
            capabilities={"call_boundary": True},
            redaction=EvidenceRedaction(
                policy="metadata",
                status="applied",
                hash_algorithm="sha256",
                hash_domain=hash_domain,
            ),
            errors=[],
            extensions=_call_extensions(call),
            payload=payload,
        )

    def _aggregate_evidence(
        self,
        attempt_id: str,
        usage: dict[str, Any],
        line: int | None,
        ts: str | None,
        session_id: str | None,
        *,
        producer_event_type: str = "result",
    ) -> AggregateUsageEvidence:
        return AggregateUsageEvidence(
            evidence_id=ids.evidence_id(
                attempt_id=attempt_id,
                source_kind=SOURCE_KIND,
                source_instance=SOURCE_INSTANCE,
                raw_ref=f"{RAW_FILE}:{line}",
                producer_id="result-aggregate",
            ),
            attempt_id=attempt_id,
            phase="agent_run",
            source=EvidenceSource(kind=SOURCE_KIND, instance=SOURCE_INSTANCE),
            producer=EvidenceProducer(name=PRODUCER_NAME, version=PARSER_VERSION),
            time=EvidenceTime(observed_at=ts or "", started_at=None, finished_at=None),
            raw_ref=EvidenceRawRef(kind="events-jsonl", file=RAW_FILE, line=line),
            correlation_hints=CorrelationHints(producer_session_id=session_id),
            capabilities={},
            redaction=EvidenceRedaction(
                policy="metadata",
                status="applied",
                hash_algorithm=None,
                hash_domain=None,
            ),
            errors=[],
            extensions={},
            payload=AggregateUsagePayload(
                scope="attempt",
                usage=_usage_payload(usage),
                producer_event_type=producer_event_type,
            ),
        )
