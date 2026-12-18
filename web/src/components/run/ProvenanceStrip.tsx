import type { AttemptSummary, EvidenceBundle, Verdict } from '../../api/types';
import { Badge, IntegrityBadge } from '../Badges';
import { CopyButton } from '../CopyButton';
import { formatCost, formatDuration, shortHash } from '../../lib/format';

interface ProvenanceStripProps {
  evidence: EvidenceBundle | null;
  verdict: Verdict | null;
  attempt?: AttemptSummary;
}

function wireTone(coverage: string | undefined): 'ok' | 'warn' | 'neutral' {
  if (coverage === 'full') return 'ok';
  if (coverage === 'partial') return 'warn';
  return 'neutral';
}

export function ProvenanceStrip({ evidence, verdict, attempt }: ProvenanceStripProps) {
  const provenance = evidence?.provenance ?? verdict?.provenance ?? {};
  const agent = provenance.agent ?? attempt?.agent ?? '—';
  const cliVersion = provenance.agent_cli_version;
  const declared = provenance.model_declared ?? attempt?.model ?? '—';
  const verified = provenance.model_verified;
  const integrityValue: unknown =
    provenance.model_integrity ?? attempt?.modelIntegrity ?? null;
  const integrity = typeof integrityValue === 'string' ? integrityValue : null;
  const wire = evidence?.evidence?.wire_summary ?? evidence?.wire_summary;
  const replayCmd =
    verdict?.replay_cmd ??
    `octagon replay --attempt ${attempt?.id ?? '<attempt_id>'}`;
  const durationMs =
    evidence?.cost?.duration_seconds !== undefined &&
    evidence?.cost?.duration_seconds !== null
      ? evidence.cost.duration_seconds * 1000
      : (attempt?.durationMs ?? null);
  const costUsd = evidence?.cost?.total_usd ?? attempt?.costUsd ?? null;

  return (
    <section className="provenance" aria-label="Attempt provenance">
      <div className="prov-item">
        <span className="prov-label">Agent</span>
        <span className="prov-value">{agent || '—'}</span>
        <span className="small muted mono">
          {cliVersion ? `CLI ${cliVersion}` : 'CLI version not recorded'}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">Model</span>
        <span className="prov-value mono" title={`Declared: ${declared}`}>
          {declared || '—'}
        </span>
        <span className="prov-row">
          <IntegrityBadge state={integrity} />
          {verified ? (
            <span className="small muted mono" title={verified}>
              verified {shortHash(verified, 18)}
            </span>
          ) : (
            <span className="small muted">not observed</span>
          )}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">Env hash</span>
        <span className="prov-value mono" title={provenance.env_dir_hash ?? ''}>
          {shortHash(provenance.env_dir_hash, 16)}
        </span>
        <span className="small muted mono" title={provenance.task_hash ?? ''}>
          task {shortHash(provenance.task_hash, 16)}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">Wire coverage</span>
        <span className="prov-value">
          <Badge tone={wireTone(wire?.coverage)}>{wire?.coverage ?? 'none'}</Badge>
        </span>
        <span className="small muted">
          {wire ? `${wire.claims_checked} claims · ${wire.unverified_claims} unverified` : 'no summary'}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">Settled cost</span>
        <span className="prov-value mono">{formatCost(costUsd)}</span>
        <span className="small muted mono">
          {formatDuration(durationMs)} · {evidence?.cost?.source ?? 'local estimate'}
        </span>
      </div>

      <div className="prov-item prov-replay">
        <span className="prov-label">Replay</span>
        <span className="prov-value mono truncate" title={replayCmd}>
          {replayCmd}
        </span>
        <CopyButton text={replayCmd} label="Copy replay_cmd" title="Copy replay command" />
      </div>
    </section>
  );
}