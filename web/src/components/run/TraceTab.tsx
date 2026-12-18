import { useEffect, useState } from 'react';
import { describeError, getAtif } from '../../api/client';
import type { AtifPayload, AtifStep } from '../../api/types';
import { Badge } from '../Badges';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../StateMessage';
import { extractSteps, isRunningStatus, messageText, prettyJson } from '../../lib/format';

interface TraceTabProps {
  runId: string;
  attemptId: string;
  attemptStatus: string;
}

interface LiveEvent {
  name: string;
  data: string;
  at: string;
}

function payloadPreview(raw: string): string {
  try {
    return prettyJson(JSON.parse(raw));
  } catch {
    return raw;
  }
}

function stepPreview(step: AtifStep): string {
  const text = messageText(step.message).replace(/\s+/g, ' ').trim();
  if (text) return text.slice(0, 160);
  const calls = step.tool_calls?.length ?? 0;
  if (calls > 0) return `${calls} 次工具调用`;
  return '无消息';
}

export function TraceTab({ runId, attemptId, attemptStatus }: TraceTabProps) {
  const [steps, setSteps] = useState<AtifStep[]>([]);
  const [atifStatus, setAtifStatus] = useState('loading');
  const [atifReason, setAtifReason] = useState<string | null>(null);
  const [atifError, setAtifError] = useState<string | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [connected, setConnected] = useState(false);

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
    if (!running || typeof EventSource === 'undefined') {
      setConnected(false);
      return;
    }
    const source = new EventSource(
      `/api/runs/${encodeURIComponent(runId)}/stream`,
    );
    const names = ['run:update', 'attempt:update', 'stream:end', 'stream:error'];
    const handlers: Array<[string, EventListener]> = [];

    const push = (name: string, raw: string) => {
      setEvents((current) => [
        ...current.slice(-149),
        { name, data: raw, at: new Date().toLocaleTimeString() },
      ]);
    };

    for (const name of names) {
      const handler: EventListener = (event) => {
        const message = event as MessageEvent<string>;
        push(name, typeof message.data === 'string' ? message.data : String(message.data));
        if (name === 'stream:end') {
          source.close();
          setConnected(false);
        }
      };
      source.addEventListener(name, handler);
      handlers.push([name, handler]);
    }
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);

    return () => {
      for (const [name, handler] of handlers) source.removeEventListener(name, handler);
      source.close();
    };
  }, [runId, attemptId, running]);

  return (
    <div className="stack-sm">
      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">实时事件流</h2>
          <div className="inline-actions">
            <Badge tone={running ? (connected ? 'ok' : 'warn') : 'neutral'}>
              {running ? (connected ? '已连接' : '等待中') : '执行已结束'}
            </Badge>
            <span className="small muted mono">attempt {attemptId}</span>
          </div>
        </div>
        {running ? (
          events.length === 0 ? (
            <p className="small muted">正在等待内核事件…</p>
          ) : (
            <ul className="event-log">
              {events.map((event, index) => (
                <li key={`${event.at}-${index}`} className="event-row">
                  <div className="event-head">
                    <span className="mono event-name">{event.name}</span>
                    <span className="small muted mono">{event.at}</span>
                  </div>
                  <details>
                    <summary className="small muted">载荷</summary>
                    <pre className="code-block">{payloadPreview(event.data)}</pre>
                  </details>
                </li>
              ))}
            </ul>
          )
        ) : (
          <p className="small muted">
            仅当 Attempt 运行中才会连接 SSE 流，下方为已记录的轨迹。
          </p>
        )}
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">ATIF 轨迹</h2>
          <div className="inline-actions">
            <Badge tone="neutral">{steps.length} 步</Badge>
            <span className="small muted mono">{atifStatus}</span>
          </div>
        </div>

        {atifStatus === 'loading' ? <LoadingState label="正在加载轨迹…" /> : null}
        {atifError ? <ErrorNotice message={atifError} /> : null}
        {!atifError && atifStatus !== 'loading' && atifReason ? (
          <Notice tone="warn">{atifReason}</Notice>
        ) : null}
        {!atifError && atifStatus !== 'loading' && steps.length === 0 ? (
          <EmptyState
            title="暂无轨迹步骤"
            detail="该 Attempt 没有可用的 ATIF 数据。"
          />
        ) : null}

        {steps.length > 0 ? (
          <ol className="timeline">
            {steps.map((step, index) => {
              const text = messageText(step.message);
              const calls = step.tool_calls ?? [];
              const results = step.observation?.results ?? [];
              return (
                <li key={step.step_id ?? index} className="timeline-step">
                  <details className="step">
                    <summary>
                      <span className="mono step-id">#{step.step_id ?? index + 1}</span>
                      <Badge tone="neutral">{step.source ?? '未知'}</Badge>
                      {calls.length > 0 ? (
                        <Badge tone="neutral">{calls.length} 次调用</Badge>
                      ) : null}
                      <span className="step-preview">{stepPreview(step)}</span>
                    </summary>
                    <div className="step-body">
                      <div className="small muted mono">
                        {step.timestamp ?? '无时间戳'}
                        {step.model_name ? ` · ${step.model_name}` : ''}
                      </div>
                      {text ? <pre className="code-block">{text}</pre> : null}
                      {step.reasoning_content ? (
                        <div className="step-block">
                          <span className="prov-label">推理内容</span>
                          <pre className="code-block">{step.reasoning_content}</pre>
                        </div>
                      ) : null}
                      {calls.length > 0 ? (
                        <div className="step-block">
                          <span className="prov-label">工具调用</span>
                          <JsonView value={calls} />
                        </div>
                      ) : null}
                      {results.length > 0 ? (
                        <div className="step-block">
                          <span className="prov-label">观测结果</span>
                          <JsonView value={results} />
                        </div>
                      ) : null}
                      {step.metrics ? (
                        <div className="step-block">
                          <span className="prov-label">指标</span>
                          <JsonView value={step.metrics} />
                        </div>
                      ) : null}
                    </div>
                  </details>
                </li>
              );
            })}
          </ol>
        ) : null}
      </section>
    </div>
  );
}