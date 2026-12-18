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

function recordParts(record: WireRecord) {
  const data = asRecord(record.data) ?? {};
  return {
    type: String(record.record_type ?? record.type ?? 'record'),
    phase: typeof record.phase === 'string' ? record.phase : '',
    protocol: typeof data.protocol === 'string' ? data.protocol : '',
    request: data.request ?? record.request,
    response: data.response ?? record.response,
  };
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
  const noCapture =
    !loading &&
    records.length === 0 &&
    (remoteBladeAgent || coverage === 'none' || manifestStatus === 'not_available');

  return (
    <div className="rd-stack">
      <section className="rd-panel">
        <div className="rd-panel-head">
          <h2 className="rd-panel-title">Wire 抓包摘要</h2>
          <Badge tone={remoteBladeAgent ? 'neutral' : coverage === 'full' ? 'ok' : 'warn'}>
            {remoteBladeAgent ? '远端托管 (无本机抓包)' : coverage}
          </Badge>
        </div>
        <div className="rd-wire-stats">
          <div className="rd-stat-card">
            <span className="xs muted">抓包模式</span>
            <strong className="small">{remoteBladeAgent ? '远端 BA 会话' : '本机 CLI 代理'}</strong>
          </div>
          <div className="rd-stat-card">
            <span className="xs muted">本机捕获请求</span>
            <strong className="small mono">{records.length}</strong>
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
          <h2 className="rd-panel-title">捕获的 LLM 请求</h2>
          <span className="small muted">展示关键请求体与模型回包摘要</span>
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
        {!loading && !error && !noCapture && records.length === 0 && !remoteBladeAgent ? (
          <p className="small muted">该 Attempt 没有可用的 Wire 抓包。</p>
        ) : null}
        {records.length > 0 ? (
          <div className="rd-stack-sm">
            {records.map((record, index) => {
              const parts = recordParts(record);
              const label = [parts.type, parts.phase, parts.protocol]
                .filter(Boolean)
                .join(' · ');
              return (
                <details className="rd-tool" key={index}>
                  <summary>
                    <div className="rd-tool-left">
                      <span className="rd-tool-state is-ok" aria-hidden="true">
                        ✓
                      </span>
                      <span className="mono small" style={{ fontWeight: 600 }}>
                        {label || `记录 ${index + 1}`}
                      </span>
                      <span className="small muted mono">#{index + 1}</span>
                    </div>
                    <div className="rd-tool-right">
                      <span className="mono">
                        {typeof record.duration_ms === 'number'
                          ? `${record.duration_ms}ms`
                          : typeof record.status === 'string'
                            ? record.status
                            : ''}
                      </span>
                    </div>
                  </summary>
                  <div className="rd-tool-body">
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
                    {parts.request === undefined && parts.response === undefined ? (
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