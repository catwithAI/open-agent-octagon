import { useEffect, useMemo, useState } from 'react';
import { describeError, getAtif, getAttemptEvents } from '../../api/client';
import type { AtifPayload, AtifStep, AttemptEvent } from '../../api/types';
import { Badge } from '../Badges';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../StateMessage';
import { extractSteps, formatTime, isRunningStatus, messageText } from '../../lib/format';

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

// ---------------------------------------------------------------------------
// Event stream aggregation
// ---------------------------------------------------------------------------

function eventKind(event: AttemptEvent): string {
  return firstString(event.kind, event.raw?.type, event.type);
}

function eventPayload(event: AttemptEvent): JsonRecord {
  return asRecord(event.raw?.payload) ?? asRecord(event.payload) ?? {};
}

function eventTimestamp(event: AttemptEvent): string {
  const payload = eventPayload(event);
  const stamp = firstString(
    event.timestamp,
    event.ts,
    payload.timestamp,
    payload.ts,
    event.raw?.timestamp,
  );
  if (!stamp) return '';
  const formatted = formatTime(stamp);
  return formatted === '—' ? '' : formatted;
}

type StreamItem =
  | { key: string; kind: 'assistant'; text: string; turnId: string; at: string }
  | { key: string; kind: 'thinking'; text: string; turnId: string; at: string }
  | {
      key: string;
      kind: 'tool';
      callId: string;
      name: string;
      displayName: string;
      args: string;
      at: string;
    }
  | { key: string; kind: 'compaction'; tokensBefore: number | null; at: string };

/**
 * Fold Blade Agent / CLI events into readable timeline items:
 * consecutive content deltas become one prose card, consecutive thinking deltas
 * one collapsible card, streamed tool_call fragments one tool card per call id.
 * Housekeeping events (log:retract, turn:snapshot, …) never reach this view.
 */
function aggregateEvents(events: AttemptEvent[]): StreamItem[] {
  const items: StreamItem[] = [];
  const tools = new Map<string, Extract<StreamItem, { kind: 'tool' }>>();
  let ordinal = 0;

  const appendText = (kind: 'assistant' | 'thinking', text: string, turnId: string, at: string) => {
    if (!text) return;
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
    items.push({ key: `${kind}-${ordinal++}`, kind, text, turnId, at });
  };

  for (const event of events) {
    const kind = eventKind(event);
    if (!kind) continue;
    const payload = eventPayload(event);
    const turnId = firstString(payload.turn_id, payload.turnId);
    const at = eventTimestamp(event);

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
      const fragment = firstString(
        fn?.arguments,
        payload.arguments,
        payload.arguments_delta,
      );
      const existing = callId ? tools.get(callId) : undefined;
      if (existing) {
        existing.args += fragment;
        if (!existing.name) existing.name = name;
        if (!existing.displayName) existing.displayName = displayName;
      } else {
        const item: StreamItem = {
          key: `tool-${callId || ordinal++}`,
          kind: 'tool',
          callId,
          name,
          displayName,
          args: fragment,
          at,
        };
        if (callId) tools.set(callId, item);
        items.push(item);
      }
      continue;
    }

    if (kind === 'compaction:start') {
      items.push({
        key: `compaction-${ordinal++}`,
        kind: 'compaction',
        tokensBefore: asNumberish(payload.tokens_before ?? payload.tokensBefore),
        at,
      });
      continue;
    }
  }

  return items;
}

// ---------------------------------------------------------------------------
// Shared presentation
// ---------------------------------------------------------------------------

function ArgumentView({ value }: { value: unknown }) {
  if (value === undefined || value === null || value === '') return null;
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return null;
    try {
      return <JsonView value={JSON.parse(trimmed) as unknown} />;
    } catch {
      return <pre className="code-block">{value}</pre>;
    }
  }
  return <JsonView value={value} />;
}

function resultContent(result: JsonRecord): string {
  const raw = result.content ?? result.output ?? result.text ?? result.result ?? result.observation;
  if (typeof raw === 'string') return raw;
  if (raw === undefined || raw === null) return '';
  try {
    return JSON.stringify(raw, null, 2) ?? '';
  } catch {
    return String(raw);
  }
}

/** ATIF role → plain Chinese speaker label. */
function stepRole(step: AtifStep): { label: string; className: string } {
  const source = firstString(step.source).toLowerCase();
  if (source.includes('user') || source.includes('human')) {
    return { label: '用户', className: 'role-user' };
  }
  if (
    source.includes('tool') ||
    source.includes('observation') ||
    source.includes('function') ||
    source.includes('result')
  ) {
    return { label: '工具', className: 'role-tool' };
  }
  if (source.includes('system')) {
    return { label: '系统', className: 'role-system' };
  }
  return { label: '助手', className: 'role-assistant' };
}

function findResult(
  call: JsonRecord,
  results: JsonRecord[],
  index: number,
): JsonRecord | undefined {
  const callId = firstString(call.id, call.tool_call_id, call.call_id);
  if (callId) {
    const match = results.find(
      (result) =>
        firstString(result.tool_call_id, result.call_id, result.id) === callId,
    );
    if (match) return match;
  }
  return results[index];
}

function ToolCallCard({
  call,
  result,
  label,
  name,
  args,
}: {
  call?: JsonRecord;
  result?: JsonRecord;
  label: string;
  name: string;
  args: unknown;
}) {
  const content = result ? resultContent(result) : '';
  return (
    <div className="tool-call-card">
      <div className="tool-call-head">
        <span className="tool-call-label">{label}</span>
        <span className="mono tool-call-name">{name || '未知工具'}</span>
        {call && typeof call.id === 'string' ? (
          <span className="small muted mono">{call.id}</span>
        ) : null}
      </div>
      {args !== undefined && args !== null && args !== '' ? (
        <details className="exec-details">
          <summary>参数</summary>
          <div className="tool-call-body">
            <ArgumentView value={args} />
          </div>
        </details>
      ) : null}
      {content ? (
        <details className="exec-details">
          <summary>观测结果</summary>
          <div className="exec-thinking">{content}</div>
        </details>
      ) : null}
    </div>
  );
}

function StepCard({ step, index }: { step: AtifStep; index: number }) {
  const role = stepRole(step);
  const text = messageText(step.message).trim();
  const reasoning =
    typeof step.reasoning_content === 'string' ? step.reasoning_content.trim() : '';
  const modelName = firstString(step.model_name);
  const timestamp = firstString(step.timestamp);
  const calls = Array.isArray(step.tool_calls) ? step.tool_calls : [];
  const rawResults = step.observation?.results;
  const results = Array.isArray(rawResults)
    ? rawResults.map((item) => asRecord(item)).filter((item): item is JsonRecord => item !== null)
    : [];

  return (
    <article className="exec-step">
      <header className="exec-head">
        <span className={`role-chip ${role.className}`}>{role.label}</span>
        {timestamp ? (
          <span className="small muted">{formatTime(timestamp)}</span>
        ) : null}
        {modelName ? (
          <span className="model-chip mono" title={modelName}>
            {modelName}
          </span>
        ) : null}
        <span className="small muted mono exec-step-id">#{step.step_id ?? index + 1}</span>
      </header>

      {text ? <p className="exec-prose">{text}</p> : null}

      {reasoning ? (
        <details className="exec-details">
          <summary>思考过程</summary>
          <div className="exec-thinking">{reasoning}</div>
        </details>
      ) : null}

      {calls.map((rawCall, callIndex) => {
        const call = asRecord(rawCall) ?? {};
        const fn = asRecord(call.function);
        const name = firstString(fn?.name, call.name, call.tool_name, call.tool);
        const args = fn?.arguments ?? call.arguments ?? call.input ?? call.parameters;
        return (
          <ToolCallCard
            key={`${firstString(call.id, call.tool_call_id) || callIndex}`}
            call={call}
            result={findResult(call, results, callIndex)}
            label="工具调用"
            name={name}
            args={args}
          />
        );
      })}

      {calls.length === 0 && results.length > 0 ? (
        <details className="exec-details">
          <summary>观测结果</summary>
          <div className="exec-thinking">
            {results.map((result) => resultContent(result)).filter(Boolean).join('\n\n')}
          </div>
        </details>
      ) : null}
    </article>
  );
}

function EventStreamItem({ item }: { item: StreamItem }) {
  if (item.kind === 'assistant') {
    return (
      <article className="exec-step">
        <header className="exec-head">
          <span className="role-chip role-assistant">助手</span>
          {item.at ? <span className="small muted">{item.at}</span> : null}
        </header>
        <p className="exec-prose">{item.text}</p>
      </article>
    );
  }

  if (item.kind === 'thinking') {
    return (
      <article className="exec-step exec-step-compact">
        <details className="exec-details">
          <summary>思考过程</summary>
          <div className="exec-thinking">{item.text}</div>
        </details>
      </article>
    );
  }

  if (item.kind === 'tool') {
    const title = [item.displayName, item.name].filter(Boolean).join(' · ');
    return (
      <ToolCallCard
        label="工具调用"
        name={title}
        args={item.args}
      />
    );
  }

  return (
    <div className="milestone">
      <span className="milestone-dot" aria-hidden="true" />
      <span>上下文压缩</span>
      {item.tokensBefore !== null ? (
        <span className="small muted mono">tokens_before {item.tokensBefore}</span>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab
// ---------------------------------------------------------------------------

export function TraceTab({ runId, attemptId, attemptStatus }: TraceTabProps) {
  const [steps, setSteps] = useState<AtifStep[]>([]);
  const [atifStatus, setAtifStatus] = useState('loading');
  const [atifReason, setAtifReason] = useState<string | null>(null);
  const [atifError, setAtifError] = useState<string | null>(null);
  const [events, setEvents] = useState<AttemptEvent[]>([]);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [showRaw, setShowRaw] = useState(false);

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

  // Live view: poll the raw event stream while the attempt is running.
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
        });
    };

    load();
    if (running) timer = setInterval(load, 2500);

    return () => {
      active = false;
      if (timer) clearInterval(timer);
    };
  }, [runId, attemptId, running]);

  const items = useMemo(() => aggregateEvents(events), [events]);
  const hasSteps = steps.length > 0;
  const hasItems = items.length > 0;

  return (
    <div className="stack-sm">
      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">执行过程</h2>
          <div className="inline-actions">
            {running ? (
              <span className="live-indicator">
                <span className="live-dot" aria-hidden="true" />
                实时刷新中…
              </span>
            ) : (
              <Badge tone="neutral">执行已结束</Badge>
            )}
            <span className="small muted mono">attempt {attemptId}</span>
            <label className="small muted raw-toggle">
              <input
                type="checkbox"
                checked={showRaw}
                onChange={(event) => setShowRaw(event.target.checked)}
              />
              显示原始事件
            </label>
          </div>
        </div>

        {!running && atifReason ? <Notice tone="warn">{atifReason}</Notice> : null}
        {!running && atifError && !hasSteps && !hasItems ? (
          <ErrorNotice message={atifError} />
        ) : null}

        {hasSteps ? (
          <div className="exec-stream">
            {steps.map((step, index) => (
              <StepCard key={String(step.step_id ?? index)} step={step} index={index} />
            ))}
          </div>
        ) : hasItems ? (
          <div className="exec-stream">
            {items.map((item) => (
              <EventStreamItem key={item.key} item={item} />
            ))}
          </div>
        ) : running ? (
          atifStatus === 'loading' && events.length === 0 ? (
            <LoadingState label="正在加载执行过程…" />
          ) : (
            <p className="small muted">正在接收执行事件…</p>
          )
        ) : !atifError ? (
          <EmptyState
            title="暂无执行过程"
            detail={
              eventsError
                ? describeError(eventsError)
                : '该 Attempt 没有可用的轨迹或事件记录。'
            }
          />
        ) : null}
      </section>

      {showRaw ? (
        <section className="panel" data-testid="raw-events">
          <div className="card-head">
            <h2 className="card-title">原始事件</h2>
            <Badge tone="neutral">{events.length}</Badge>
          </div>
          {events.length === 0 ? (
            <p className="small muted">
              {eventsError ? `事件读取失败：${eventsError}` : '暂无原始事件。'}
            </p>
          ) : (
            <ul className="raw-events">
              {events.map((event, index) => (
                <li key={`raw-${index}`} className="raw-event">
                  <details>
                    <summary>
                      <span className="mono raw-event-kind">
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