import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  describeError,
  getAttemptDetail,
  getEnvs,
  getEvidence,
  getJudgeRuns,
  getRun,
  getVerdict,
  stopRun,
} from '../api/client';
import type {
  AttemptDetail,
  EnvSummary,
  EvidenceBundle,
  JudgeRun,
  RunDetail,
  Verdict,
} from '../api/types';
import { CopyButton } from '../components/CopyButton';
import { EmptyState, ErrorNotice, LoadingState } from '../components/StateMessage';
import { DeveloperDrawer } from '../components/run/DeveloperDrawer';
import { ScoreTab } from '../components/run/ScoreTab';
import { TraceTab } from '../components/run/TraceTab';
import { ArtifactsTab } from '../components/run/ArtifactsTab';
import { WireTab } from '../components/run/WireTab';
import {
  formatCost,
  formatDuration,
  formatTokenCount,
  isRunningStatus,
  statusLabel,
  statusTone,
} from '../lib/format';

type TabId = 'score' | 'trace' | 'artifacts' | 'wire';

const TABS: Array<{ id: TabId; label: string; step: string }> = [
  { id: 'score', label: '评分与结果', step: '1' },
  { id: 'trace', label: '执行过程', step: '2' },
  { id: 'artifacts', label: '产物文件', step: '3' },
  { id: 'wire', label: 'Wire 抓包', step: '4' },
];

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function artifactSyncErrorOf(attempt: AttemptDetail | null): string | null {
  const sync = attempt?.externalRefs?.artifact_sync;
  if (!sync) return null;
  if (typeof sync.error === 'string' && sync.error.trim()) return sync.error;
  if (Array.isArray(sync.errors) && sync.errors.length > 0) {
    const messages = sync.errors.filter(
      (item): item is string => typeof item === 'string' && item.trim() !== '',
    );
    if (messages.length > 0) return messages.join('; ');
  }
  const missing = sync.priority_missing;
  const downloaded = sync.priority_downloaded;
  if (
    Array.isArray(missing) &&
    missing.length > 0 &&
    (!Array.isArray(downloaded) || downloaded.length === 0)
  ) {
    return `产物未同步：${missing
      .filter((item): item is string => typeof item === 'string')
      .slice(0, 3)
      .join(', ')}`;
  }
  if (sync.status === 'error') return 'artifact_sync 报告异常，但未提供错误详情。';
  return null;
}

function tokenTotals(attempt: AttemptDetail | null): {
  input: number | null;
  output: number | null;
  total: number | null;
} {
  if (!attempt) return { input: null, output: null, total: null };
  let input = numberOrNull(attempt.tokenUsage.input_tokens);
  let output = numberOrNull(attempt.tokenUsage.output_tokens);

  if (input === null || output === null) {
    const buckets = Object.values(attempt.externalRefs.agent_stats ?? {});
    let bucketInput = 0;
    let bucketOutput = 0;
    let sawBucket = false;
    for (const bucket of buckets) {
      const nextInput = numberOrNull(bucket?.input_tokens);
      const nextOutput = numberOrNull(bucket?.output_tokens);
      if (nextInput !== null) {
        bucketInput += nextInput;
        sawBucket = true;
      }
      if (nextOutput !== null) {
        bucketOutput += nextOutput;
        sawBucket = true;
      }
    }
    if (sawBucket) {
      input = input ?? bucketInput;
      output = output ?? bucketOutput;
    }
  }

  const total =
    input !== null && output !== null
      ? input + output
      : (input ?? output ?? null);
  return { input, output, total };
}

function bladeSessionUrl(
  baseUrl: string | null | undefined,
  sessionId: string | null | undefined,
  publicWebUrl?: string | null,
): string | null {
  if (!sessionId) return null;
  const encoded = encodeURIComponent(sessionId);
  if (publicWebUrl && publicWebUrl.trim()) {
    return `${publicWebUrl.trim().replace(/\/+$/, '')}/chat/${encoded}`;
  }
  if (typeof window !== 'undefined' && /^octagon-/.test(window.location.hostname)) {
    const derivedHost = window.location.hostname.replace(/^octagon-/, 'agent-');
    return `https://${derivedHost}/chat/${encoded}`;
  }
  if (baseUrl && !baseUrl.includes('.svc.cluster.local')) {
    return `${baseUrl.replace(/\/+$/, '')}/chat/${encoded}`;
  }
  return null;
}

function modelIntegrityLabel(value: string | null): string {
  if (!value) return '模型校验未记录';
  const normalized = value.toLowerCase();
  if (normalized === 'verified') return '模型实测一致 ✓';
  if (normalized === 'violated') return '模型与声明不一致';
  return `模型校验：${value}`;
}

export function RunDetailPage() {
  const { runId = '', attemptId: routeAttemptId } = useParams();
  const navigate = useNavigate();

  const [run, setRun] = useState<RunDetail | null>(null);
  const [envs, setEnvs] = useState<EnvSummary[]>([]);
  const [bladePublicWebUrl, setBladePublicWebUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [runError, setRunError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);

  const [attempt, setAttempt] = useState<AttemptDetail | null>(null);
  const [attemptLoading, setAttemptLoading] = useState(false);
  const [attemptError, setAttemptError] = useState<string | null>(null);
  const [judgeRuns, setJudgeRuns] = useState<JudgeRun[]>([]);

  const [evidence, setEvidence] = useState<EvidenceBundle | null>(null);
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const [evidenceError, setEvidenceError] = useState<string | null>(null);
  const [verdictError, setVerdictError] = useState<string | null>(null);
  const [contractsLoading, setContractsLoading] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const attemptSeq = useRef(0);

  // null = follow the status-derived default; set once the user clicks a tab.
  const [manualTab, setManualTab] = useState<TabId | null>(null);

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

  const loadAttempt = useCallback(
    async (attemptId: string, silent = false) => {
      const seq = ++attemptSeq.current;
      if (!silent) setAttemptLoading(true);
      try {
        const [detail, judges] = await Promise.all([
          getAttemptDetail(runId, attemptId),
          getJudgeRuns(runId, attemptId).catch(() => [] as JudgeRun[]),
        ]);
        if (seq !== attemptSeq.current) return;
        setAttempt(detail);
        setJudgeRuns(judges);
        setAttemptError(null);
      } catch (error) {
        if (seq !== attemptSeq.current) return;
        setAttemptError(describeError(error));
      } finally {
        if (seq === attemptSeq.current && !silent) setAttemptLoading(false);
      }
    },
    [runId],
  );

  useEffect(() => {
    setRun(null);
    setAttempt(null);
    setJudgeRuns([]);
    setEvidence(null);
    setVerdict(null);
    setEvidenceError(null);
    setVerdictError(null);
    setAttemptError(null);
    setManualTab(null);
    void loadRun();
  }, [loadRun]);

  useEffect(() => {
    void getEnvs()
      .then(setEnvs)
      .catch(() => undefined);
    void fetch('/api/blade/config')
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { public_web_url?: string | null } | null) => {
        if (data?.public_web_url) setBladePublicWebUrl(data.public_web_url);
      })
      .catch(() => undefined);
  }, []);

  const attempts = run?.attempts ?? [];
  const selectedAttemptId = routeAttemptId ?? attempts[0]?.id ?? null;
  const selectedSummary =
    attempts.find((item) => item.id === selectedAttemptId) ?? undefined;
  const attemptStatus = attempt?.status ?? selectedSummary?.status ?? run?.status ?? 'unknown';
  const running = isRunningStatus(attemptStatus);
  const runActive = isRunningStatus(run?.status ?? '');
  const active = running || runActive;

  useEffect(() => {
    setManualTab(null);
  }, [selectedAttemptId]);

  useEffect(() => {
    if (!selectedAttemptId) {
      attemptSeq.current += 1;
      setAttempt(null);
      setJudgeRuns([]);
      return;
    }
    setAttempt(null);
    setJudgeRuns([]);
    setAttemptError(null);
    void loadAttempt(selectedAttemptId);
  }, [selectedAttemptId, loadAttempt]);

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => {
      void loadRun(true);
      if (selectedAttemptId) void loadAttempt(selectedAttemptId, true);
    }, 2500);
    return () => clearInterval(timer);
  }, [active, selectedAttemptId, loadRun, loadAttempt]);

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
          setEvidenceError(describeError(evidenceResult.reason));
        }
        if (verdictResult.status === 'fulfilled') {
          setVerdict(verdictResult.value);
        } else {
          setVerdictError(describeError(verdictResult.reason));
        }
      })
      .finally(() => {
        if (active) setContractsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedAttemptId, attemptStatus]);

  const stop = async () => {
    setStopping(true);
    setStopError(null);
    try {
      await stopRun(runId);
      await loadRun(true);
      if (selectedAttemptId) await loadAttempt(selectedAttemptId, true);
    } catch (error) {
      setStopError(describeError(error));
    } finally {
      setStopping(false);
    }
  };

  const switchAttempt = (attemptId: string) => {
    navigate(`/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}`);
  };

  const envName = attempt?.envName || run?.envName || '';
  const taskId = attempt?.taskId || run?.taskId || '';
  const env = envs.find((item) => item.name === envName) ?? null;
  const agentName =
    attempt?.agentName || evidence?.provenance?.agent || selectedSummary?.agent || run?.agent || '';
  const model =
    attempt?.modelUsed ||
    attempt?.model ||
    selectedSummary?.model ||
    evidence?.provenance?.model_verified ||
    run?.model ||
    '';
  const modelDeclared = attempt?.model || selectedSummary?.model || run?.model || '';
  const displayModel = model || modelDeclared || '—';
  const integrity = attempt?.modelIntegrity ?? selectedSummary?.modelIntegrity ?? null;
  const score =
    attempt?.scoreTotal ?? judgeRuns[0]?.scoreTotal ?? selectedSummary?.score ?? null;
  const threshold = env?.pass_threshold ?? null;
  const syncError = artifactSyncErrorOf(attempt);
  const tokens = tokenTotals(attempt);
  const inputTokens = tokens.input ?? evidence?.cost?.prompt_tokens ?? null;
  const outputTokens = tokens.output ?? evidence?.cost?.completion_tokens ?? null;
  const totalTokens =
    inputTokens !== null && outputTokens !== null
      ? inputTokens + outputTokens
      : (inputTokens ?? outputTokens ?? null);
  const costUsd =
    attempt?.costUsd ??
    attempt?.cost?.total_usd ??
    selectedSummary?.costUsd ??
    evidence?.cost?.total_usd ??
    null;
  const durationMs =
    attempt?.durationMs ??
    selectedSummary?.durationMs ??
    (evidence?.cost?.duration_seconds !== undefined &&
    evidence?.cost?.duration_seconds !== null
      ? evidence.cost.duration_seconds * 1000
      : null);
  const toolCalls = attempt?.toolCallCount ?? 0;
  const thinkingCount = attempt?.thinkingCount ?? 0;
  const eventCount = attempt?.eventCount ?? 0;
  const baSessionId = attempt?.externalRefs?.blade_session_id ?? null;
  const baUrl = bladeSessionUrl(
    attempt?.externalRefs?.blade_base_url,
    baSessionId,
    bladePublicWebUrl,
  );
  const replayCmd =
    verdict?.replay_cmd ??
    `octagon replay --attempt ${selectedAttemptId ?? '<attempt_id>'}`;

  const defaultTab: TabId = running ? 'trace' : 'score';
  const tab = manualTab ?? defaultTab;
  const statusToneValue = statusTone(attemptStatus);
  const badgeTone = running
    ? 'is-run'
    : statusToneValue === 'ok'
      ? 'is-ok'
      : statusToneValue === 'block'
        ? 'is-err'
        : statusToneValue === 'warn'
          ? 'is-wn'
          : 'is-neutral';
  const scoreTone = running
    ? 'is-run'
    : syncError
      ? 'is-err'
      : score === null
        ? ''
        : threshold !== null && score >= threshold
          ? 'is-ok'
          : 'is-err';

  const summaryLine = (() => {
    if (syncError) {
      return '产物同步失败，交付文件可能缺失；请查看诊断并核对远端沙箱权限与产物回传链路。';
    }
    if (running) {
      return attempt?.currentStage
        ? `执行中 · ${attempt.currentStage}`
        : '任务正在执行中，以下为实时执行轨迹。';
    }
    if (attempt?.errorMessage || attempt?.errorCode) {
      return `执行失败：${attempt.errorMessage || attempt.errorCode}`;
    }
    if (env?.description) return env.description;
    return `${envName || '未知场景'} · ${taskId || '未知任务'}`;
  })();

  const tabCount = (id: TabId): string => {
    if (id === 'score') {
      if (running) return '待评测';
      return score !== null ? `${score} 分` : '—';
    }
    if (id === 'trace') {
      if (toolCalls > 0) return `${toolCalls} 次调用`;
      return running ? '执行中' : '轨迹';
    }
    if (id === 'wire') {
      return agentName === 'blade-agent' ? 'BA 远端' : '抓包';
    }
    return '查看';
  };

  if (loading && !run) {
    return <LoadingState label="正在加载执行详情…" />;
  }

  return (
    <div className="rd-page">
      <div className="rd-breadcrumb">
        <div className="rd-breadcrumb-trail">
          <Link to="/" className="rd-breadcrumb-link">
            ← 执行记录
          </Link>
          <span>/</span>
          <span className="mono">{taskId || runId}</span>
        </div>
        <span className="xs muted">实时数据 · 后端 API</span>
      </div>

      <section className="rd-hero">
        <div className="rd-hero-top">
          <div className="rd-hero-title-wrap">
            <div className="rd-hero-badges">
              <span className={`rd-status-badge ${badgeTone}`}>
                <span className="rd-dot" aria-hidden="true" />
                <span>{statusLabel(attemptStatus)}</span>
              </span>
              <CopyButton
                className="rd-id-chip"
                text={run?.id ?? runId}
                label={run?.id ?? runId}
                copiedLabel="已复制 Run ID"
                title="点击复制 Run ID"
              />
              <span className="rd-task-chip mono">
                {envName || '—'} / {taskId || '—'}
              </span>
            </div>
            <h1 className="rd-hero-title mono">{run?.id ?? runId}</h1>
            <p className="rd-hero-summary">{summaryLine}</p>
          </div>
          <div className="rd-hero-right">
            {baUrl ? (
              <a
                href={baUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-ghost btn-sm"
                title={`在 Blade Agent 中打开会话 ${baSessionId ?? ''}`}
              >
                打开 BA 会话 ↗
              </a>
            ) : null}
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setDrawerOpen(true)}
              title="查看 RunSpec / EvidenceBundle / Verdict JSON 与复现命令"
            >
              开发者契约 (JSON)
            </button>
            {running ? (
              <div className="rd-score-chip is-run">
                <span className="rd-spinner" style={{ width: 14, height: 14 }} aria-hidden="true" />
                <span className="rd-score-chip-val" style={{ fontSize: 12.5 }}>
                  评分将在完成后生成
                </span>
              </div>
            ) : runActive ? (
              <div className="rd-score-chip is-run">
                <span className="rd-spinner" style={{ width: 14, height: 14 }} aria-hidden="true" />
                <span className="rd-score-chip-val" style={{ fontSize: 12.5 }}>
                  评分中…
                </span>
              </div>
            ) : score !== null ? (
              <div className={`rd-score-chip ${scoreTone}`}>
                <span className="rd-score-chip-val" data-testid="hero-score">
                  {score}
                </span>
                <span className="small muted">/ 100 分</span>
              </div>
            ) : (
              <div className="rd-score-chip">
                <span className="small muted">待评测</span>
              </div>
            )}
            {active ? (
              <button
                type="button"
                className="btn btn-sm rd-stop-btn"
                onClick={() => void stop()}
                disabled={stopping}
              >
                {stopping ? '正在停止…' : '停止运行'}
              </button>
            ) : null}
          </div>
        </div>

        <div className="rd-meta-strip">
          <div className="rd-meta-cell">
            <span className="rd-meta-k">执行 Agent & 模型</span>
            <span className="rd-meta-v mono" title={agentName || '—'}>
              {agentName || '—'}
            </span>
            <span className="rd-meta-sub mono" title={displayModel}>
              {displayModel}
            </span>
          </div>
          <div className="rd-meta-cell">
            <span className="rd-meta-k">用量与耗时</span>
            <span className="rd-meta-v num">
              {totalTokens !== null ? `${formatTokenCount(totalTokens)} tokens` : 'token 未采集'}
              <span className="muted"> · </span>
              {formatCost(costUsd)}
            </span>
            <span className="rd-meta-sub num">
              耗时 {formatDuration(durationMs)} · 输入 {formatTokenCount(inputTokens)} / 输出{' '}
              {formatTokenCount(outputTokens)}
            </span>
          </div>
          <div className="rd-meta-cell">
            <span className="rd-meta-k">工具调用与产出</span>
            <span className="rd-meta-v num">
              {toolCalls} 次工具调用
              <span className="muted"> · </span>
              {syncError ? '同步异常' : '已采集'}
            </span>
            <span className="rd-meta-sub num">
              思考 {thinkingCount} 段 · 事件 {eventCount} 条
            </span>
          </div>
          <div className="rd-meta-cell">
            <span className="rd-meta-k">场景与模型校验</span>
            <span className="rd-meta-v truncate" title={envName || '—'}>
              {envName || '—'}
            </span>
            <span
              className={`rd-meta-sub${integrity === 'verified' ? ' is-ok' : ''}`}
              title={modelDeclared}
            >
              {modelIntegrityLabel(integrity)}
            </span>
          </div>
          {baSessionId ? (
            <div className="rd-meta-cell">
              <span className="rd-meta-k">BA Session ID</span>
              <span className="rd-meta-v mono truncate" title={baSessionId}>
                {baSessionId}
              </span>
              <span className="rd-meta-sub rd-inline-actions">
                <CopyButton
                  className="rd-tiny-copy"
                  text={baSessionId}
                  label="复制"
                  copiedLabel="已复制"
                />
                {baUrl ? (
                  <a className="link small" href={baUrl} target="_blank" rel="noreferrer">
                    打开 BA 会话 ↗
                  </a>
                ) : null}
              </span>
            </div>
          ) : null}
        </div>
      </section>

      {runError ? <ErrorNotice message={runError} onRetry={() => void loadRun()} /> : null}
      {stopError ? <ErrorNotice message={stopError} /> : null}
      {attemptError && !attempt ? <ErrorNotice message={attemptError} /> : null}

      {syncError ? (
        <div className="rd-root-cause-banner" role="alert" data-testid="artifact-sync-alert">
          <div className="rd-root-cause-icon" aria-hidden="true">
            !
          </div>
          <div className="rd-root-cause-body">
            <div className="rd-root-cause-title">产物同步异常</div>
            <p className="rd-root-cause-desc">
              远端 Agent 已执行完成，但交付产物在回传至执行内核时失败。交付文件可能缺失，系统将无法核验幻灯片内容与版式，相关维度会被判 0 分或标记为不可核验。
            </p>
            <div className="rd-sync-err-cmd">{syncError}</div>
            <p className="small muted" style={{ lineHeight: 1.55 }}>
              排查提示：确认远端沙箱 /workspace/outputs 与执行内核 artifact_sync 进程的 UID/GID
              映射及写权限，或直接前往 BA 原会话取回文件。
            </p>
            <div className="rd-root-cause-actions">
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => setManualTab('artifacts')}
              >
                查看产物文件
              </button>
              {baUrl ? (
                <a className="btn btn-sm btn-ghost" href={baUrl} target="_blank" rel="noreferrer">
                  打开 BA 原会话 ↗
                </a>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}

      {attempts.length > 1 ? (
        <nav className="rd-attempt-pills" aria-label="选择 Attempt">
          {attempts.map((item, index) => (
            <button
              key={item.id}
              type="button"
              className={`rd-attempt-pill${item.id === selectedAttemptId ? ' is-active' : ''}`}
              aria-pressed={item.id === selectedAttemptId}
              onClick={() => switchAttempt(item.id)}
              title={item.id}
            >
              <span>
                {item.agent || 'attempt'} #{index + 1}
              </span>
              <span className="mono small">
                {item.score !== null ? `${item.score} 分` : statusLabel(item.status)}
              </span>
            </button>
          ))}
        </nav>
      ) : null}

      <nav className="rd-tabs-bar" aria-label="执行详情视图">
        <div className="rd-tabs-primary" role="tablist">
          {TABS.map((item) => (
            <button
              key={item.id}
              id={`rd-tab-${item.id}`}
              type="button"
              role="tab"
              aria-label={item.label}
              aria-selected={tab === item.id}
              className={`rd-tab-btn${tab === item.id ? ' is-active' : ''}${
                item.id === 'wire' ? ' rd-tab-btn-secondary' : ''
              }`}
              onClick={() => setManualTab(item.id)}
            >
              {item.id !== 'wire' ? <span className="rd-tab-step">{item.step}</span> : null}
              <span>{item.label}</span>
              <span
                className={`rd-tab-count${item.id === 'score' && running ? ' is-run' : ''}${
                  item.id === 'artifacts' && syncError ? ' is-err' : ''
                }`}
              >
                {tabCount(item.id)}
              </span>
            </button>
          ))}
        </div>
      </nav>

      <div
        className="rd-tab-panel"
        role="tabpanel"
        aria-labelledby={`rd-tab-${tab}`}
        data-testid="tab-panel"
      >
        {tab === 'score' ? (
          <ScoreTab
            attempt={attempt}
            attemptStatus={attemptStatus}
            env={env}
            verdict={verdict}
            judgeRuns={judgeRuns}
            loading={attemptLoading || contractsLoading}
            error={attemptError}
            artifactSyncError={syncError}
            onShowTrace={() => setManualTab('trace')}
          />
        ) : null}

        {tab === 'trace' ? (
          selectedAttemptId ? (
            <TraceTab
              runId={runId}
              attemptId={selectedAttemptId}
              attemptStatus={attemptStatus}
            />
          ) : (
            <EmptyState title="暂无 Attempt" detail="该执行暂无可查看的 Attempt。" />
          )
        ) : null}

        {tab === 'artifacts' ? (
          selectedAttemptId ? (
            <ArtifactsTab
              runId={runId}
              attemptId={selectedAttemptId}
              artifactSyncError={syncError}
            />
          ) : (
            <EmptyState title="暂无 Attempt" detail="该执行暂无可查看的 Attempt。" />
          )
        ) : null}

        {tab === 'wire' ? (
          selectedAttemptId ? (
            <WireTab
              runId={runId}
              attemptId={selectedAttemptId}
              agentName={agentName}
              wireSummary={evidence?.evidence?.wire_summary ?? evidence?.wire_summary ?? null}
            />
          ) : (
            <EmptyState title="暂无 Attempt" detail="该执行暂无可查看的 Attempt。" />
          )
        ) : null}
      </div>

      <DeveloperDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        evidence={evidence}
        verdict={verdict}
        evidenceError={evidenceError}
        verdictError={verdictError}
        replayCmd={replayCmd}
      />
    </div>
  );
}