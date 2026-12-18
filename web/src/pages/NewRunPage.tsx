import { useEffect, useMemo, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import {
  createRun,
  describeError,
  getAgents,
  getBladeModels,
  getEnvTasks,
  getEnvs,
  getHealth,
  getModelProviders,
} from '../api/client';
import type { AgentInfo, EnvSummary, TaskSummary } from '../api/types';
import { Badge } from '../components/Badges';
import { CopyButton } from '../components/CopyButton';
import { JsonView } from '../components/JsonView';
import { LoadingState, Notice } from '../components/StateMessage';
import { prettyJson } from '../lib/format';
import { buildRunSpec, createRunId } from '../lib/runSpec';
import type { AssetDraft } from '../lib/runSpec';

const POLICY_MODES = ['eval_unrestricted', 'prod_sandbox'] as const;
const ASSET_KINDS = ['skill', 'solution', 'plugin', 'miniapp'] as const;

export function NewRunPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const initialEnv = searchParams.get('env') ?? '';

  const [envs, setEnvs] = useState<EnvSummary[]>([]);
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [modelSuggestions, setModelSuggestions] = useState<string[]>([]);
  const [displayOnly, setDisplayOnly] = useState(false);

  const [envName, setEnvName] = useState(initialEnv);
  const [taskIds, setTaskIds] = useState<string[]>([]);
  const [agent, setAgent] = useState('fake');
  const [model, setModel] = useState('fake/model');
  const [policyMode, setPolicyMode] =
    useState<(typeof POLICY_MODES)[number]>('eval_unrestricted');
  const [timeoutSeconds, setTimeoutSeconds] = useState('');
  const [repeats, setRepeats] = useState('1');
  const [maxCost, setMaxCost] = useState('');
  const [assets, setAssets] = useState<AssetDraft[]>([]);

  const [loadingTasks, setLoadingTasks] = useState(false);
  const [taskError, setTaskError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const runId = useMemo(() => createRunId(), []);

  useEffect(() => {
    let active = true;
    void Promise.allSettled([
      getEnvs(),
      getAgents(),
      getBladeModels(),
      getModelProviders(),
      getHealth(),
    ]).then(([envsResult, agentsResult, bladeResult, providerResult, healthResult]) => {
      if (!active) return;
      if (envsResult.status === 'fulfilled') {
        const loaded = envsResult.value;
        setEnvs(loaded);
        setEnvName((current) => current || loaded.find((env) => env.available)?.name || loaded[0]?.name || '');
      }
      if (agentsResult.status === 'fulfilled') setAgents(agentsResult.value);
      const suggestions: string[] = [];
      if (bladeResult.status === 'fulfilled') suggestions.push(...bladeResult.value);
      if (providerResult.status === 'fulfilled') suggestions.push(...providerResult.value);
      setModelSuggestions(Array.from(new Set(suggestions)).sort((a, b) => a.localeCompare(b)));
      if (healthResult.status === 'fulfilled') {
        setDisplayOnly(healthResult.value.display_only === true);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    if (!envName) {
      setTasks([]);
      setTaskIds([]);
      return;
    }
    setLoadingTasks(true);
    setTaskError(null);
    void getEnvTasks(envName)
      .then((loaded) => {
        if (!active) return;
        setTasks(loaded);
        setTaskIds(loaded.map((task) => task.id));
      })
      .catch((error: unknown) => {
        if (!active) return;
        setTasks([]);
        setTaskIds([]);
        setTaskError(describeError(error));
      })
      .finally(() => {
        if (active) setLoadingTasks(false);
      });
    return () => {
      active = false;
    };
  }, [envName]);

  const selectedEnv = envs.find((env) => env.name === envName);

  const spec = useMemo(
    () =>
      buildRunSpec({
        runId,
        envName,
        taskIds,
        agent,
        model,
        policyMode,
        timeoutSeconds: timeoutSeconds.trim() === '' ? null : Number(timeoutSeconds),
        repeats: Number(repeats) || 1,
        maxCostUsd: maxCost.trim() === '' ? null : Number(maxCost),
        assets,
      }),
    [
      runId,
      envName,
      taskIds,
      agent,
      model,
      policyMode,
      timeoutSeconds,
      repeats,
      maxCost,
      assets,
    ],
  );

  const specText = useMemo(() => prettyJson(spec), [spec]);

  const toggleTask = (id: string) => {
    setTaskIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  };

  const changeAgent = (value: string) => {
    setAgent(value);
    const info = agents.find((entry) => entry.name === value);
    if (value === 'fake') {
      setModel('fake/model');
    } else if (info?.default_model) {
      setModel(info.default_model);
    } else if (model === 'fake/model') {
      setModel('');
    }
  };

  const updateAsset = (index: number, key: keyof AssetDraft, value: string) => {
    setAssets((current) =>
      current.map((asset, position) =>
        position === index ? { ...asset, [key]: value } : asset,
      ),
    );
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    if (displayOnly) {
      setFormError('执行内核处于只读模式，无法新建执行。');
      return;
    }
    if (!envName) {
      setFormError('请先选择场景再发起执行。');
      return;
    }
    if (!agent) {
      setFormError('请选择目标 Agent。');
      return;
    }
    if (!model.trim()) {
      setFormError('请为目标 Agent 填写模型。');
      return;
    }
    if (
      timeoutSeconds.trim() !== '' &&
      (!Number.isFinite(Number(timeoutSeconds)) || Number(timeoutSeconds) <= 0)
    ) {
      setFormError('超时时间若填写，必须是大于 0 的秒数。');
      return;
    }
    const repeatCount = Number(repeats);
    if (!Number.isFinite(repeatCount) || repeatCount < 1) {
      setFormError('重复次数至少为 1。');
      return;
    }
    if (maxCost.trim() !== '' && (!Number.isFinite(Number(maxCost)) || Number(maxCost) < 0)) {
      setFormError('成本上限必须是非负数。');
      return;
    }

    setSubmitting(true);
    try {
      const result = await createRun(spec);
      navigate(`/runs/${encodeURIComponent(result.run_id)}`);
    } catch (error) {
      setFormError(describeError(error));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <p className="eyebrow">新建执行</p>
          <h1>新建执行</h1>
          <p className="page-sub">
            编排一份 <span className="mono">octagon-run-spec-v1</span> 载荷，提交给执行内核。
          </p>
        </div>
        <Link to="/" className="btn btn-ghost">
          ← 执行记录
        </Link>
      </header>

      {displayOnly ? (
        <Notice tone="warn">
          执行内核当前处于只读模式。表单可用于查看，但无法提交执行。
        </Notice>
      ) : null}

      <div className="split">
        <form className="panel form-panel" onSubmit={(event) => void submit(event)}>
          <section className="form-section">
            <div className="section-head">
              <h2>场景与任务</h2>
              <Badge tone="neutral">env_ref</Badge>
            </div>

            <label className="field" htmlFor="env-name">
              <span className="field-label">场景</span>
              <select
                id="env-name"
                className="input"
                value={envName}
                onChange={(event) => setEnvName(event.target.value)}
              >
                <option value="">选择场景…</option>
                {envs.map((env) => (
                  <option key={env.name} value={env.name} disabled={!env.available}>
                    {env.name}
                    {env.available ? '' : '（不可用）'}
                  </option>
                ))}
              </select>
            </label>

            {selectedEnv && !selectedEnv.available ? (
              <Notice tone="warn">
                {selectedEnv.load_error ?? '该场景加载失败。'}
              </Notice>
            ) : null}

            <div className="field">
              <div className="field-label-row">
                <span className="field-label">任务</span>
                {tasks.length > 0 ? (
                  <span className="inline-actions">
                    <button
                      type="button"
                      className="linklike"
                      onClick={() => setTaskIds(tasks.map((task) => task.id))}
                    >
                      全选
                    </button>
                    <button
                      type="button"
                      className="linklike"
                      onClick={() => setTaskIds([])}
                    >
                      清空
                    </button>
                  </span>
                ) : null}
              </div>

              {loadingTasks ? (
                <LoadingState label="正在加载任务…" />
              ) : taskError ? (
                <Notice tone="error">无法加载任务：{taskError}</Notice>
              ) : tasks.length === 0 ? (
                <p className="small muted">
                  {envName ? '该场景暂无任务。' : '请先选择场景。'}
                </p>
              ) : (
                <div className="task-list">
                  {tasks.map((task) => (
                    <label key={task.id} className="check-row">
                      <input
                        type="checkbox"
                        checked={taskIds.includes(task.id)}
                        onChange={() => toggleTask(task.id)}
                      />
                      <span className="check-body">
                        <span className="mono">{task.id}</span>
                        <span className="small muted task-prompt">{task.prompt}</span>
                      </span>
                      <Badge tone="neutral">{task.timeout_seconds}s</Badge>
                    </label>
                  ))}
                </div>
              )}
              <p className="hint">
                {taskIds.length === 0
                  ? '未选择任务 —— 内核将运行该场景下的全部任务。'
                  : `已选择 ${taskIds.length} 个任务。`}
              </p>
            </div>
          </section>

          <section className="form-section">
            <div className="section-head">
              <h2>目标 Agent 与模型</h2>
              <Badge tone="neutral">target</Badge>
            </div>

            <div className="field-grid">
              <label className="field" htmlFor="agent">
                <span className="field-label">目标 Agent</span>
                <select
                  id="agent"
                  className="input"
                  value={agent}
                  onChange={(event) => changeAgent(event.target.value)}
                >
                  <option value="fake">fake（本地确定性冒烟）</option>
                  {agents
                    .filter((entry) => entry.name !== 'fake')
                    .map((entry) => (
                      <option
                        key={entry.name}
                        value={entry.name}
                        disabled={!entry.available}
                      >
                        {entry.name}
                        {entry.available ? '' : '（不可用）'}
                      </option>
                    ))}
                </select>
                {agent !== 'fake' && agents.find((entry) => entry.name === agent)?.reason ? (
                  <span className="hint">
                    {agents.find((entry) => entry.name === agent)?.reason}
                  </span>
                ) : null}
              </label>

              <label className="field" htmlFor="model">
                <span className="field-label">模型</span>
                <input
                  id="model"
                  className="input mono"
                  list="model-suggestions"
                  value={model}
                  placeholder="provider/model"
                  onChange={(event) => setModel(event.target.value)}
                />
                <datalist id="model-suggestions">
                  {modelSuggestions.map((suggestion) => (
                    <option key={suggestion} value={suggestion} />
                  ))}
                </datalist>
              </label>
            </div>

            <label className="field" htmlFor="policy-mode">
              <span className="field-label">策略模式 (policy_mode)</span>
              <select
                id="policy-mode"
                className="input"
                value={policyMode}
                onChange={(event) =>
                  setPolicyMode(event.target.value as (typeof POLICY_MODES)[number])
                }
              >
                {POLICY_MODES.map((mode) => (
                  <option key={mode} value={mode}>
                    {mode === 'eval_unrestricted'
                      ? '评测全权限 (eval_unrestricted)'
                      : '生产最小权限 (prod_sandbox)'}
                  </option>
                ))}
              </select>
              <span className="hint">
                eval_unrestricted 保留评测环境的可写权限；prod_sandbox 是限制更严格的配置。
              </span>
            </label>
          </section>

          <section className="form-section">
            <div className="section-head">
              <h2>预算与策略</h2>
              <Badge tone="neutral">budget</Badge>
            </div>
            <div className="field-grid field-grid-3">
              <label className="field" htmlFor="timeout">
                <span className="field-label">超时（秒，可选）</span>
                <input
                  id="timeout"
                  className="input mono"
                  type="number"
                  min={1}
                  placeholder="默认跟随任务"
                  value={timeoutSeconds}
                  onChange={(event) => setTimeoutSeconds(event.target.value)}
                />
              </label>
              <label className="field" htmlFor="repeats">
                <span className="field-label">重复次数</span>
                <input
                  id="repeats"
                  className="input mono"
                  type="number"
                  min={1}
                  value={repeats}
                  onChange={(event) => setRepeats(event.target.value)}
                />
              </label>
              <label className="field" htmlFor="max-cost">
                <span className="field-label">成本上限（USD）</span>
                <input
                  id="max-cost"
                  className="input mono"
                  type="number"
                  min={0}
                  step="0.01"
                  placeholder="可选"
                  value={maxCost}
                  onChange={(event) => setMaxCost(event.target.value)}
                />
              </label>
            </div>
          </section>

          <section className="form-section">
            <details className="advanced-box">
              <summary className="section-head" style={{ cursor: 'pointer' }}>
                <h2>高级选项：挂载资产（可选{assets.length > 0 ? ` · ${assets.length}` : ''}）</h2>
                <span className="small muted">对接 blade-hub 时使用，日常测试留空即可</span>
              </summary>
              <div style={{ marginTop: 12 }}>
                <p className="small muted" style={{ marginBottom: 10 }}>
                  用于向 Agent 额外注入来自 <span className="mono">blade-hub</span> 的版本化资产快照（如 Skill / Solution / Plugin / MiniApp），供 Skill Studio 等上层系统做资产对照评测。普通执行无需填写。
                </p>
                <div style={{ marginBottom: 10 }}>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() =>
                      setAssets((current) => [
                        ...current,
                        { kind: 'skill', source: 'blade-hub', asset_id: '', snapshot_hash: '' },
                      ])
                    }
                  >
                    + 添加资产
                  </button>
                </div>
                {assets.length === 0 ? null : (
                  <div className="asset-list">
                    {assets.map((asset, index) => (
                      <div className="asset-row" key={index}>
                        <select
                          className="input"
                          aria-label={`资产类型 ${index + 1}`}
                          value={asset.kind}
                          onChange={(event) => updateAsset(index, 'kind', event.target.value)}
                        >
                          {ASSET_KINDS.map((kind) => (
                            <option key={kind} value={kind}>
                              {kind}
                            </option>
                          ))}
                        </select>
                        <input
                          className="input"
                          aria-label={`资产来源 ${index + 1}`}
                          placeholder="来源（如 blade-hub）"
                          value={asset.source}
                          onChange={(event) => updateAsset(index, 'source', event.target.value)}
                        />
                        <input
                          className="input"
                          aria-label={`资产 ID ${index + 1}`}
                          placeholder="资产 ID"
                          value={asset.asset_id}
                          onChange={(event) => updateAsset(index, 'asset_id', event.target.value)}
                        />
                        <input
                          className="input mono"
                          aria-label={`资产快照哈希 ${index + 1}`}
                          placeholder="快照哈希（sha256:...）"
                          value={asset.snapshot_hash}
                          onChange={(event) =>
                            updateAsset(index, 'snapshot_hash', event.target.value)
                          }
                        />
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          aria-label={`移除资产 ${index + 1}`}
                          onClick={() =>
                            setAssets((current) => current.filter((_, i) => i !== index))
                          }
                        >
                          移除
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </details>
          </section>

          {formError ? <Notice tone="error">{formError}</Notice> : null}

          <div className="form-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting || displayOnly}
            >
              {submitting ? '发起中…' : '发起执行'}
            </button>
            <span className="small muted">
              POST <span className="mono">/api/v1/runs</span>
            </span>
          </div>
        </form>

        <aside className="preview-panel">
          <div className="preview-card">
            <div className="card-head">
              <div>
                <span className="card-title">RunSpec v1 实时预览</span>
                <span className="small muted mono">octagon-run-spec-v1</span>
              </div>
              <CopyButton text={specText} label="复制" copiedLabel="已复制" />
            </div>
            <JsonView value={spec} testId="run-spec-preview" />
          </div>
        </aside>
      </div>
    </div>
  );
}