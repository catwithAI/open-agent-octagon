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
  { id: 'all', label: '全部' },
  { id: 'running', label: '运行中' },
  { id: 'completed', label: '已完成' },
  { id: 'failed', label: '失败' },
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
          <p className="eyebrow">执行内核</p>
          <h1>执行记录</h1>
          <p className="page-sub">每一次执行、其证据链，以及由此得出的判决。</p>
        </div>
        <Link to="/new" className="btn btn-primary">
          + 新建执行
        </Link>
      </header>

      <section className="stats" aria-label="执行概览">
        <div className="stat">
          <span className="stat-label">总执行数</span>
          <span className="stat-value" data-testid="stat-total">
            {total}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">运行中</span>
          <span className="stat-value" data-testid="stat-running">
            {runningCount}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">就绪 Agent</span>
          <span className="stat-value" data-testid="stat-agents">
            {agentsReady}
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">已加载场景</span>
          <span className="stat-value" data-testid="stat-envs">
            {envsLoaded}
          </span>
        </div>
      </section>

      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}

      <section className="panel">
        <div className="toolbar">
          <div className="pills" role="group" aria-label="按状态筛选">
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
            placeholder="搜索 Run ID、场景、Agent 或模型…"
            aria-label="搜索执行记录"
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>

        {loading ? (
          <LoadingState label="正在加载执行记录…" />
        ) : filtered.length === 0 ? (
          <EmptyState
            title={runs.length === 0 ? '暂无执行记录' : '没有匹配的执行记录'}
            detail={
              runs.length === 0
                ? '用 fake Agent 跑一次确定性冒烟测试，或让真实 Agent 指向某个场景。'
                : '调整状态筛选或搜索关键词。'
            }
            action={
              runs.length === 0 ? (
                <Link to="/new" className="btn btn-primary">
                  + 新建执行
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
                  <th>场景 / 任务</th>
                  <th>Agent × 模型</th>
                  <th>状态</th>
                  <th className="num">Attempt 数</th>
                  <th>耗时 / 成本</th>
                  <th>创建时间</th>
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
        显示 {filtered.length} / {total} 条执行记录 · 有运行中的任务时每 3 秒自动刷新
      </p>
    </div>
  );
}