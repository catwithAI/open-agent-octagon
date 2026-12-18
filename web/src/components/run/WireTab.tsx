import { useEffect, useState } from 'react';
import { describeError, getWire, getWireTrajectory } from '../../api/client';
import type { WireSummary } from '../../api/types';
import { Badge } from '../Badges';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice, LoadingState } from '../StateMessage';
import { extractSteps, prettyJson } from '../../lib/format';

interface WireTabProps {
  runId: string;
  attemptId: string;
  wireSummary?: WireSummary | null;
  agentName?: string;
}

type WireRecord = Record<string, unknown>;

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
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

export function WireTab({ runId, attemptId, wireSummary, agentName }: WireTabProps) {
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
  const wireEmpty = !loading && !error && records.length === 0;
  const explainEmpty =
    wireEmpty && (coverage === 'none' || manifestStatus === 'not_available');
  const isRemoteBladeAgent = agentName === 'blade-agent';
  const emptyTitle = isRemoteBladeAgent ? '远端 Agent 无本机抓包' : '暂无 Wire 记录';
  const emptyDetail = isRemoteBladeAgent
    ? '当前为远端 Blade Agent 会话，模型请求由 BA 服务端直接发起，不经过本机 Wire 代理，因此无抓包记录。Wire 抓包适用于本机 CLI Agent（如 claude-code、codex）。'
    : '本次执行未启用 Wire 抓包代理，或代理尚未捕获到 LLM 请求。';

  return (
    <div className="stack-sm">
      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">Wire 摘要</h2>
          <Badge tone={coverage === 'full' ? 'ok' : coverage === 'partial' ? 'warn' : 'neutral'}>
            {coverage}
          </Badge>
        </div>
        <div className="stats stats-3">
          <div className="stat">
            <span className="stat-label">声明校验数</span>
            <span className="stat-value mono">{wireSummary?.claims_checked ?? 0}</span>
          </div>
          <div className="stat">
            <span className="stat-label">未验证声明</span>
            <span className="stat-value mono">{wireSummary?.unverified_claims ?? 0}</span>
          </div>
          <div className="stat">
            <span className="stat-label">安全事件</span>
            <span className="stat-value mono">
              {wireSummary?.security_events?.length ?? 0}
            </span>
          </div>
        </div>
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">捕获的请求</h2>
          <Badge tone="neutral">{records.length}</Badge>
        </div>
        {loading ? <LoadingState label="正在加载 Wire 记录…" /> : null}
        {error ? <ErrorNotice message={error} /> : null}
        {!loading && !error && records.length === 0 ? (
          <EmptyState
            title={explainEmpty ? emptyTitle : '暂无 Wire 记录'}
            detail={explainEmpty ? emptyDetail : '该 Attempt 没有可用的 Wire 抓包。'}
          />
        ) : null}
        {records.length > 0 ? (
          <ul className="wire-list">
            {records.map((record, index) => {
              const parts = recordParts(record);
              const label = [parts.type, parts.phase, parts.protocol]
                .filter(Boolean)
                .join(' · ');
              return (
                <li key={index} className="wire-record">
                  <details>
                    <summary>
                      <span className="mono wire-name">{label || `记录 ${index + 1}`}</span>
                      <span className="small muted mono">#{index + 1}</span>
                    </summary>
                    <div className="step-body">
                      {parts.request !== undefined ? (
                        <div className="step-block">
                          <span className="prov-label">请求</span>
                          <JsonView value={parts.request} />
                        </div>
                      ) : null}
                      {parts.response !== undefined ? (
                        <div className="step-block">
                          <span className="prov-label">响应</span>
                          <JsonView value={parts.response} />
                        </div>
                      ) : null}
                      {parts.request === undefined && parts.response === undefined ? (
                        <pre className="code-block">{prettyJson(record)}</pre>
                      ) : null}
                    </div>
                  </details>
                </li>
              );
            })}
          </ul>
        ) : null}
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">关联轨迹</h2>
          <Badge tone="neutral">{steps.length} 步</Badge>
        </div>
        {trajectory === null ? (
          <p className="small muted">暂无轨迹数据。</p>
        ) : (
          <details>
            <summary className="small muted">
              查看原始 Wire 轨迹 JSON
            </summary>
            <JsonView value={trajectory} />
          </details>
        )}
      </section>
    </div>
  );
}