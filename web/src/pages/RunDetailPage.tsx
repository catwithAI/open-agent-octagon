import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  describeError,
  getEvidence,
  getRun,
  getVerdict,
  stopRun,
} from '../api/client';
import type { EvidenceBundle, RunDetail, Verdict } from '../api/types';
import { StatusBadge } from '../components/Badges';
import { EmptyState, ErrorNotice, LoadingState } from '../components/StateMessage';
import { ProvenanceStrip } from '../components/run/ProvenanceStrip';
import { VerdictTab } from '../components/run/VerdictTab';
import { TraceTab } from '../components/run/TraceTab';
import { WireTab } from '../components/run/WireTab';
import { ArtifactsTab } from '../components/run/ArtifactsTab';
import { ContractsTab } from '../components/run/ContractsTab';
import { isRunningStatus } from '../lib/format';

type TabId = 'verdict' | 'trace' | 'wire' | 'artifacts' | 'contracts';

const TABS: Array<{ id: TabId; label: string }> = [
  { id: 'verdict', label: 'Verdict' },
  { id: 'trace', label: 'Trace & Live' },
  { id: 'wire', label: 'Wire' },
  { id: 'artifacts', label: 'Artifacts' },
  { id: 'contracts', label: 'Contracts' },
];

export function RunDetailPage() {
  const { runId = '', attemptId: routeAttemptId } = useParams();
  const navigate = useNavigate();

  const [run, setRun] = useState<RunDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [runError, setRunError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>('verdict');

  const [evidence, setEvidence] = useState<EvidenceBundle | null>(null);
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const [evidenceError, setEvidenceError] = useState<string | null>(null);
  const [verdictError, setVerdictError] = useState<string | null>(null);
  const [contractsLoading, setContractsLoading] = useState(false);

  const loadRun = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const data = await getRun(runId);
        setRun(data);
        setRunError(null);
      } catch (error) {
        setRunError(describeError(error));
      } finally {
        setLoading(false);
      }
    },
    [runId],
  );

  useEffect(() => {
    setRun(null);
    setEvidence(null);
    setVerdict(null);
    setEvidenceError(null);
    setVerdictError(null);
    void loadRun();
  }, [loadRun]);

  const running = run ? isRunningStatus(run.status) : false;

  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => void loadRun(true), 3000);
    return () => clearInterval(timer);
  }, [running, loadRun]);

  const attempts = run?.attempts ?? [];
  const selectedAttemptId = routeAttemptId ?? attempts[0]?.id ?? null;
  const selectedAttempt =
    attempts.find((attempt) => attempt.id === selectedAttemptId) ?? undefined;
  const attemptStatus = selectedAttempt?.status ?? run?.status ?? 'unknown';

  useEffect(() => {
    let active = true;
    if (!selectedAttemptId) {
      setEvidence(null);
      setVerdict(null);
      setEvidenceError(null);
      setVerdictError(null);
      return;
    }
    setContractsLoading(true);
    setEvidence(null);
    setVerdict(null);
    setEvidenceError(null);
    setVerdictError(null);
    void Promise.allSettled([
      getEvidence(selectedAttemptId),
      getVerdict(selectedAttemptId),
    ])
      .then(([evidenceResult, verdictResult]) => {
        if (!active) return;
        if (evidenceResult.status === 'fulfilled') {
          setEvidence(evidenceResult.value);
        } else {
          setEvidence(null);
          setEvidenceError(describeError(evidenceResult.reason));
        }
        if (verdictResult.status === 'fulfilled') {
          setVerdict(verdictResult.value);
        } else {
          setVerdict(null);
          setVerdictError(describeError(verdictResult.reason));
        }
      })
      .finally(() => {
        if (active) setContractsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedAttemptId, selectedAttempt?.status]);

  const stop = async () => {
    setStopping(true);
    setStopError(null);
    try {
      await stopRun(runId);
      await loadRun(true);
    } catch (error) {
      setStopError(describeError(error));
    } finally {
      setStopping(false);
    }
  };

  const switchAttempt = (attemptId: string) => {
    navigate(`/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}`);
  };

  if (loading && !run) {
    return <LoadingState label="Loading run…" />;
  }

  return (
    <div className="stack">
      <Link to="/" className="small muted">
        ← Back to Runs
      </Link>

      <header className="page-head detail-head">
        <div>
          <p className="eyebrow">Run inspector</p>
          <h1 className="mono run-title">{run?.id ?? runId}</h1>
          <p className="page-sub">
            {run?.envName || '—'}
            <span className="mono"> / {run?.taskId || '—'}</span>
          </p>
        </div>
        <div className="head-actions">
          <StatusBadge status={run?.status ?? 'unknown'} />
          {running ? (
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => void stop()}
              disabled={stopping}
            >
              {stopping ? 'Stopping…' : 'Stop run'}
            </button>
          ) : null}
        </div>
      </header>

      {runError ? <ErrorNotice message={runError} onRetry={() => void loadRun()} /> : null}
      {stopError ? <ErrorNotice message={stopError} /> : null}

      {attempts.length > 1 ? (
        <nav className="attempt-pills" aria-label="Attempt selector">
          {attempts.map((attempt, index) => (
            <button
              key={attempt.id}
              type="button"
              className={`attempt-pill ${attempt.id === selectedAttemptId ? 'is-active' : ''}`}
              aria-pressed={attempt.id === selectedAttemptId}
              onClick={() => switchAttempt(attempt.id)}
              title={attempt.id}
            >
              <span>
                {attempt.agent || 'attempt'} #{index + 1}
              </span>
              <StatusBadge status={attempt.status} />
            </button>
          ))}
        </nav>
      ) : selectedAttempt ? (
        <div className="single-attempt">
          <span className="small muted">Attempt</span>
          <span className="mono">{selectedAttempt.id}</span>
          <StatusBadge status={selectedAttempt.status} />
        </div>
      ) : null}

      {selectedAttemptId ? (
        <ProvenanceStrip evidence={evidence} verdict={verdict} attempt={selectedAttempt} />
      ) : null}

      <div className="tabs" role="tablist" aria-label="Attempt inspection">
        {TABS.map((item) => (
          <button
            key={item.id}
            id={`tab-${item.id}`}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={`tab ${tab === item.id ? 'is-active' : ''}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div
        className="tab-panel"
        role="tabpanel"
        aria-labelledby={`tab-${tab}`}
        data-testid="tab-panel"
      >
        {tab === 'verdict' ? (
          <VerdictTab verdict={verdict} loading={contractsLoading} error={verdictError} />
        ) : null}

        {tab === 'trace' ? (
          selectedAttemptId ? (
            <TraceTab
              runId={runId}
              attemptId={selectedAttemptId}
              attemptStatus={attemptStatus}
            />
          ) : (
            <EmptyState title="No attempt" detail="This run has no attempts to inspect." />
          )
        ) : null}

        {tab === 'wire' ? (
          selectedAttemptId ? (
            <WireTab
              runId={runId}
              attemptId={selectedAttemptId}
              wireSummary={evidence?.evidence?.wire_summary ?? evidence?.wire_summary}
            />
          ) : (
            <EmptyState title="No attempt" detail="This run has no attempts to inspect." />
          )
        ) : null}

        {tab === 'artifacts' ? (
          selectedAttemptId ? (
            <ArtifactsTab runId={runId} attemptId={selectedAttemptId} />
          ) : (
            <EmptyState title="No attempt" detail="This run has no attempts to inspect." />
          )
        ) : null}

        {tab === 'contracts' ? (
          <ContractsTab
            evidence={evidence}
            verdict={verdict}
            evidenceError={evidenceError}
            verdictError={verdictError}
          />
        ) : null}
      </div>
    </div>
  );
}