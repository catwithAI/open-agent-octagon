import type { AttemptDetail, EnvDimension, EnvSummary, JudgeRun, Verdict } from '../../api/types';
import { Badge } from '../Badges';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../StateMessage';
import { isRunningStatus } from '../../lib/format';

interface ScoreTabProps {
  attempt: AttemptDetail | null;
  attemptStatus: string;
  env: EnvSummary | null;
  verdict: Verdict | null;
  judgeRuns: JudgeRun[];
  loading: boolean;
  error: string | null;
  artifactSyncError: string | null;
  onShowTrace: () => void;
}

interface DisplayDimension {
  name: string;
  value: number;
  detail: string;
  weight: number | null;
}

const DIMENSION_LABELS: Record<string, string> = {
  deliverable_structure: '交付契约与结构',
  deliverable: '交付契约与结构',
  structure: '交付契约与结构',
  completeness: '任务完整性',
  content_accuracy: '内容准确度',
  accuracy: '内容准确度',
  correctness: '内容准确度',
  factual_accuracy: '事实准确度',
  visual_quality: '视觉排版与可读性',
  visual_layout: '视觉排版与可读性',
  layout: '视觉排版与可读性',
  readability: '可读性',
  efficiency: '执行效率与工具规范',
  tool_efficiency: '执行效率与工具规范',
  tool_use: '执行效率与工具规范',
  execution_efficiency: '执行效率与工具规范',
  security: '安全合规',
  safety: '安全合规',
  instruction_following: '指令遵循',
  creativity: '创造性',
  robustness: '稳定性',
};

function dimensionLabel(name: string): string {
  const normalized = name.trim().toLowerCase().replace(/[\s-]+/g, '_');
  if (DIMENSION_LABELS[normalized]) return DIMENSION_LABELS[normalized];
  if (/[\u4e00-\u9fa5]/.test(name)) return name;
  return name.replace(/[_-]+/g, ' ').trim() || '未命名维度';
}

function weightPercent(weight: number | null | undefined): number | null {
  if (weight === null || weight === undefined || !Number.isFinite(weight) || weight <= 0) {
    return null;
  }
  return weight <= 1 ? Math.round(weight * 1000) / 10 : Math.round(weight * 10) / 10;
}

function clampScore(value: number): number {
  return Math.max(0, Math.min(100, Math.round(value)));
}

function barClass(value: number): string {
  if (value >= 80) return 'is-ok';
  if (value >= 60) return 'is-wn';
  return 'is-er';
}

function dimensionMeta(
  dimensions: EnvDimension[],
  name: string,
): EnvDimension | null {
  const normalized = name.trim().toLowerCase();
  return (
    dimensions.find(
      (dimension) =>
        dimension.name.trim().toLowerCase() === normalized ||
        dimensionLabel(dimension.name).trim().toLowerCase() ===
          dimensionLabel(name).trim().toLowerCase(),
    ) ?? null
  );
}

function totalHeadline(
  total: number | null,
  threshold: number | null,
  syncError: string | null,
  envName: string | null,
): string {
  if (syncError) {
    return '交付产物未能同步回执行内核，系统无法核验交付内容与版式，因此各维度只能按缺失或 0 分处理。';
  }
  if (total === null) return '评分数据尚未生成，请稍后刷新。';
  if (threshold === null) return `本次执行综合得分 ${total} 分。`;
  if (total >= threshold) {
    return `本次执行综合得分 ${total} 分，已达到场景「${envName ?? '未知场景'}」的及格线 ${threshold} 分。`;
  }
  return `本次执行综合得分 ${total} 分，低于场景「${envName ?? '未知场景'}」的及格线 ${threshold} 分。`;
}

function verdictLine(
  total: number | null,
  threshold: number | null,
  syncError: string | null,
): string {
  if (syncError) {
    return `未通过 · 产物同步异常 (${total ?? 0} 分)`;
  }
  if (total === null) return '评分尚未生成';
  if (threshold === null) return `综合得分 ${total} 分 · 未设置及格线`;
  if (total > threshold) return `通过 · 高于及格线 ${threshold} 分 +${total - threshold}`;
  if (total === threshold) return `通过 · 达到及格线 ${threshold} 分`;
  return `未达标 · 低于及格线 ${threshold} 分 -${threshold - total}`;
}

export function ScoreTab({
  attempt,
  attemptStatus,
  env,
  verdict,
  judgeRuns,
  loading,
  error,
  artifactSyncError,
  onShowTrace,
}: ScoreTabProps) {
  const running = isRunningStatus(attemptStatus);
  const envDimensions = env?.dimensions ?? [];

  if (running) {
    return (
      <div className="rd-stack">
        <div className="rd-running-card" data-testid="score-pending">
          <div className="rd-running-left">
            <span className="rd-spinner" aria-hidden="true" />
            <div>
              <h2 className="rd-running-title">任务正在执行中</h2>
              <p className="small muted">
                任务正在执行中，完成后将自动生成多维度评分。为避免误导，执行完成前不会提前判定通过或告警。
              </p>
            </div>
          </div>
          <button type="button" className="btn btn-primary btn-sm" onClick={onShowTrace}>
            回到执行过程 →
          </button>
        </div>

        <section className="rd-panel">
          <div className="rd-panel-head">
            <h2 className="rd-panel-title">即将自动评测的维度</h2>
            <span className="small muted">任务结束后按场景权重汇总</span>
          </div>
          {envDimensions.length === 0 ? (
            <Notice tone="neutral">
              场景尚未声明维度权重，任务完成后将按默认评分规则生成结果。
            </Notice>
          ) : (
            <div className="rd-dim-list">
              {envDimensions.map((dimension) => {
                const weight = weightPercent(dimension.weight);
                return (
                  <div className="rd-dim-item" key={dimension.name}>
                    <div className="rd-dim-head">
                      <div className="rd-dim-title-group">
                        <span className="rd-dim-name">{dimensionLabel(dimension.name)}</span>
                        {weight !== null ? (
                          <span className="rd-weight-pill">权重 {weight}%</span>
                        ) : null}
                      </div>
                      <span className="small muted">等待执行完成…</span>
                    </div>
                    <div className="rd-dim-bar-track">
                      <div className="rd-dim-bar-fill is-run" style={{ width: '12%', opacity: 0.35 }} />
                    </div>
                    <p className="rd-dim-reason muted">
                      {dimension.description ||
                        '任务完成后将依据场景评分标准自动生成评分依据。'}
                    </p>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    );
  }

  if (loading && !attempt) return <LoadingState label="正在加载评分结果…" />;
  if (error && !attempt) return <ErrorNotice message={error} />;
  if (!attempt) {
    return <EmptyState title="评分结果不可用" detail="该 Attempt 尚未返回评分数据。" />;
  }

  const latestJudge = judgeRuns[0] ?? null;
  const rawDimensions =
    attempt.scores.length > 0 ? attempt.scores : latestJudge?.dimensions ?? [];
  const dimensions: DisplayDimension[] = rawDimensions.map((score) => {
    const meta = dimensionMeta(envDimensions, score.dimension);
    return {
      name: score.dimension,
      value: clampScore(score.value),
      detail: score.detail,
      weight: weightPercent(meta?.weight),
    };
  });
  const computedTotal =
    dimensions.length > 0
      ? Math.round(
          dimensions.reduce((sum, dimension) => sum + dimension.value, 0) /
            dimensions.length,
        )
      : null;
  const total =
    attempt.scoreTotal ?? latestJudge?.scoreTotal ?? computedTotal ?? null;
  const threshold = env?.pass_threshold ?? null;
  const syncError = artifactSyncError;
  const passed = threshold !== null && total !== null && total >= threshold;
  const tone = syncError
    ? 'err'
    : total === null || threshold === null
      ? 'neutral'
      : passed
        ? 'ok'
        : 'err';
  const requestedChanges = verdict?.requested_changes ?? [];
  const markerLeft = threshold === null ? 0 : Math.max(0, Math.min(100, threshold));

  return (
    <div className="rd-stack">
      {syncError ? (
        <div className="rd-root-cause-banner" role="alert">
          <div className="rd-root-cause-icon" aria-hidden="true">
            !
          </div>
          <div className="rd-root-cause-body">
            <div className="rd-root-cause-title">
              核心原因：产物同步失败导致交付文件缺失，因此评分不可核验
            </div>
            <p className="rd-root-cause-desc">
              远端产物回传阶段触发了权限或同步异常，执行内核无法读取交付文件，也就无法核验内容与版式。下方各维度因此只能按缺失或 0 分处理。
            </p>
            <div className="rd-sync-err-cmd">{syncError}</div>
          </div>
        </div>
      ) : null}

      <div className="rd-score-grid">
        <section className={`rd-total-card tone-${tone}`} aria-label="综合评分">
          <div className="rd-stack-sm">
            <span className="small muted" style={{ fontWeight: 600 }}>
              综合质量评分
            </span>
            <div className="rd-score-big-row">
              <span className="rd-score-big-num" data-testid="score-total">
                {total ?? '—'}
              </span>
              <span className="rd-score-denom">/ 100</span>
            </div>
            <div className="rd-verdict-line">{verdictLine(total, threshold, syncError)}</div>
          </div>
          <div>
            <div
              className="rd-threshold"
              title={threshold === null ? '场景未设置及格线' : `及格线：${threshold} 分`}
            >
              <div
                className="rd-threshold-fill"
                style={{ width: `${total === null ? 0 : Math.max(2, total)}%` }}
              />
              {threshold !== null ? (
                <>
                  <div className="rd-pass-marker" style={{ left: `${markerLeft}%` }} />
                  <div className="rd-pass-marker-label" style={{ left: `${markerLeft}%` }}>
                    及格线 {threshold}
                  </div>
                </>
              ) : null}
            </div>
            <p className="small muted" style={{ marginTop: 24, lineHeight: 1.55 }}>
              {totalHeadline(total, threshold, syncError, env?.name ?? null)}
            </p>
          </div>
        </section>

        <section className="rd-panel">
          <div className="rd-panel-head">
            <h2 className="rd-panel-title">各维度得分与评分依据</h2>
            <span className="small muted">
              {dimensions.length > 0
                ? `${dimensions.length} 个维度 · 按权重汇总`
                : '暂无分维度明细'}
            </span>
          </div>

          {dimensions.length === 0 ? (
            <Notice tone="neutral">
              该 Attempt 尚未提供分维度评分明细，可能仍在评分中，或只返回了总分。
            </Notice>
          ) : (
            <div className="rd-dim-list">
              {dimensions.map((dimension) => {
                const meta = dimensionMeta(envDimensions, dimension.name);
                const deduct =
                  dimension.value === 0 && syncError
                    ? '判 0 分'
                    : dimension.value < 100
                      ? `扣 ${100 - dimension.value} 分`
                      : null;
                return (
                  <div className="rd-dim-item" key={dimension.name}>
                    <div className="rd-dim-head">
                      <div className="rd-dim-title-group">
                        <span className="rd-dim-name">{dimensionLabel(dimension.name)}</span>
                        {dimension.weight !== null ? (
                          <span className="rd-weight-pill">权重 {dimension.weight}%</span>
                        ) : null}
                        {dimension.name !== dimensionLabel(dimension.name) ? (
                          <span className="small muted mono" title="原始维度 ID">
                            {dimension.name}
                          </span>
                        ) : null}
                      </div>
                      <div className="rd-dim-score-group">
                        {deduct ? (
                          <span
                            className={`rd-dim-deduct${dimension.value === 0 ? ' is-zero' : ''}`}
                          >
                            {deduct}
                          </span>
                        ) : null}
                        <span className="rd-dim-score-val">{dimension.value} / 100</span>
                      </div>
                    </div>
                    <div className="rd-dim-bar-track">
                      <div
                        className={`rd-dim-bar-fill ${barClass(dimension.value)}`}
                        style={{ width: `${Math.max(dimension.value, dimension.value > 0 ? 2 : 0)}%` }}
                      />
                    </div>
                    <p className="rd-dim-reason">
                      {dimension.detail ||
                        meta?.description ||
                        '评分器未提供该维度的详细依据。'}
                    </p>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {requestedChanges.length > 0 ? (
        <section className="rd-panel">
          <div className="rd-panel-head">
            <h2 className="rd-panel-title">
              {syncError ? '故障排查与恢复建议' : '可执行的改进建议'}
            </h2>
            <span className="small muted">{requestedChanges.length} 项</span>
          </div>
          <div className="rd-suggestion-grid">
            {requestedChanges.map((change, index) => (
              <article className="rd-suggestion-card" key={`${change.area}-${index}`}>
                <div className="rd-inline-actions">
                  <Badge tone={syncError ? 'block' : 'warn'}>{change.priority}</Badge>
                  <strong style={{ fontSize: 13.5 }}>{change.area}</strong>
                </div>
                <p className="small" style={{ lineHeight: 1.55 }}>
                  {change.problem}
                </p>
                <p className="small muted" style={{ lineHeight: 1.55 }}>
                  <span>要求：</span>
                  {change.request}
                </p>
                <p className="small muted" style={{ lineHeight: 1.55 }}>
                  <span>验收信号：</span>
                  {change.acceptance_signal}
                </p>
              </article>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}