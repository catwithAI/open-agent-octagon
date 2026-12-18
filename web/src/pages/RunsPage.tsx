import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { describeError, getAgents, getEnvs, listRuns } from '../api/client';
import type { AgentInfo, EnvSummary, RunSummary } from '../api/types';
import { StatusBadge } from '../components/Badges';
import { EmptyState, ErrorNotice, LoadingState } from '../components/StateMessage';
import {
  formatCost,
  formatDuration,
  formatTime,
  isRunningStatus,
  shortId,
  normalizeStatus,
} from '../lib/format';

type Filter = 'all' | 'running' | 'completed' | 'failed';

const FILTERS: Array<{ id: Filter; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'running', label: 'Running' },
  { id: 'completed', label: 'Completed' },
  { id: 'failed', label: 'Failed' },
];

const COMPLETED = new Set(['completed', 'pass', 'passed', 'success', 'succeeded', 'done']);
const FAILED = new Set([
  'failed',
  'failure',
  'error',
  'timeout',
  'timed_out',
  'cancelled',
  'canceled',
  'block',
  'blocked',
  'infra_error',
]);

function matchesFilter(run: RunSummary, filter: Filter): boolean {
  if (filter === 'all') return true;
  const status = normalizeStatus(run.status);
  if (filter === 'running') return isRunningStatus(status);
  if (filter === 'completed') return COMPLETED.has(status);
  return FAILED.has(status);
}

export function RunsPage() {
  const navigate = useNavigate();
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [envs, setEnvs] = useState<EnvSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    const [runsResult, agentsResult, envsResult] = await Promise.allSettled([
      listRuns(50, 0),
      getAgents(),
      getEnvs(),
    ]);
    if (runsResult.status === 'fulfilled') {
      setRuns(runsResult.value.items);
      setTotal(runsResult.value.total);
      setError(null);
    } else {
      setError(describeError(runsResult.reason));
    }
    if (agentsResult.status === 'fulfilled') setAgents(agentsResult.value);
    if (envsResult.status === 'fulfilled') setEnvs(envsResult.value);
    setLoading(false);
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const anyRunning = runs.some((run) => isRunningStatus(run.status));
  useEffect(() => {
    if (!anyRunning) return;
    const timer = setInterval(() => void load(true), 3000);
    return () => clearInterval(timer);
  }, [anyRunning, load]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return runs.filter((run) => {
      if (!matchesFilter(run, filter)) return false;
      if (!needle) return true;
      const haystack = [
        run.id,
        run.envName,
        run.taskId,
        run.agent,
        run.model,
        run.status,
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(needle);
    });
  }, [runs, filter, query]);

  const runningCount = runs.filter((run) => isRunningStatus(run.status)).length;
  const agentsReady = agents.filter((agent) => agent.available).length;
  const envsLoaded = envs.filter((env) => env.available !== false).length;

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <p className="eyebrow">Execution kernel</p>
          <h1>Runs</h1>
          <p className="page-sub">
            Every execution, its evidence, and the verdict derived from it.
          </p>
        </div>
        <Link to="/new" className="btn btn-primary">
          + New Run
        </Link>
      </header>

      <section className="stats" aria-label="Run summary">
        <div className="stat">
          <span className="stat-label">Total Runs</span>
          <span className="stat-value" data-testid="stat-total">
            {total}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">Running</span>
          <span className="stat-value" data-testid="stat-running">
            {runningCount}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">Agents Ready</span>
          <span className="stat-value" data-testid="stat-agents">
            {agentsReady}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">Envs Loaded</span>
          <span className="stat-value" data-testid="stat-envs">
            {envsLoaded}
          </span>
        </div>
      </section>

      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}

      <section className="panel">
        <div className="toolbar">
          <div className="pills" role="group" aria-label="Filter by status">
            {FILTERS.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`pill ${filter === item.id ? 'is-active' : ''}`}
                aria-pressed={filter === item.id}
                onClick={() => setFilter(item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <input
            className="input search"
            type="search"
            value={query}
            placeholder="Filter by run, env, agent, model…"
            aria-label="Search runs"
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>

        {loading ? (
          <LoadingState label="Loading runs…" />
        ) : filtered.length === 0 ? (
          <EmptyState
            title={runs.length === 0 ? 'No runs yet' : 'No matching runs'}
            detail={
              runs.length === 0
                ? 'Start a deterministic smoke run with the fake agent, or point a real agent at a scenario.'
                : 'Adjust the status filter or search query.'
            }
            action={
              runs.length === 0 ? (
                <Link to="/new" className="btn btn-primary">
                  + New Run
                </Link>
              ) : null
            }
          />
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Run ID</th>
                  <th>Env / Task</th>
                  <th>Agent × Model</th>
                  <th>Status</th>
                  <th className="num">Attempts</th>
                  <th>Duration / Cost</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((run) => (
                  <tr
                    key={run.id}
                    className="row-click"
                    onClick={() => navigate(`/runs/${encodeURIComponent(run.id)}`)}
                  >
                    <td>
                      <Link
                        to={`/runs/${encodeURIComponent(run.id)}`}
                        className="mono link run-id"
                        title={run.id}
                        onClick={(event) => event.stopPropagation()}
                      >
                        {run.id}
                      </Link>
                    </td>
                    <td>
                      <div className="cell-stack">
                        <span>{run.envName || '—'}</span>
                        <span className="small muted mono" title={run.taskId}>
                          {shortId(run.taskId, 28)}
                        </span>
                      </div>
                    </td>
                    <td>
                      <span>
                        {run.agent || '—'} <span className="muted">×</span>{' '}
                        <span className="mono small">{run.model || '—'}</span>
                      </span>
                    </td>
                    <td>
                      <StatusBadge status={run.status} />
                    </td>
                    <td className="num mono">{run.attempts.length}</td>
                    <td>
                      <div className="cell-stack">
                        <span className="mono">{formatDuration(run.durationMs)}</span>
                        <span className="small muted mono">{formatCost(run.costUsd)}</span>
                      </div>
                    </td>
                    <td className="nowrap muted">{formatTime(run.createdAt)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <p className="footnote">
        Showing {filtered.length} of {total} runs · auto-refreshes every 3s while a run is
        active
      </p>
    </div>
  );
}