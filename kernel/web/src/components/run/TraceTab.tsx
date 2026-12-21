import { useEffect, useMemo, useState } from 'react';
import { describeError, getAtif, getAttemptEvents } from '../../api/client';
import type { AtifPayload, AtifStep, AttemptEvent } from '../../api/types';
import { Badge } from '../Badges';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../StateMessage';
import {
  extractSteps,
  formatClock,
  isRunningStatus,
  messageText,
} from '../../lib/format';

interface TraceTabProps {
  runId: string;
  attemptId: string;
  attemptStatus: string;
}

type JsonRecord = Record<string, unknown>;

function asRecord(value: unknown): JsonRecord | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as JsonRecord)
    : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function firstString(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.length > 0) return value;
  }
  return '';
}

function asNumberish(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function durationLabel(...values: unknown[]): string {
  const ms = asNumberish(values.find((value) => asNumberish(value) !== null));
  if (ms === null) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
}

function safeStringify(value: unknown, spaces = 2): string {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return '';
    try {
      return JSON.stringify(JSON.parse(trimmed), null, spaces);
    } catch {
      return value;
    }
  }
  if (value === undefined || value === null) return '';
  try {
    return JSON.stringify(value, null, spaces) ?? '';
  } catch {
    return String(value);
  }
}

function argSummary(value: unknown): string {
  if (value === undefined || value === null || value === '') return '';
  const text = typeof value === 'string' ? value : safeStringify(value, 0);
  const compact = text.replace(/\s+/g, ' ').trim();
  return compact.length > 96 ? `${compact.slice(0, 96)}…` : compact;
}

function resultTextOf(record: JsonRecord | undefined): string {
  if (!record) return '';
  const raw =
    record.content ??
    record.output ??
    record.text ??
    record.result ??
    record.observation ??
    record.error;
  if (typeof raw === 'string') return raw;
  if (raw === undefined || raw === null) return '';
  return safeStringify(raw);
}

function isErrorResult(record: JsonRecord | undefined): boolean {
  if (!record) return false;
  const status = firstString(record.status).toLowerCase();
  if (record.is_error === true || record.ok === false) return true;
  if (status === 'error' || status === 'failed' || status === 'failure') return true;
  if (record.error_code || record.error) return true;
  return false;
}

function eventKind(event: AttemptEvent): string {
  return firstString(event.kind, event.raw?.type, event.type);
}

function eventRecord(event: AttemptEvent): JsonRecord {
  return asRecord(event.raw) ?? (event as unknown as JsonRecord);
}

function eventPayload(event: AttemptEvent): JsonRecord {
  const record = eventRecord(event);
  return (
    asRecord(record.payload) ??
    asRecord(record.data) ??
    asRecord(event.payload) ??
    record
  );
}

function eventTimestamp(event: AttemptEvent): string {
  const payload = eventPayload(event);
  const record = eventRecord(event);
  const stamp = firstString(
    event.timestamp,
    event.ts,
    payload.timestamp,
    payload.ts,
    record.ts,
  );
  if (stamp) return formatClock(stamp);
  const epoch = payload.time ?? record.time;
  if (typeof epoch === 'number' && Number.isFinite(epoch)) {
    return formatClock(new Date(epoch).toISOString());
  }
  return '';
}

// ---------------------------------------------------------------------------
// Unified timeline items
// ---------------------------------------------------------------------------

interface PromptItem {
  kind: 'prompt';
  key: string;
  text: string;
  at: string;
}

interface ThinkingItem {
  kind: 'thinking';
  key: string;
  text: string;
  at: string;
  turnId: string;
}

interface AssistantItem {
  kind: 'assistant';
  key: string;
  text: string;
  at: string;
  turnId: string;
}

interface ToolItem {
  kind: 'tool';
  key: string;
  callId: string;
  name: string;
  displayName: string;
  args: unknown;
  result: string;
  status: 'ok' | 'error' | 'running';
  duration: string;
  at: string;
  openByDefault: boolean;
}

interface CompactionItem {
  kind: 'compaction';
  key: string;
  tokens: number | null;
  at: string;
}

interface ContextItem {
  kind: 'context';
  key: string;
  title: string;
  contextKey: string;
  text: string;
  at: string;
}

type TraceItem =
  | PromptItem
  | ThinkingItem
  | AssistantItem
  | ToolItem
  | CompactionItem
  | ContextItem;

interface ParsedContextSnapshot {
  title: string;
  contextKey: string;
  content: string;
}

const CONTEXT_SNAPSHOT_RE =
  /<context_snapshot([^>]*)>([\s\S]*?)<\/context_snapshot>/g;

function parseXmlAttr(attrs: string, name: string): string {
  const match = new RegExp(`${name}\\s*=\\s*["']([^"']*)["']`).exec(attrs);
  return match ? match[1].trim() : '';
}

function extractContextSnapshots(text: string): {
  snapshots: ParsedContextSnapshot[];
  remainder: string;
} {
  if (!text.includes('<context_snapshot')) {
    return { snapshots: [], remainder: text };
  }
  const snapshots: ParsedContextSnapshot[] = [];
  const remainder = text
    .replace(CONTEXT_SNAPSHOT_RE, (_full, attrs: string, body: string) => {
      snapshots.push({
        title: parseXmlAttr(attrs, 'title'),
        contextKey: parseXmlAttr(attrs, 'key'),
        content: body.trim(),
      });
      return '';
    })
    .trim();
  return { snapshots, remainder };
}

function itemsFromSteps(steps: AtifStep[]): TraceItem[] {
  const items: TraceItem[] = [];
  let ordinal = 0;

  steps.forEach((step, index) => {
    const source = firstString(step.source).toLowerCase();
    const at = formatClock(firstString(step.timestamp));
    const text = messageText(step.message).trim();
    const reasoning =
      typeof step.reasoning_content === 'string' ? step.reasoning_content.trim() : '';
    const isSystemContext =
      source.includes('system') || source.includes('context');
    const isUser =
      !isSystemContext &&
      (source.includes('user') ||
        source.includes('human') ||
        source.includes('prompt'));
    const isToolSource =
      source.includes('tool') ||
      source.includes('observation') ||
      source.includes('function') ||
      source.includes('result');

    const { snapshots, remainder } = extractContextSnapshots(text);
    snapshots.forEach((snap, snapIndex) => {
      items.push({
        kind: 'context',
        key: `ctx-${step.step_id ?? index}-${snapIndex}`,
        title: snap.title,
        contextKey: snap.contextKey,
        text: snap.content,
        at,
      });
    });

    if (isSystemContext && remainder) {
      items.push({
        kind: 'context',
        key: `sys-${step.step_id ?? index}`,
        title: '系统上下文',
        contextKey: source,
        text: remainder,
        at,
      });
    } else if (isUser && remainder) {
      items.push({
        kind: 'prompt',
        key: `prompt-${step.step_id ?? index}`,
        text: remainder,
        at,
      });
    }

    if (reasoning) {
      items.push({
        kind: 'thinking',
        key: `thinking-${step.step_id ?? index}`,
        text: reasoning,
        at,
        turnId: '',
      });
    }

    if (remainder && !isUser && !isToolSource && !isSystemContext) {
      items.push({
        kind: 'assistant',
        key: `assistant-${step.step_id ?? index}`,
        text: remainder,
        at,
        turnId: '',
      });
    }

    const calls = asArray(step.tool_calls).map(asRecord).filter(
      (call): call is JsonRecord => call !== null,
    );
    const results = asArray(step.observation?.results)
      .map(asRecord)
      .filter((result): result is JsonRecord => result !== null);

    calls.forEach((call, callIndex) => {
      const fn = asRecord(call.function);
      const callId = firstString(call.id, call.tool_call_id, call.call_id);
      const args = fn?.arguments ?? call.arguments ?? call.input ?? call.parameters;
      const argsRecord = asRecord(args);
      const name = firstString(
        fn?.name,
        call.function_name,
        call.name,
        call.tool_name,
        call.tool,
      );
      const displayName = firstString(
        call.display_name,
        call.displayName,
        argsRecord?.description,
      );
      const matched =
        (callId
          ? results.find(
              (result) =>
                firstString(
                  result.tool_call_id,
                  result.source_call_id,
                  result.call_id,
                  result.id,
                ) === callId,
            )
          : undefined) ?? results[callIndex];
      const error = isErrorResult(matched);
      const result = resultTextOf(matched);
      items.push({
        kind: 'tool',
        key: `tool-${callId || ordinal++}`,
        callId,
        name,
        displayName,
        args,
        result,
        status: error ? 'error' : 'ok',
        duration: durationLabel(matched?.duration_ms, call.duration_ms),
        at,
        openByDefault: error,
      });
    });

    if (calls.length === 0 && results.length > 0) {
      const result = results[0];
      const error = isErrorResult(result);
      items.push({
        kind: 'tool',
        key: `result-${step.step_id ?? index}`,
        callId: firstString(result.tool_call_id, result.call_id),
        name: firstString(result.tool_name, result.name, '工具结果'),
        displayName: firstString(result.display_name),
        args: undefined,
        result: results.map(resultTextOf).filter(Boolean).join('\n\n'),
        status: error ? 'error' : 'ok',
        duration: durationLabel(result.duration_ms),
        at,
        openByDefault: error,
      });
    }
  });

  return items;
}

function aggregateEvents(events: AttemptEvent[]): TraceItem[] {
  const items: TraceItem[] = [];
  const tools = new Map<string, ToolItem>();
  const contextItems = new Map<string, ContextItem>();
  const assistantTurns = new Set<string>();
  const thinkingTurns = new Set<string>();
  let ordinal = 0;

  const upsertContext = (
    dedupeKey: string,
    title: string,
    contextKey: string,
    text: string,
    at: string,
  ) => {
    const trimmed = text.trim();
    const key = dedupeKey || contextKey || `ctx-${ordinal++}`;
    const existing = contextItems.get(key);
    if (existing) {
      if (trimmed && trimmed.length > existing.text.length) existing.text = trimmed;
      if (title && !existing.title) existing.title = title;
      if (contextKey && !existing.contextKey) existing.contextKey = contextKey;
      return;
    }
    const item: ContextItem = {
      kind: 'context',
      key,
      title,
      contextKey,
      text: trimmed,
      at,
    };
    contextItems.set(key, item);
    items.push(item);
  };

  const appendText = (
    kind: 'assistant' | 'thinking',
    text: string,
    turnId: string,
    at: string,
  ) => {
    if (!text) return;
    if (kind === 'assistant' && text.includes('<context_snapshot')) {
      const { snapshots, remainder } = extractContextSnapshots(text);
      snapshots.forEach((snap, idx) => {
        upsertContext(
          snap.contextKey || `${turnId || 'ctx'}-${idx}`,
          snap.title,
          snap.contextKey,
          snap.content,
          at,
        );
      });
      if (!remainder) return;
      text = remainder;
    }
    if (kind === 'assistant' && turnId) assistantTurns.add(turnId);
    if (kind === 'thinking' && turnId) thinkingTurns.add(turnId);
    const last = items[items.length - 1];
    if (
      last &&
      last.kind === kind &&
      (!turnId || !last.turnId || last.turnId === turnId)
    ) {
      last.text += text;
      if (!last.turnId && turnId) last.turnId = turnId;
      return;
    }
    items.push({
      kind,
      key: `${kind}-${ordinal++}`,
      text,
      turnId,
      at,
    });
  };

  const appendPrompt = (text: string, at: string) => {
    const { snapshots, remainder } = extractContextSnapshots(text);
    snapshots.forEach((snap, idx) => {
      upsertContext(
        snap.contextKey || `prompt-ctx-${idx}`,
        snap.title,
        snap.contextKey,
        snap.content,
        at,
      );
    });
    const trimmed = remainder.trim();
    if (!trimmed) return;
    if (items.some((item) => item.kind === 'prompt' && item.text === trimmed)) return;
    items.push({ kind: 'prompt', key: `prompt-${ordinal++}`, text: trimmed, at });
  };

  const upsertTool = (
    callId: string,
    name: string,
    displayName: string,
    args: unknown,
    at: string,
  ): ToolItem => {
    const key = callId || `tool-${ordinal++}`;
    const existing = tools.get(key);
    if (existing) {
      if (name && !existing.name) existing.name = name;
      if (displayName && !existing.displayName) existing.displayName = displayName;
      if (args !== undefined && args !== null && args !== '') existing.args = args;
      return existing;
    }
    const item: ToolItem = {
      kind: 'tool',
      key,
      callId,
      name,
      displayName,
      args,
      result: '',
      status: 'running',
      duration: '',
      at,
      openByDefault: false,
    };
    tools.set(key, item);
    items.push(item);
    return item;
  };

  const applyToolResult = (
    callId: string,
    name: string,
    displayName: string,
    result: string,
    error: boolean,
    duration: string,
    at: string,
  ) => {
    const key = callId || `tool-result-${ordinal++}`;
    const item = tools.get(key) ?? upsertTool(callId, name || '工具结果', displayName, undefined, at);
    item.result = result;
    item.status = error ? 'error' : 'ok';
    if (duration) item.duration = duration;
    if (error) item.openByDefault = true;
  };

  const handleBlock = (block: JsonRecord, turnId: string, at: string) => {
    const type = firstString(block.type, block.kind).toLowerCase();
    const content = firstString(block.content, block.text, block.delta);
    const callId = firstString(block.tool_call_id, block.id, block.call_id);
    const name = firstString(block.tool_name, block.name, block.function_name);
    const displayName = firstString(block.display_name, block.displayName);
    if (type === 'text' || type === 'assistant') {
      if (!turnId || !assistantTurns.has(turnId)) appendText('assistant', content, turnId, at);
      return;
    }
    if (type.includes('thinking') || type.includes('reasoning')) {
      if (!turnId || !thinkingTurns.has(turnId)) appendText('thinking', content, turnId, at);
      return;
    }
    if (type === 'tool_use' || type === 'tool_call' || type === 'function') {
      upsertTool(callId, name, displayName, content, at);
      return;
    }
    if (type === 'tool_result' || type === 'observation') {
      const parsed = asRecord(block.result) ?? asRecord(block.observation);
      applyToolResult(
        callId,
        name,
        displayName,
        content || resultTextOf(parsed ?? block),
        isErrorResult(block) || isErrorResult(parsed ?? undefined),
        durationLabel(block.duration_ms),
        at,
      );
    }
  };

  for (const event of events) {
    const record = eventRecord(event);
    const payload = eventPayload(event);
    const kind = eventKind(event) || firstString(record.role).toLowerCase();
    if (!kind) continue;
    const at = eventTimestamp(event);
    const turnId = firstString(
      payload.turn_id,
      payload.turnId,
      asRecord(payload.turn)?.id,
      asRecord(payload.turn)?.turn_id,
    );

    if (kind === 'task_started') {
      appendPrompt(firstString(payload.prompt, payload.text, payload.message), at);
      continue;
    }

    if (kind === 'llm:content:delta') {
      appendText(
        'assistant',
        firstString(payload.content, payload.text, payload.delta),
        turnId,
        at,
      );
      continue;
    }

    if (kind.includes('thinking') || kind.includes('reasoning')) {
      appendText(
        'thinking',
        firstString(payload.content, payload.text, payload.delta),
        turnId,
        at,
      );
      continue;
    }

    if (kind === 'llm:tool_call:created') {
      const callId = firstString(payload.id, payload.tool_call_id, payload.call_id);
      const fn = asRecord(payload.function);
      const name = firstString(fn?.name, payload.name, payload.tool_name);
      const displayName = firstString(payload.display_name, payload.displayName);
      const fragment = firstString(fn?.arguments, payload.arguments, payload.arguments_delta);
      upsertTool(callId, name, displayName, fragment, at);
      continue;
    }

    if (kind === 'turn:snapshot' || kind === 'turn:end' || kind === 'turn:events') {
      const turn = asRecord(payload.turn) ?? payload;
      const turnKind = firstString(turn.kind, record.kind).toLowerCase();
      const turnRole = firstString(turn.role, record.role).toLowerCase();
      const blockTurnId = firstString(turn.id, turn.turn_id, record.id, turnId);
      if (turnKind === 'context' || turnRole === 'system') {
        const msg = asRecord(record.message) ?? asRecord(turn.message);
        const dataRec = asRecord(record.data) ?? asRecord(turn.data);
        const displayRec = asRecord(dataRec?.display);
        const rawText = firstString(
          turn.context_content,
          msg?.content,
          turn.display_summary,
        );
        const { snapshots, remainder } = extractContextSnapshots(rawText);
        const title = firstString(
          snapshots[0]?.title,
          turn.display_title,
          displayRec?.title,
          turn.context_name,
          dataRec?.contribution_name,
        );
        const contextKey = firstString(
          snapshots[0]?.contextKey,
          turn.context_key,
          dataRec?.contribution_name,
        );
        const body = snapshots.length > 0
          ? snapshots.map((s) => s.content).filter(Boolean).join('\n\n')
          : remainder;
        upsertContext(blockTurnId || contextKey, title, contextKey, body, at);
        continue;
      }
      for (const rawBlock of asArray(turn.blocks)) {
        const block = asRecord(rawBlock);
        if (block) handleBlock(block, blockTurnId, at);
      }
      continue;
    }

    if (
      kind === 'assistant' ||
      kind === 'assistant/message' ||
      kind === 'user' ||
      kind === 'item.completed' ||
      payload.part
    ) {
      // Claude Code: {type:"assistant"|"user", message:{content:[...]}}
      const message = asRecord(payload.message) ?? asRecord(record.message);
      if (message) {
        for (const rawBlock of asArray(message.content)) {
          const block = asRecord(rawBlock);
          if (!block) continue;
          if (
            kind === 'user' &&
            firstString(block.type, block.kind).toLowerCase() !== 'tool_result'
          ) {
            continue;
          }
          handleBlock(block, turnId, at);
        }
        continue;
      }

      // opencode / MiMo: {type:"text", part:{type:"text"|"reasoning"|"tool", ...}}
      const part = asRecord(payload.part) ?? asRecord(record.part);
      if (part) {
        const partType = firstString(part.type).toLowerCase();
        if (partType === 'text') {
          const text = firstString(part.text, part.content);
          appendText('assistant', text, turnId, at);
        } else if (partType === 'reasoning' || partType === 'thinking') {
          const text = firstString(part.text, part.content);
          appendText('thinking', text, turnId, at);
        } else if (partType === 'tool') {
          const state = asRecord(part.state) ?? {};
          const callId = firstString(part.callID, part.callId, part.id);
          const name = firstString(part.tool, part.name, '工具调用');
          const status = firstString(state.status).toLowerCase();
          const tool = upsertTool(
            callId,
            name,
            firstString(part.display_name),
            state.input,
            at,
          );
          if (status === 'completed' || status === 'success') {
            applyToolResult(
              callId,
              name,
              '',
              safeStringify(state.output ?? state.result),
              false,
              durationLabel(state.duration_ms),
              at,
            );
          } else if (status === 'error' || status === 'failed') {
            applyToolResult(
              callId,
              name,
              '',
              safeStringify(state.error ?? state.output),
              true,
              durationLabel(state.duration_ms),
              at,
            );
          } else {
            tool.status = 'running';
            tool.openByDefault = true;
          }
        }
        continue;
      }

      // Codex: {type:"item.completed", item:{type:"command_execution"|...}}
      const item = asRecord(payload.item) ?? asRecord(record.item);
      if (item) {
        const itemType = firstString(item.type, item.item_type).toLowerCase();
        if (itemType.includes('message') || itemType === 'agent_message') {
          appendText(
            'assistant',
            firstString(item.text, item.content, item.message),
            turnId,
            at,
          );
        } else if (itemType.includes('reasoning') || itemType.includes('thinking')) {
          appendText(
            'thinking',
            firstString(item.text, item.content),
            turnId,
            at,
          );
        } else if (itemType.includes('command') || itemType.includes('tool') || itemType.includes('file')) {
          const name =
            itemType.startsWith('command')
              ? 'Bash'
              : firstString(item.name, item.tool, '工具调用');
          const callId = firstString(item.id, item.call_id, item.callId);
          const tool = upsertTool(
            callId,
            name,
            '',
            item.command ?? item.arguments ?? item.input ?? item.changes,
            at,
          );
          const output = firstString(
            item.output,
            item.aggregated_output,
            item.result,
            item.text,
          );
          if (output) {
            applyToolResult(callId, name, '', output, isErrorResult(item), '', at);
          } else {
            tool.status = 'running';
          }
        }
        continue;
      }

      // Kimi Code: {"role":"assistant","content":"..."} (no structured type)
      if (kind !== 'user') {
        const directText = firstString(payload.content, payload.text, record.content);
        if (directText) appendText('assistant', directText, turnId, at);
      }
      continue;
    }

    if (
      kind === 'tool_call' ||
      kind === 'tool_result' ||
      kind === 'tool/call' ||
      kind === 'tool/result'
    ) {
      const message = asRecord(payload.message);
      const messageBlock = asRecord(asArray(message?.content)[0]);
      const callId = firstString(
        payload.callId,
        payload.id,
        payload.tool_call_id,
        payload.call_id,
        messageBlock?.toolCallId,
        messageBlock?.tool_call_id,
      );
      const name = firstString(
        payload.name,
        payload.tool_name,
        messageBlock?.name,
        '工具调用',
      );
      const displayName = firstString(payload.display_name, payload.displayName);
      const args = payload.arguments ?? payload.input;
      const tool = upsertTool(callId, name, displayName, args, at);
      const output = firstString(
        payload.output,
        payload.result,
        payload.error,
        payload.message,
        messageBlock?.content,
        messageBlock?.text,
      );
      const error =
        isErrorResult(payload) ||
        payload.ok === false ||
        messageBlock?.isError === true;
      if (output) {
        applyToolResult(callId, name, displayName, output, error, durationLabel(payload.duration_ms), at);
      } else if (kind === 'tool_result' || kind === 'tool/result') {
        applyToolResult(callId, name, displayName, '', error, durationLabel(payload.duration_ms), at);
      } else {
        tool.status = error ? 'error' : tool.status;
      }
      continue;
    }

    if (kind.includes('compaction') || kind.includes('context_compact') || kind.includes('compress')) {
      items.push({
        kind: 'compaction',
        key: `compaction-${ordinal++}`,
        tokens: asNumberish(
          payload.tokens_before ?? payload.tokensBefore ?? payload.tokens ?? payload.total_tokens,
        ),
        at,
      });
      continue;
    }

    if (kind === 'file_written') {
      const path = firstString(payload.path, payload.file);
      if (path) {
        const callId = `file-${path}`;
        const tool = upsertTool(callId, 'Write', '写入文件', { path }, at);
        applyToolResult(callId, 'Write', '写入文件', `已写入 ${path}`, false, '', at);
        tool.openByDefault = false;
      }
    }
  }

  return items;
}

// ---------------------------------------------------------------------------
// Presentation
// ---------------------------------------------------------------------------

function estimateTokens(text: string): number {
  if (!text) return 0;
  let cjk = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (
      (code >= 0x3400 && code <= 0x9fff) ||
      (code >= 0xf900 && code <= 0xfaff) ||
      (code >= 0x3000 && code <= 0x303f) ||
      (code >= 0xff00 && code <= 0xffef)
    ) {
      cjk += 1;
    }
  }
  const nonCjk = text.length - cjk;
  return Math.max(1, Math.ceil(cjk * 0.7 + nonCjk * 0.25));
}

function ToolCard({ item }: { item: ToolItem }) {
  const argsText = safeStringify(item.args);
  const argsTokens = estimateTokens(argsText);
  const resultTokens = estimateTokens(item.result);
  const totalTokens = argsTokens + resultTokens;
  const error = item.status === 'error';
  const running = item.status === 'running';
  return (
    <details
      className={`rd-tool${error ? ' is-error' : ''}${running ? ' is-running' : ''}`}
      open={item.openByDefault || error}
      id={item.callId || undefined}
    >
      <summary>
        <div className="rd-tool-left">
          <span
            className={`rd-tool-state ${error ? 'is-err' : running ? 'is-run' : 'is-ok'}`}
            aria-hidden="true"
          >
            {error ? '✕' : running ? '◌' : '✓'}
          </span>
          <span className="rd-tool-title">
            {item.displayName ? `${item.displayName}${item.name ? ' · ' : ''}` : item.name ? '工具调用 · ' : '工具调用'}
            {item.name ? (
              <span className="mono" style={{ fontWeight: 500 }}>
                {item.name}
              </span>
            ) : null}
          </span>
          {argSummary(item.args) ? (
            <span className="rd-tool-arg-inline">{argSummary(item.args)}</span>
          ) : null}
        </div>
        <div className="rd-tool-right">
          {totalTokens > 0 ? (
            <span className="mono">约 {totalTokens.toLocaleString()} tokens</span>
          ) : null}
          {item.duration ? <span className="mono">{item.duration}</span> : null}
          {item.at ? <span className="mono">{item.at}</span> : null}
        </div>
      </summary>
      <div className="rd-tool-body">
        <div className="rd-tool-pane">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
            <span className="rd-tool-pane-label">调用参数</span>
            {argsTokens > 0 ? (
              <span className="xs muted mono">约 {argsTokens.toLocaleString()} tokens</span>
            ) : null}
          </div>
          <pre className="rd-pre">{argsText || '（无参数）'}</pre>
        </div>
        <div className="rd-tool-pane">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
            <span className="rd-tool-pane-label">
              {error ? '错误详情' : running ? '实时输出流' : '返回结果'}
            </span>
            {resultTokens > 0 ? (
              <span className="xs muted mono">约 {resultTokens.toLocaleString()} tokens</span>
            ) : null}
          </div>
          <pre className={`rd-pre${error ? ' is-err' : ''}`}>
            {item.result || (running ? '等待工具返回…' : '（无返回结果）')}
          </pre>
        </div>
      </div>
    </details>
  );
}

function TraceItemView({ item }: { item: TraceItem }) {
  if (item.kind === 'prompt') {
    const tokens = estimateTokens(item.text);
    return (
      <div className="rd-prompt">
        <div className="rd-prompt-head">
          <span className="rd-role" style={{ color: 'var(--ac)' }}>
            任务输入 (Prompt)
          </span>
          <span className="small muted mono">
            {tokens > 0 ? `约 ${tokens.toLocaleString()} tokens` : ''}
            {tokens > 0 && item.at ? ' · ' : ''}
            {item.at}
          </span>
        </div>
        <p className="rd-prompt-text">{item.text}</p>
      </div>
    );
  }

  if (item.kind === 'thinking') {
    const summary = item.text.replace(/\s+/g, ' ').slice(0, 70);
    const tokens = estimateTokens(item.text);
    return (
      <details className="rd-thinking">
        <summary>
          <span className="rd-thinking-preview">
            <span aria-hidden="true">💭</span>
            <span className="truncate">思考过程{summary ? ` · ${summary}` : ''}</span>
          </span>
          <span className="small muted mono">
            {tokens > 0 ? `约 ${tokens.toLocaleString()} tokens · ` : ''}
            {item.at ? `${item.at} · ` : ''}
            点击展开
          </span>
        </summary>
        <div className="rd-thinking-body">{item.text}</div>
      </details>
    );
  }

  if (item.kind === 'assistant') {
    const tokens = estimateTokens(item.text);
    return (
      <article className="rd-assistant">
        <div className="rd-assistant-head">
          <span className="rd-role">助手输出</span>
          <span className="small muted mono">
            {tokens > 0 ? `约 ${tokens.toLocaleString()} tokens` : ''}
            {tokens > 0 && item.at ? ' · ' : ''}
            {item.at}
          </span>
        </div>
        <div className="rd-prose">{item.text}</div>
      </article>
    );
  }

  if (item.kind === 'compaction') {
    return (
      <div className="rd-milestone">
        <span className="rd-milestone-pill">
          ◈ 上下文压缩
          {item.tokens !== null ? ` · ${item.tokens.toLocaleString()} tokens` : ''}
          {item.at ? ` · ${item.at}` : ''}
        </span>
      </div>
    );
  }

  if (item.kind === 'context') {
    const label = item.title || item.contextKey || 'context_snapshot';
    const charCount = item.text.length;
    const tokenCount = estimateTokens(item.text);
    return (
      <details className="rd-thinking" data-testid="context-snapshot">
        <summary>
          <span className="rd-thinking-preview">
            <span aria-hidden="true">📋</span>
            <span className="truncate">
              系统上下文 · {label}
              {charCount > 0
                ? ` (${charCount.toLocaleString()} 字符 · 约 ${tokenCount.toLocaleString()} tokens)`
                : ''}
            </span>
          </span>
          <span className="small muted mono">{item.at ? `${item.at} · ` : ''}点击展开</span>
        </summary>
        <div className="rd-thinking-body">
          <pre className="rd-pre">{item.text || '（无内容）'}</pre>
        </div>
      </details>
    );
  }

  return <ToolCard item={item} />;
}

function ContextGroupView({ items }: { items: ContextItem[] }) {
  if (items.length === 1) {
    return <TraceItemView item={items[0]} />;
  }
  const labels = items
    .map((item) => item.title || item.contextKey || 'snapshot')
    .filter(Boolean);
  const preview =
    labels.length > 3
      ? `${labels.slice(0, 3).join('、')} 等 ${labels.length} 项`
      : labels.join('、');
  const totalChars = items.reduce((sum, item) => sum + item.text.length, 0);
  const totalTokens = items.reduce((sum, item) => sum + estimateTokens(item.text), 0);
  const firstAt = items[0]?.at ?? '';
  return (
    <details className="rd-thinking" data-testid="context-snapshot-group">
      <summary>
        <span className="rd-thinking-preview">
          <span aria-hidden="true">📋</span>
          <span className="truncate">
            系统上下文快照 ({items.length} 项{preview ? ` · ${preview}` : ''}
            {totalChars > 0
              ? ` · ${totalChars.toLocaleString()} 字符 · 约 ${totalTokens.toLocaleString()} tokens`
              : ''}
            )
          </span>
        </span>
        <span className="small muted mono">{firstAt ? `${firstAt} · ` : ''}点击展开</span>
      </summary>
      <div className="rd-thinking-body" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {items.map((item, idx) => (
          <TraceItemView key={`${item.key}-${idx}`} item={item} />
        ))}
      </div>
    </details>
  );
}

type RenderEntry =
  | { grouped: false; item: TraceItem }
  | { grouped: true; items: ContextItem[] };

function groupConsecutiveContexts(items: TraceItem[]): RenderEntry[] {
  const entries: RenderEntry[] = [];
  for (const item of items) {
    if (item.kind === 'context') {
      const prev = entries[entries.length - 1];
      if (prev && prev.grouped) {
        prev.items.push(item);
      } else {
        entries.push({ grouped: true, items: [item] });
      }
    } else {
      entries.push({ grouped: false, item });
    }
  }
  return entries;
}

export function TraceTab({ runId, attemptId, attemptStatus }: TraceTabProps) {
  const [steps, setSteps] = useState<AtifStep[]>([]);
  const [atifStatus, setAtifStatus] = useState('loading');
  const [atifReason, setAtifReason] = useState<string | null>(null);
  const [atifError, setAtifError] = useState<string | null>(null);
  const [events, setEvents] = useState<AttemptEvent[]>([]);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [eventsLoading, setEventsLoading] = useState(true);
  const [showRaw, setShowRaw] = useState(false);
  const [filter, setFilter] = useState<'all' | 'tools' | 'outputs'>('all');

  const running = isRunningStatus(attemptStatus);

  useEffect(() => {
    let active = true;
    setAtifStatus('loading');
    setAtifError(null);
    setAtifReason(null);
    setSteps([]);
    void getAtif(runId, attemptId)
      .then((payload) => {
        if (!active) return;
        const record = (payload ?? {}) as AtifPayload;
        setSteps(extractSteps(payload));
        setAtifStatus(record.status ?? 'ok');
        setAtifReason(record.reason ?? null);
      })
      .catch((error: unknown) => {
        if (!active) return;
        setAtifStatus('error');
        setAtifError(describeError(error));
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId]);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setInterval> | null = null;

    const load = () => {
      void getAttemptEvents(runId, attemptId)
        .then((next) => {
          if (!active) return;
          setEvents(next);
          setEventsError(null);
        })
        .catch((error: unknown) => {
          if (!active) return;
          setEventsError(describeError(error));
        })
        .finally(() => {
          if (active) setEventsLoading(false);
        });
    };

    setEventsLoading(true);
    load();
    if (running) timer = setInterval(load, 2500);

    return () => {
      active = false;
      if (timer) clearInterval(timer);
    };
  }, [runId, attemptId, running]);

  const stepItems = useMemo(() => itemsFromSteps(steps), [steps]);
  const eventItems = useMemo(() => aggregateEvents(events), [events]);
  // Completed attempts prefer the canonical ATIF trajectory; live attempts use
  // the polled raw event stream until ATIF finalizes.
  const items = stepItems.length > 0 && !running ? stepItems : eventItems;
  const visibleItems = items.filter((item) => {
    if (filter === 'tools') return item.kind === 'tool';
    if (filter === 'outputs') {
      return item.kind === 'prompt' || item.kind === 'assistant' || item.kind === 'thinking';
    }
    return true;
  });
  const renderEntries = useMemo(
    () => groupConsecutiveContexts(visibleItems),
    [visibleItems],
  );
  const toolCount = items.filter((item) => item.kind === 'tool').length;
  const outputCount = items.filter(
    (item) => item.kind === 'prompt' || item.kind === 'assistant' || item.kind === 'thinking',
  ).length;

  return (
    <div className="rd-stack">
      <section className="rd-panel">
        {running ? (
          <div className="rd-live-banner">
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span className="rd-spinner" style={{ width: 15, height: 15 }} aria-hidden="true" />
              <span>
                <strong>实时执行流</strong> · 正在接收 Agent 事件，页面每 2.5 秒自动刷新
              </span>
            </div>
            <span className="xs mono muted">自动刷新中</span>
          </div>
        ) : null}

        <div className="rd-trace-toolbar">
          <div className="rd-filter-group" role="group" aria-label="执行步骤筛选">
            <button
              type="button"
              className={`rd-filter-pill${filter === 'all' ? ' is-active' : ''}`}
              onClick={() => setFilter('all')}
            >
              全部
            </button>
            <button
              type="button"
              className={`rd-filter-pill${filter === 'tools' ? ' is-active' : ''}`}
              onClick={() => setFilter('tools')}
            >
              仅工具调用 ({toolCount})
            </button>
            <button
              type="button"
              className={`rd-filter-pill${filter === 'outputs' ? ' is-active' : ''}`}
              onClick={() => setFilter('outputs')}
            >
              仅对话输出 ({outputCount})
            </button>
          </div>
          <label className="small muted rd-raw-toggle">
            <input
              type="checkbox"
              checked={showRaw}
              onChange={(event) => setShowRaw(event.target.checked)}
            />
            显示原始事件
          </label>
        </div>

        {!running && atifReason && stepItems.length === 0 ? (
          <Notice tone="warn">{atifReason}</Notice>
        ) : null}
        {!running && atifError && stepItems.length === 0 && eventItems.length === 0 ? (
          <ErrorNotice message={atifError} />
        ) : null}

        {renderEntries.length > 0 ? (
          <div className="rd-timeline">
            {renderEntries.map((entry, index) =>
              entry.grouped ? (
                <ContextGroupView key={`ctx-group-${index}`} items={entry.items} />
              ) : (
                <TraceItemView
                  key={`${entry.item.kind}-${entry.item.key}-${index}`}
                  item={entry.item}
                />
              ),
            )}
          </div>
        ) : running || eventsLoading || atifStatus === 'loading' ? (
          <LoadingState label="正在接收执行事件…" />
        ) : (
          <EmptyState
            title="暂无执行过程"
            detail={
              eventsError
                ? describeError(eventsError)
                : '该 Attempt 没有可用的轨迹或事件记录。'
            }
          />
        )}
      </section>

      {showRaw ? (
        <section className="rd-panel" data-testid="raw-events">
          <div className="rd-panel-head">
            <h2 className="rd-panel-title">原始事件</h2>
            <Badge tone="neutral">{events.length}</Badge>
            <span className="small muted mono">attempt {attemptId}</span>
          </div>
          {events.length === 0 ? (
            <p className="small muted">
              {eventsError ? `事件读取失败：${eventsError}` : '暂无原始事件。'}
            </p>
          ) : (
            <ul className="rd-raw-events">
              {events.map((event, index) => (
                <li key={`raw-${index}`} className="rd-raw-event">
                  <details>
                    <summary>
                      <span className="mono rd-raw-event-kind">
                        {eventKind(event) || `event ${index + 1}`}
                      </span>
                      {eventTimestamp(event) ? (
                        <span className="small muted mono">{eventTimestamp(event)}</span>
                      ) : null}
                    </summary>
                    <JsonView value={event} />
                  </details>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}
    </div>
  );
}