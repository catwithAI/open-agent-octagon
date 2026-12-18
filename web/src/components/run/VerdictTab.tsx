import type { Verdict } from '../../api/types';
import { Badge } from '../Badges';
import { EmptyState, ErrorNotice, LoadingState } from '../StateMessage';
import {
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
  if (loading && !verdict) return <LoadingState label="Deriving verdict…" />;
  if (error && !verdict) return <ErrorNotice message={error} />;
  if (!verdict) {
    return (
      <EmptyState
        title="Verdict unavailable"
        detail="No verdict has been derived for this attempt yet."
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
      <section className={`verdict-banner verdict-${tone}`} aria-label="Verdict decision">
        <div className="verdict-main">
          <span className="verdict-word" data-testid="verdict-decision">
            {verdictLabel(verdict.decision)}
          </span>
          <p className="verdict-reason">{verdict.decision_reason || 'No decision reason recorded.'}</p>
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
          <h2 className="card-title">Hard Gates</h2>
          <Badge tone="neutral">{hardGates.length}</Badge>
        </div>
        {hardGates.length === 0 ? (
          <p className="small muted">No hard gates were derived for this attempt.</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Gate</th>
                  <th>Layer</th>
                  <th>Status</th>
                  <th>Probe</th>
                  <th>Detail</th>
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
                      <Badge tone={statusTone(gate.status)}>{gate.status}</Badge>
                    </td>
                    <td>
                      {gate.probe_certified ? (
                        <Badge tone="ok">probe certified</Badge>
                      ) : (
                        <Badge tone="neutral">uncertified</Badge>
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
          <h2 className="card-title">Soft Findings</h2>
          <Badge tone="neutral">{softFindings.length}</Badge>
        </div>
        {softFindings.length === 0 ? (
          <p className="small muted">No soft findings.</p>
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
                      hint {finding.score_hint.toFixed(2)}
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
          <h2 className="card-title">Requested Changes</h2>
          <Badge tone="neutral">{requestedChanges.length}</Badge>
        </div>
        {requestedChanges.length === 0 ? (
          <p className="small muted">No changes requested.</p>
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
                  <span className="muted">Request: </span>
                  {change.request}
                </p>
                <p className="small">
                  <span className="muted">Acceptance: </span>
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
            <h2 className="card-title">Diff vs Baseline</h2>
            <span className="small muted mono">{diff.baseline_verdict_id}</span>
          </div>
          <div className="change-grid">
            <div>
              <span className="prov-label">Gate regressions</span>
              <p className="small">
                {diff.gate_regressions && diff.gate_regressions.length > 0
                  ? diff.gate_regressions.join(', ')
                  : 'none'}
              </p>
            </div>
            <div>
              <span className="prov-label">First divergence</span>
              <p className="small mono">{diff.first_divergence_step ?? '—'}</p>
            </div>
            <div>
              <span className="prov-label">Cost delta</span>
              <p className="small mono">
                {diff.cost_delta_usd !== null && diff.cost_delta_usd !== undefined
                  ? formatCost(diff.cost_delta_usd)
                  : '—'}
              </p>
            </div>
            <div>
              <span className="prov-label">Duration delta</span>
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