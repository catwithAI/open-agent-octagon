import type { Verdict } from '../../api/types';
import { Badge } from '../Badges';
import { EmptyState, ErrorNotice, LoadingState } from '../StateMessage';
import {
  checkStatusLabel,
  formatCost,
  formatDuration,
  statusTone,
  verdictLabel,
  verdictTone,
} from '../../lib/format';

interface VerdictTabProps {
  verdict: Verdict | null;
  loading: boolean;
  error: string | null;
}

function severityTone(severity: string): 'block' | 'warn' | 'neutral' {
  const normalized = severity.toLowerCase();
  if (normalized === 'high' || normalized === 'critical') return 'block';
  if (normalized === 'medium' || normalized === 'moderate') return 'warn';
  return 'neutral';
}

function priorityTone(priority: string): 'block' | 'warn' | 'neutral' {
  const normalized = priority.toLowerCase();
  if (normalized === 'high') return 'block';
  if (normalized === 'medium') return 'warn';
  return 'neutral';
}

export function VerdictTab({ verdict, loading, error }: VerdictTabProps) {
  if (loading && !verdict) return <LoadingState label="正在生成判决…" />;
  if (error && !verdict) return <ErrorNotice message={error} />;
  if (!verdict) {
    return (
      <EmptyState
        title="判决不可用"
        detail="该 Attempt 尚未生成判决。"
      />
    );
  }

  const tone = verdictTone(verdict.decision);
  const hardGates = verdict.hard_gates ?? [];
  const softFindings = verdict.soft_findings ?? [];
  const requestedChanges = verdict.requested_changes ?? [];
  const diff = verdict.diff_vs_baseline;

  return (
    <div className="stack-sm">
      <section className={`verdict-banner verdict-${tone}`} aria-label="判决结论">
        <div className="verdict-main">
          <span className="verdict-word" data-testid="verdict-decision">
            {verdictLabel(verdict.decision)}
          </span>
          <p className="verdict-reason">{verdict.decision_reason || '未记录判决理由。'}</p>
        </div>
        <div className="verdict-meta">
          <span className="small muted mono" title={verdict.verdict_id}>
            {verdict.verdict_id ?? '—'}
          </span>
          <span className="small muted mono">{verdict.schema_version ?? 'octagon-verdict-v1'}</span>
        </div>
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">L1/L2 硬门禁</h2>
          <Badge tone="neutral">{hardGates.length}</Badge>
        </div>
        {hardGates.length === 0 ? (
          <p className="small muted">该 Attempt 未生成硬门禁。</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>门禁</th>
                  <th>层级</th>
                  <th>状态</th>
                  <th>探针认证</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {hardGates.map((gate) => (
                  <tr key={gate.id}>
                    <td className="mono">{gate.id}</td>
                    <td>
                      <Badge tone="neutral">{gate.layer}</Badge>
                    </td>
                    <td>
                      <Badge tone={statusTone(gate.status)}>
                        {checkStatusLabel(gate.status)}
                      </Badge>
                    </td>
                    <td>
                      {gate.probe_certified ? (
                        <Badge tone="ok">probe_certified</Badge>
                      ) : (
                        <Badge tone="neutral">未认证</Badge>
                      )}
                    </td>
                    <td className="small">{gate.detail ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">L3 软发现</h2>
          <Badge tone="neutral">{softFindings.length}</Badge>
        </div>
        {softFindings.length === 0 ? (
          <p className="small muted">暂无软发现。</p>
        ) : (
          <ul className="finding-list">
            {softFindings.map((finding) => (
              <li key={finding.id} className="finding">
                <div className="inline-actions">
                  <span className="mono">{finding.id}</span>
                  <Badge tone={severityTone(finding.severity)}>{finding.severity}</Badge>
                  <Badge tone="neutral">{finding.layer}</Badge>
                  {finding.score_hint !== null && finding.score_hint !== undefined ? (
                    <span className="small muted mono">
                      提示 {finding.score_hint.toFixed(2)}
                    </span>
                  ) : null}
                </div>
                <p className="small">{finding.detail}</p>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">改进建议</h2>
          <Badge tone="neutral">{requestedChanges.length}</Badge>
        </div>
        {requestedChanges.length === 0 ? (
          <p className="small muted">无改进建议。</p>
        ) : (
          <div className="change-grid">
            {requestedChanges.map((change, index) => (
              <article className="change-card" key={`${change.area}-${index}`}>
                <div className="inline-actions">
                  <Badge tone={priorityTone(change.priority)}>{change.priority}</Badge>
                  <span className="mono">{change.area}</span>
                </div>
                <p className="small">{change.problem}</p>
                <p className="small">
                  <span className="muted">要求：</span>
                  {change.request}
                </p>
                <p className="small">
                  <span className="muted">验收信号：</span>
                  {change.acceptance_signal}
                </p>
              </article>
            ))}
          </div>
        )}
      </section>

      {diff ? (
        <section className="panel">
          <div className="card-head">
            <h2 className="card-title">基线对比</h2>
            <span className="small muted mono">{diff.baseline_verdict_id}</span>
          </div>
          <div className="change-grid">
            <div>
              <span className="prov-label">门禁回退</span>
              <p className="small">
                {diff.gate_regressions && diff.gate_regressions.length > 0
                  ? diff.gate_regressions.join(', ')
                  : '无'}
              </p>
            </div>
            <div>
              <span className="prov-label">首次分歧步骤</span>
              <p className="small mono">{diff.first_divergence_step ?? '—'}</p>
            </div>
            <div>
              <span className="prov-label">成本变化</span>
              <p className="small mono">
                {diff.cost_delta_usd !== null && diff.cost_delta_usd !== undefined
                  ? formatCost(diff.cost_delta_usd)
                  : '—'}
              </p>
            </div>
            <div>
              <span className="prov-label">耗时变化</span>
              <p className="small mono">
                {diff.duration_delta_seconds !== null &&
                diff.duration_delta_seconds !== undefined
                  ? formatDuration(diff.duration_delta_seconds * 1000)
                  : '—'}
              </p>
            </div>
          </div>
        </section>
      ) : null}
    </div>
  );
}