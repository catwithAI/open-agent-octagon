import { useEffect, useState } from 'react';
import { describeError, getWire, getWireTrajectory } from '../../api/client';
import type { WireSummary } from '../../api/types';
import { Badge } from '../Badges';
import { JsonView } from '../JsonView';
import { ErrorNotice, LoadingState } from '../StateMessage';
import { extractSteps, prettyJson } from '../../lib/format';

interface WireTabProps {
  runId: string;
  attemptId: string;
  wireSummary?: WireSummary | null;
  agentName?: string;
}

type WireRecord = Record<string, unknown>;

function asRecord(value: unknown): WireRecord | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as WireRecord)
    : null;
}

function wireItems(payload: unknown): WireRecord[] {
  if (Array.isArray(payload)) {
    return payload.filter((item): item is WireRecord => asRecord(item) !== null);
  }
  const record = asRecord(payload);
  const items = record?.items;
  return Array.isArray(items)
    ? items.filter((item): item is WireRecord => asRecord(item) !== null)
    : [];
}

function wireManifestStatus(payload: unknown): string {
  const record = asRecord(payload);
  const status = record?.manifest_status;
  return typeof status === 'string' ? status : '';
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function recordDurationMs(record: WireRecord): number | null {
  const direct = asNumber(record.duration_ms);
  if (direct !== null) return direct;
  const time = asRecord(record.time);
  const started = typeof time?.started_at === 'string' ? Date.parse(time.started_at) : NaN;
  const finished = typeof time?.finished_at === 'string' ? Date.parse(time.finished_at) : NaN;
  if (Number.isFinite(started) && Number.isFinite(finished) && finished >= started) {
    return finished - started;
  }
  return null;
}

function formatDuration(ms: number | null): string {
  if (ms === null) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
}

function recordParts(record: WireRecord) {
  const data = asRecord(record.data) ?? {};
  const usage = asRecord(data.usage);
  const model =
    (typeof data.model_resolved === 'string' && data.model_resolved) ||
    (typeof data.model_requested === 'string' && data.model_requested) ||
    '';
  const callRole = typeof data.call_role === 'string' ? data.call_role : '';
  const finishReason = typeof data.finish_reason === 'string' ? data.finish_reason : '';
  return {
    type: String(record.record_type ?? record.type ?? 'record'),
    phase: typeof record.phase === 'string' ? record.phase : '',
    protocol: typeof data.protocol === 'string' ? data.protocol : '',
    model,
    callRole,
    finishReason,
    usage,
    durationMs: recordDurationMs(record),
    request: data.request ?? record.request,
    response: data.response ?? record.response,
  };
}

function usageSummary(usage: WireRecord | null): string {
  if (!usage) return '';
  const input = asNumber(usage.input_tokens);
  const output = asNumber(usage.output_tokens);
  const cached = asNumber(usage.cache_read_tokens);
  const parts: string[] = [];
  if (input !== null) parts.push(`输入 ${input.toLocaleString()}`);
  if (output !== null) parts.push(`输出 ${output.toLocaleString()}`);
  if (cached !== null && cached > 0) parts.push(`缓存 ${cached.toLocaleString()}`);
  return parts.join(' · ');
}

export function WireTab({
  runId,
  attemptId,
  wireSummary,
  agentName,
}: WireTabProps) {
  const [records, setRecords] = useState<WireRecord[]>([]);
  const [manifestStatusFromApi, setManifestStatusFromApi] = useState('');
  const [trajectory, setTrajectory] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    void Promise.allSettled([getWire(runId, attemptId), getWireTrajectory(runId, attemptId)])
      .then(([wireResult, trajectoryResult]) => {
        if (!active) return;
        if (wireResult.status === 'fulfilled') {
          setRecords(wireItems(wireResult.value));
          setManifestStatusFromApi(wireManifestStatus(wireResult.value));
        } else {
          setError(describeError(wireResult.reason));
        }
        if (trajectoryResult.status === 'fulfilled') {
          setTrajectory(trajectoryResult.value);
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId]);

  const steps = extractSteps(trajectory);
  const coverage = wireSummary?.coverage ?? 'none';
  const manifestStatus = manifestStatusFromApi || wireSummary?.manifest_status || '';
  const remoteBladeAgent = agentName === 'blade-agent';
  const claims = wireSummary?.claims_checked ?? 0;
  const unverified = wireSummary?.unverified_claims ?? 0;
  const securityEvents = wireSummary?.security_events?.length ?? 0;
  const llmCalls = records.filter(
    (record) => String(record.record_type ?? record.type ?? '') === 'llm_call',
  );
  const otherRecords = records.filter(
    (record) => String(record.record_type ?? record.type ?? '') !== 'llm_call',
  );
  const primaryRecords = llmCalls.length > 0 ? llmCalls : records;
  const hasRemoteTelemetry = remoteBladeAgent && llmCalls.length > 0;
  const noCapture =
    !loading &&
    llmCalls.length === 0 &&
    records.length === 0 &&
    (remoteBladeAgent || coverage === 'none' || manifestStatus === 'not_available');

  return (
    <div className="rd-stack">
      <section className="rd-panel">
        <div className="rd-panel-head">
          <h2 className="rd-panel-title">Wire 抓包摘要</h2>
          <Badge
            tone={
              hasRemoteTelemetry || coverage === 'full'
                ? 'ok'
                : remoteBladeAgent
                  ? 'neutral'
                  : 'warn'
            }
          >
            {hasRemoteTelemetry
              ? `BA 服务端遥测 · ${llmCalls.length} 次调用`
              : remoteBladeAgent
                ? '远端托管 (无本机抓包)'
                : coverage}
          </Badge>
        </div>
        <div className="rd-wire-stats">
          <div className="rd-stat-card">
            <span className="xs muted">抓包模式</span>
            <strong className="small">
              {hasRemoteTelemetry
                ? 'BA 服务端遥测'
                : remoteBladeAgent
                  ? '远端 BA 会话'
                  : '本机 CLI 代理'}
            </strong>
          </div>
          <div className="rd-stat-card">
            <span className="xs muted">{hasRemoteTelemetry ? 'LLM 调用次数' : '捕获记录'}</span>
            <strong className="small mono">
              {llmCalls.length > 0 ? llmCalls.length : records.length}
            </strong>
          </div>
          <div className="rd-stat-card">
            <span className="xs muted">模型真实性校验</span>
            <strong className="small" style={{ color: 'var(--ok)' }}>
              {remoteBladeAgent ? 'BA 服务端回报一致' : `${claims - unverified} / ${claims} 一致`}
            </strong>
          </div>
          <div className="rd-stat-card">
            <span className="xs muted">越权 / 安全异常</span>
            <strong className="small mono">{securityEvents}</strong>
          </div>
        </div>
      </section>

      <section className="rd-panel">
        <div className="rd-panel-head">
          <h2 className="rd-panel-title">
            {llmCalls.length > 0 ? '捕获的 LLM 调用' : '捕获的 LLM 请求'}
          </h2>
          <span className="small muted">
            {hasRemoteTelemetry
              ? '来自 Blade Agent 服务端 turn:snapshot 遥测（含模型、Token 用量与耗时）'
              : '展示关键请求体与模型回包摘要'}
          </span>
        </div>
        {loading ? <LoadingState label="正在加载 Wire 记录…" /> : null}
        {error ? <ErrorNotice message={error} /> : null}
        {noCapture ? (
          <div className="rd-wire-empty-card">
            <h3 style={{ fontSize: 15, fontWeight: 650 }}>
              {remoteBladeAgent
                ? '当前为远端 Blade Agent 会话，无本机 Wire 抓包'
                : '本次执行未捕获到模型请求'}
            </h3>
            <p className="small muted" style={{ lineHeight: 1.65 }}>
              {remoteBladeAgent
                ? '当前为远端 Blade Agent 会话，模型请求由 BA 服务端直接发出，不经过本机 Wire 代理，因此本机无原始 HTTP 抓包记录。如需核对每步推理详情，请切换至「执行过程」或前往 BA 原会话；Wire 抓包主要适用于本机运行的 CLI Agent（如 claude-code、codex）。'
                : '本次执行未启用 Wire 抓包代理，或代理尚未捕获到 LLM 请求。'}
            </p>
          </div>
        ) : null}
        {!loading && !error && !noCapture && primaryRecords.length === 0 && !remoteBladeAgent ? (
          <p className="small muted">该 Attempt 没有可用的 Wire 抓包。</p>
        ) : null}
        {primaryRecords.length > 0 ? (
          <div className="rd-stack-sm">
            {primaryRecords.map((record, index) => {
              const parts = recordParts(record);
              const tokensText = usageSummary(parts.usage);
              const label =
                parts.type === 'llm_call'
                  ? [parts.model || 'llm_call', parts.callRole && parts.callRole !== 'main' ? parts.callRole : '']
                      .filter(Boolean)
                      .join(' · ')
                  : [parts.type, parts.phase, parts.protocol].filter(Boolean).join(' · ');
              const dur = formatDuration(parts.durationMs);
              return (
                <details className="rd-tool" key={index} data-testid={`wire-record-${parts.type}`}>
                  <summary>
                    <div className="rd-tool-left">
                      <span className="rd-tool-state is-ok" aria-hidden="true">
                        ✓
                      </span>
                      <span className="mono small" style={{ fontWeight: 600 }}>
                        {label || `记录 ${index + 1}`}
                      </span>
                      <span className="small muted mono">#{index + 1}</span>
                      {tokensText ? (
                        <span className="rd-tool-arg-inline">{tokensText}</span>
                      ) : null}
                    </div>
                    <div className="rd-tool-right">
                      <span className="mono">
                        {dur ||
                          parts.finishReason ||
                          (typeof record.status === 'string' ? record.status : '')}
                      </span>
                    </div>
                  </summary>
                  <div className="rd-tool-body">
                    {parts.usage ? (
                      <div className="rd-tool-pane" style={{ gridColumn: '1 / -1' }}>
                        <span className="rd-tool-pane-label">Token 用量与元数据</span>
                        <pre className="rd-pre">
                          {prettyJson({
                            model: parts.model || null,
                            call_role: parts.callRole || null,
                            finish_reason: parts.finishReason || null,
                            duration: dur || null,
                            usage: parts.usage,
                          })}
                        </pre>
                      </div>
                    ) : null}
                    {parts.request !== undefined ? (
                      <div className="rd-tool-pane">
                        <span className="rd-tool-pane-label">请求体摘要</span>
                        <pre className="rd-pre">{prettyJson(parts.request)}</pre>
                      </div>
                    ) : null}
                    {parts.response !== undefined ? (
                      <div className="rd-tool-pane">
                        <span className="rd-tool-pane-label">响应体摘要</span>
                        <pre className="rd-pre">{prettyJson(parts.response)}</pre>
                      </div>
                    ) : null}
                    {parts.request === undefined && parts.response === undefined && !parts.usage ? (
                      <div className="rd-tool-pane" style={{ gridColumn: '1 / -1' }}>
                        <span className="rd-tool-pane-label">原始记录</span>
                        <JsonView value={record} />
                      </div>
                    ) : null}
                  </div>
                </details>
              );
            })}
          </div>
        ) : null}
        {llmCalls.length > 0 && otherRecords.length > 0 ? (
          <details className="rd-pptx-notes" style={{ marginTop: 12 }}>
            <summary>查看采集生命周期事件 ({otherRecords.length})</summary>
            <JsonView value={otherRecords} />
          </details>
        ) : null}
      </section>

      <section className="rd-panel">
        <div className="rd-panel-head">
          <h2 className="rd-panel-title">关联 Wire 轨迹</h2>
          <Badge tone="neutral">{steps.length} 步</Badge>
        </div>
        {trajectory === null ? (
          <p className="small muted">暂无 Wire 轨迹数据。</p>
        ) : (
          <details className="rd-pptx-notes">
            <summary>查看原始 Wire 轨迹 JSON</summary>
            <JsonView value={trajectory} />
          </details>
        )}
      </section>
    </div>
  );
}