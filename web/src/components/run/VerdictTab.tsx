import type { Verdict } from '../../api/types';
import { Badge } from '../Badges';
import { Notice, EmptyState, ErrorNotice, LoadingState } from '../StateMessage';
import {
  checkStatusLabel,
  formatCost,
  formatDuration,
  isRunningStatus,
  normalizeStatus,
  statusTone,
  verdictTone,
} from '../../lib/format';

interface VerdictTabProps {
  verdict: Verdict | null;
  loading: boolean;
  error: string | null;
  attemptStatus?: string;
}

const DECISION_TITLES: Record<string, string> = {
  pass: '通过 (PASS)',
  warn: '需关注 (WARN)',
  block: '未通过 (BLOCK)',
  infra_error: '环境异常 (INFRA_ERROR)',
};

function decisionTitle(decision: string | undefined | null): string {
  const normalized = normalizeStatus(decision ?? '');
  return DECISION_TITLES[normalized] ?? (normalized ? normalized.toUpperCase() : 'UNKNOWN');
}

/**
 * Gate ids come from the verdict contract; showing the raw id next to a plain
 * Chinese label keeps the report readable without losing traceability.
 */
const GATE_LABELS: Record<string, string> = {
  execution_completed: '执行完成',
  runtime_artifact_readable: '产物与轨迹可读',
  security_veto: '安全检查',
  model_integrity: '模型一致性',
};

function gateLabel(id: string): string | null {
  if (GATE_LABELS[id]) return GATE_LABELS[id];
  const tail = id.split('.').pop() ?? id;
  return GATE_LABELS[tail] ?? null;
}

interface HumanizedReason {
  text: string;
  raw: string | null;
}

const REASON_RULES: Array<{ match: RegExp; text: string }> = [
  {
    match: /hard gate failed without probe certification/i,
    text: '存在未通过的检查项（暂未经过探针校验）',
  },
  { match: /execution_completed/i, text: '执行尚未完成或已中止' },
  { match: /all hard gates passed/i, text: '所有硬性检查均已通过' },
  { match: /probe certification|probe_certified/i, text: '部分检查项缺少探针校验' },
];

/** Turn the English decision_reason into plain Chinese when it is a known phrase. */
function humanizeReason(reason: string | undefined | null): HumanizedReason {
  const raw = (reason ?? '').trim();
  if (!raw) return { text: '未记录评测理由。', raw: null };
  for (const rule of REASON_RULES) {
    if (rule.match.test(raw)) return { text: rule.text, raw };
  }
  return { text: raw, raw: null };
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

export function VerdictTab({ verdict, loading, error, attemptStatus }: VerdictTabProps) {
  // An in-flight attempt has no meaningful verdict yet: never surface a
  // premature hard-gate WARN while execution is still running.
  if (isRunningStatus(attemptStatus ?? '')) {
    return (
      <section className="panel" data-testid="verdict-pending">
        <div className="card-head">
          <h2 className="card-title">评测结果</h2>
          <Badge tone="running">执行中</Badge>
        </div>
        <Notice tone="neutral">任务正在执行中，完成后将自动生成评测结果。</Notice>
      </section>
    );
  }

  if (loading && !verdict) return <LoadingState label="正在加载评测结果…" />;
  if (error && !verdict) return <ErrorNotice message={error} />;
  if (!verdict) {
    return <EmptyState title="评测结果不可用" detail="该 Attempt 尚未生成评测结果。" />;
  }

  const tone = verdictTone(verdict.decision);
  const hardGates = verdict.hard_gates ?? [];
  const softFindings = verdict.soft_findings ?? [];
  const requestedChanges = verdict.requested_changes ?? [];
  const diff = verdict.diff_vs_baseline;
  const reason = humanizeReason(verdict.decision_reason);

  return (
    <div className="stack-sm">
      <section className={`verdict-banner verdict-${tone}`} aria-label="评测结论">
        <div className="verdict-main">
          <span className="verdict-word" data-testid="verdict-decision">
            {decisionTitle(verdict.decision)}
          </span>
          <p className="verdict-reason">{reason.text}</p>
          {reason.raw ? (
            <p className="verdict-reason-raw small muted mono">{reason.raw}</p>
          ) : null}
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
          <h2 className="card-title">基础与硬性检查</h2>
          <Badge tone="neutral">{hardGates.length}</Badge>
        </div>
        {hardGates.length === 0 ? (
          <p className="small muted">该 Attempt 未生成硬性检查项。</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>检查项</th>
                  <th>层级</th>
                  <th>状态</th>
                  <th>探针校验</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {hardGates.map((gate) => {
                  const label = gateLabel(gate.id);
                  return (
                    <tr key={gate.id}>
                      <td>
                        {label ? (
                          <span className="gate-name">
                            <span>{label}</span>
                            <span className="small muted mono">{gate.id}</span>
                          </span>
                        ) : (
                          <span className="mono">{gate.id}</span>
                        )}
                      </td>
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
                          <Badge tone="ok">探针已校验</Badge>
                        ) : (
                          <span className="small muted">—</span>
                        )}
                      </td>
                      <td className="small">{gate.detail ?? '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="card-head">
          <h2 className="card-title">质量与维度评估</h2>
          <Badge tone="neutral">{softFindings.length}</Badge>
        </div>
        {softFindings.length === 0 ? (
          <p className="small muted">暂无质量与维度发现。</p>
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
            <h2 className="card-title">与基线对比</h2>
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