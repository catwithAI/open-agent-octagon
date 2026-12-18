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
    <section className="provenance" aria-label="Attempt 溯源信息">
      <div className="prov-item">
        <span className="prov-label">Agent / 版本</span>
        <span className="prov-value">{agent || '—'}</span>
        <span className="small muted mono">
          {cliVersion ? `CLI ${cliVersion}` : 'CLI 版本未记录'}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">声明 / 实测模型</span>
        <span className="prov-value mono" title={`声明：${declared}`}>
          {declared || '—'}
        </span>
        <span className="prov-row">
          <IntegrityBadge state={integrity} />
          {verified ? (
            <span className="small muted mono" title={verified}>
              实测 {shortHash(verified, 18)}
            </span>
          ) : (
            <span className="small muted">未观测</span>
          )}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">场景 / 任务哈希</span>
        <span className="prov-value mono" title={provenance.env_dir_hash ?? ''}>
          {shortHash(provenance.env_dir_hash, 16)}
        </span>
        <span className="small muted mono" title={provenance.task_hash ?? ''}>
          任务 {shortHash(provenance.task_hash, 16)}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">Wire 覆盖度</span>
        <span className="prov-value">
          <Badge tone={wireTone(wire?.coverage)}>{wire?.coverage ?? 'none'}</Badge>
        </span>
        <span className="small muted">
          {wire
            ? `${wire.claims_checked} 个声明 · ${wire.unverified_claims} 个未验证`
            : '无摘要'}
        </span>
      </div>

      <div className="prov-item">
        <span className="prov-label">结算成本 / 耗时</span>
        <span className="prov-value mono">{formatCost(costUsd)}</span>
        <span className="small muted mono">
          {formatDuration(durationMs)} · {evidence?.cost?.source ?? '本地估算'}
        </span>
      </div>

      <div className="prov-item prov-replay">
        <span className="prov-label">复现命令 (replay_cmd)</span>
        <span className="prov-value mono truncate" title={replayCmd}>
          {replayCmd}
        </span>
        <CopyButton
          text={replayCmd}
          label="复制复现命令"
          copiedLabel="已复制"
          title="复制复现命令"
        />
      </div>
    </section>
  );
}