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
  const [timeoutSeconds, setTimeoutSeconds] = useState('600');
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
        timeoutSeconds: Number(timeoutSeconds) || 600,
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
      setFormError('This kernel is read-only. New runs are disabled.');
      return;
    }
    if (!envName) {
      setFormError('Select a scenario before starting a run.');
      return;
    }
    if (!agent) {
      setFormError('Select a target agent.');
      return;
    }
    if (!model.trim()) {
      setFormError('Enter a model for the target agent.');
      return;
    }
    const timeout = Number(timeoutSeconds);
    if (!Number.isFinite(timeout) || timeout <= 0) {
      setFormError('Timeout must be a positive number of seconds.');
      return;
    }
    const repeatCount = Number(repeats);
    if (!Number.isFinite(repeatCount) || repeatCount < 1) {
      setFormError('Repeats must be at least 1.');
      return;
    }
    if (maxCost.trim() !== '' && (!Number.isFinite(Number(maxCost)) || Number(maxCost) < 0)) {
      setFormError('Max cost must be a non-negative number.');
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
          <p className="eyebrow">New execution</p>
          <h1>New Run</h1>
          <p className="page-sub">
            Compose an <span className="mono">octagon-run-spec-v1</span> payload and hand
            it to the kernel.
          </p>
        </div>
        <Link to="/" className="btn btn-ghost">
          ← Runs
        </Link>
      </header>

      {displayOnly ? (
        <Notice tone="warn">
          This kernel is running in read-only mode. The form is available for inspection,
          but submitting a run is disabled.
        </Notice>
      ) : null}

      <div className="split">
        <form className="panel form-panel" onSubmit={(event) => void submit(event)}>
          <section className="form-section">
            <div className="section-head">
              <h2>Scenario</h2>
              <Badge tone="neutral">env_ref</Badge>
            </div>

            <label className="field" htmlFor="env-name">
              <span className="field-label">Environment</span>
              <select
                id="env-name"
                className="input"
                value={envName}
                onChange={(event) => setEnvName(event.target.value)}
              >
                <option value="">Select an environment…</option>
                {envs.map((env) => (
                  <option key={env.name} value={env.name} disabled={!env.available}>
                    {env.name}
                    {env.available ? '' : ' (unavailable)'}
                  </option>
                ))}
              </select>
            </label>

            {selectedEnv && !selectedEnv.available ? (
              <Notice tone="warn">
                {selectedEnv.load_error ?? 'This environment failed to load.'}
              </Notice>
            ) : null}

            <div className="field">
              <div className="field-label-row">
                <span className="field-label">Tasks</span>
                {tasks.length > 0 ? (
                  <span className="inline-actions">
                    <button
                      type="button"
                      className="linklike"
                      onClick={() => setTaskIds(tasks.map((task) => task.id))}
                    >
                      All
                    </button>
                    <button
                      type="button"
                      className="linklike"
                      onClick={() => setTaskIds([])}
                    >
                      None
                    </button>
                  </span>
                ) : null}
              </div>

              {loadingTasks ? (
                <LoadingState label="Loading tasks…" />
              ) : taskError ? (
                <Notice tone="error">Could not load tasks: {taskError}</Notice>
              ) : tasks.length === 0 ? (
                <p className="small muted">
                  {envName ? 'This environment has no tasks.' : 'Select an environment first.'}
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
                  ? 'No task selected — the kernel runs every task in the environment.'
                  : `${taskIds.length} task${taskIds.length === 1 ? '' : 's'} selected.`}
              </p>
            </div>
          </section>

          <section className="form-section">
            <div className="section-head">
              <h2>Target</h2>
              <Badge tone="neutral">target</Badge>
            </div>

            <div className="field-grid">
              <label className="field" htmlFor="agent">
                <span className="field-label">Agent</span>
                <select
                  id="agent"
                  className="input"
                  value={agent}
                  onChange={(event) => changeAgent(event.target.value)}
                >
                  <option value="fake">fake — deterministic smoke test</option>
                  {agents
                    .filter((entry) => entry.name !== 'fake')
                    .map((entry) => (
                      <option
                        key={entry.name}
                        value={entry.name}
                        disabled={!entry.available}
                      >
                        {entry.name}
                        {entry.available ? '' : ' (unavailable)'}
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
                <span className="field-label">Model</span>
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
              <span className="field-label">Policy mode</span>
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
                    {mode}
                  </option>
                ))}
              </select>
              <span className="hint">
                eval_unrestricted keeps the graded environment writable; prod_sandbox is
                the restrictive profile.
              </span>
            </label>
          </section>

          <section className="form-section">
            <div className="section-head">
              <h2>Budget</h2>
              <Badge tone="neutral">budget</Badge>
            </div>
            <div className="field-grid field-grid-3">
              <label className="field" htmlFor="timeout">
                <span className="field-label">Timeout (s)</span>
                <input
                  id="timeout"
                  className="input mono"
                  type="number"
                  min={1}
                  value={timeoutSeconds}
                  onChange={(event) => setTimeoutSeconds(event.target.value)}
                />
              </label>
              <label className="field" htmlFor="repeats">
                <span className="field-label">Repeats</span>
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
                <span className="field-label">Max cost (USD)</span>
                <input
                  id="max-cost"
                  className="input mono"
                  type="number"
                  min={0}
                  step="0.01"
                  placeholder="optional"
                  value={maxCost}
                  onChange={(event) => setMaxCost(event.target.value)}
                />
              </label>
            </div>
          </section>

          <section className="form-section">
            <div className="section-head">
              <h2>Assets</h2>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() =>
                setAssets((current) => [
                  ...current,
                  { kind: 'skill', source: '', asset_id: '', snapshot_hash: '' },
                ])
              }>
                + Add asset
              </button>
            </div>
            {assets.length === 0 ? (
              <p className="small muted">Optional skill / solution / plugin references.</p>
            ) : (
              <div className="asset-list">
                {assets.map((asset, index) => (
                  <div className="asset-row" key={index}>
                    <select
                      className="input"
                      aria-label={`Asset kind ${index + 1}`}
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
                      aria-label={`Asset source ${index + 1}`}
                      placeholder="source"
                      value={asset.source}
                      onChange={(event) => updateAsset(index, 'source', event.target.value)}
                    />
                    <input
                      className="input"
                      aria-label={`Asset id ${index + 1}`}
                      placeholder="asset id"
                      value={asset.asset_id}
                      onChange={(event) => updateAsset(index, 'asset_id', event.target.value)}
                    />
                    <input
                      className="input mono"
                      aria-label={`Asset snapshot hash ${index + 1}`}
                      placeholder="snapshot hash"
                      value={asset.snapshot_hash}
                      onChange={(event) =>
                        updateAsset(index, 'snapshot_hash', event.target.value)
                      }
                    />
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      aria-label={`Remove asset ${index + 1}`}
                      onClick={() =>
                        setAssets((current) => current.filter((_, i) => i !== index))
                      }
                    >
                      Remove
                    </button>
                  </div>
                ))}
              </div>
            )}
          </section>

          {formError ? <Notice tone="error">{formError}</Notice> : null}

          <div className="form-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting || displayOnly}
            >
              {submitting ? 'Starting…' : 'Start run'}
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
                <span className="card-title">Run spec preview</span>
                <span className="small muted mono">octagon-run-spec-v1</span>
              </div>
              <CopyButton text={specText} label="Copy JSON" />
            </div>
            <JsonView value={spec} testId="run-spec-preview" />
          </div>
        </aside>
      </div>
    </div>
  );
}