import type { EvidenceBundle, Verdict } from '../../api/types';
import { CopyButton } from '../CopyButton';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice } from '../StateMessage';
import { prettyJson } from '../../lib/format';

interface ContractsTabProps {
  evidence: EvidenceBundle | null;
  verdict: Verdict | null;
  evidenceError: string | null;
  verdictError: string | null;
}

function ContractPanel({
  title,
  schema,
  value,
  error,
  testId,
}: {
  title: string;
  schema: string;
  value: unknown;
  error: string | null;
  testId: string;
}) {
  return (
    <section className="panel contract-panel">
      <div className="card-head">
        <div>
          <h2 className="card-title">{title}</h2>
          <span className="small muted mono">{schema}</span>
        </div>
        {value ? <CopyButton text={prettyJson(value)} label="Copy JSON" /> : null}
      </div>
      {error ? <ErrorNotice message={error} /> : null}
      {!error && !value ? (
        <EmptyState title={`${title} unavailable`} detail="No contract payload was returned." />
      ) : null}
      {value ? <JsonView value={value} testId={testId} /> : null}
    </section>
  );
}

export function ContractsTab({
  evidence,
  verdict,
  evidenceError,
  verdictError,
}: ContractsTabProps) {
  return (
    <div className="split">
      <ContractPanel
        title="EvidenceBundle"
        schema={evidence?.schema_version ?? 'octagon-evidence-bundle-v1'}
        value={evidence}
        error={evidenceError}
        testId="evidence-json"
      />
      <ContractPanel
        title="Verdict"
        schema={verdict?.schema_version ?? 'octagon-verdict-v1'}
        value={verdict}
        error={verdictError}
        testId="verdict-json"
      />
    </div>
  );
}