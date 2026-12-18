import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  describeError,
  getEnvInput,
  getEnvInputs,
  getEnvMeta,
  getEnvTasks,
  getEnvs,
} from '../api/client';
import type { EnvMeta, EnvSummary, InputFile, TaskSummary } from '../api/types';
import { Badge } from '../components/Badges';
import { EmptyState, ErrorNotice, LoadingState, Notice } from '../components/StateMessage';
import { formatBytes } from '../lib/format';

export function EnvsPage() {
  const [envs, setEnvs] = useState<EnvSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [selectedName, setSelectedName] = useState<string | null>(null);

  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [meta, setMeta] = useState<EnvMeta | null>(null);
  const [inputs, setInputs] = useState<InputFile[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const [selectedInput, setSelectedInput] = useState<string | null>(null);
  const [inputContent, setInputContent] = useState<string | null>(null);
  const [inputLoading, setInputLoading] = useState(false);
  const [inputError, setInputError] = useState<string | null>(null);

  const load = () => {
    setLoading(true);
    setError(null);
    void getEnvs()
      .then((loaded) => {
        setEnvs(loaded);
        setSelectedName((current) =>
          current && loaded.some((env) => env.name === current) ? current : null,
        );
      })
      .catch((reason: unknown) => setError(describeError(reason)))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  const selectedEnv = envs.find((env) => env.name === selectedName) ?? null;

  useEffect(() => {
    let active = true;
    if (!selectedName) {
      setTasks([]);
      setMeta(null);
      setInputs([]);
      setDetailError(null);
      return;
    }
    setDetailLoading(true);
    setDetailError(null);
    setSelectedInput(null);
    setInputContent(null);
    setInputError(null);
    void Promise.allSettled([
      getEnvTasks(selectedName),
      getEnvMeta(selectedName),
      getEnvInputs(selectedName),
    ])
      .then(([tasksResult, metaResult, inputsResult]) => {
        if (!active) return;
        setTasks(tasksResult.status === 'fulfilled' ? tasksResult.value : []);
        setMeta(metaResult.status === 'fulfilled' ? metaResult.value : null);
        setInputs(inputsResult.status === 'fulfilled' ? inputsResult.value : []);
        const failures = [tasksResult, metaResult, inputsResult].find(
          (result) => result.status === 'rejected',
        );
        if (failures && failures.status === 'rejected') {
          setDetailError(describeError(failures.reason));
        }
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedName]);

  useEffect(() => {
    let active = true;
    if (!selectedName || !selectedInput) {
      setInputContent(null);
      setInputError(null);
      return;
    }
    setInputLoading(true);
    setInputError(null);
    setInputContent(null);
    void getEnvInput(selectedName, selectedInput)
      .then((text) => {
        if (active) setInputContent(text);
      })
      .catch((reason: unknown) => {
        if (active) setInputError(describeError(reason));
      })
      .finally(() => {
        if (active) setInputLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedName, selectedInput]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return envs;
    return envs.filter((env) =>
      [env.name, env.category, env.description].join(' ').toLowerCase().includes(needle),
    );
  }, [envs, query]);

  const toggleEnv = (name: string) => {
    setSelectedName((current) => (current === name ? null : name));
  };

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <p className="eyebrow">场景目录</p>
          <h1>场景目录</h1>
          <p className="page-sub">
            当前内核已加载的场景，包含评分维度与任务输入物料。
          </p>
        </div>
        <div className="inline-actions">
          <Badge tone="neutral">{envs.length} 个场景</Badge>
          <input
            className="input search"
            type="search"
            value={query}
            placeholder="筛选场景…"
            aria-label="搜索场景"
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      </header>

      {loading ? <LoadingState label="正在加载场景…" /> : null}
      {error ? <ErrorNotice message={error} onRetry={load} /> : null}

      {!loading && !error && envs.length === 0 ? (
        <EmptyState
          title="尚未加载任何场景"
          detail="请把内核指向一个场景目录后重启。"
        />
      ) : null}

      {filtered.length > 0 ? (
        <div className="env-grid">
          {filtered.map((env) => (
            <article
              key={env.name}
              className={`env-card ${selectedName === env.name ? 'is-active' : ''}`}
            >
              <div
                className="env-card-body"
                role="button"
                tabIndex={0}
                aria-expanded={selectedName === env.name}
                onClick={() => toggleEnv(env.name)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    toggleEnv(env.name);
                  }
                }}
              >
                <div className="env-card-head">
                  <h2 className="mono env-name">{env.name}</h2>
                  <div className="inline-actions">
                    {env.category ? <Badge tone="neutral">{env.category}</Badge> : null}
                    {env.multi_turn ? <Badge tone="neutral">multi-turn</Badge> : null}
                    {!env.available ? <Badge tone="block">不可用</Badge> : null}
                  </div>
                </div>
                <p className="env-desc">{env.description || '暂无描述。'}</p>
                <div className="env-facts">
                  <span>{env.task_count} 个任务</span>
                  <span>{env.tool_count} 个工具</span>
                  {env.pass_threshold !== null ? (
                    <span>通过线 ≥ {env.pass_threshold}</span>
                  ) : null}
                </div>
                {env.dimensions.length > 0 ? (
                  <div className="chips">
                    {env.dimensions.map((dimension) => (
                      <span
                        key={dimension.name}
                        className="chip"
                        title={dimension.description || dimension.method || dimension.name}
                      >
                        {dimension.name}
                        <span className="chip-weight mono">{dimension.weight}</span>
                      </span>
                    ))}
                  </div>
                ) : null}
                {env.prerequisite_warnings.length > 0 ? (
                  <ul className="warning-list">
                    {env.prerequisite_warnings.map((warning) => (
                      <li key={warning}>{warning}</li>
                    ))}
                  </ul>
                ) : null}
                {env.load_error ? <p className="small danger">{env.load_error}</p> : null}
              </div>
              <div className="env-card-foot">
                <span className="small muted">
                  {selectedName === env.name ? '收起详情' : '点击查看'}
                </span>
                {env.available ? (
                  <Link
                    to={`/new?env=${encodeURIComponent(env.name)}`}
                    className="btn btn-ghost btn-sm"
                  >
                    使用此场景发起执行 →
                  </Link>
                ) : (
                  <span className="small muted">已禁用执行</span>
                )}
              </div>
            </article>
          ))}
        </div>
      ) : null}

      {!loading && !error && envs.length > 0 && filtered.length === 0 ? (
        <EmptyState title="没有匹配的场景" detail="调整搜索关键词试试。" />
      ) : null}

      {selectedName ? (
        <section className="panel env-detail" aria-label={`${selectedName} 详情`}>
          <div className="card-head">
            <div>
              <h2 className="card-title mono">{selectedName}</h2>
              <span className="small muted">任务 · 输入物料 · meta.yaml</span>
            </div>
            <div className="inline-actions">
              {selectedEnv?.available ? (
                <Link
                  to={`/new?env=${encodeURIComponent(selectedName)}`}
                  className="btn btn-primary btn-sm"
                >
                  使用此场景发起执行
                </Link>
              ) : null}
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setSelectedName(null)}
              >
                关闭
              </button>
            </div>
          </div>

          {detailLoading ? <LoadingState label="正在加载场景详情…" /> : null}
          {detailError ? <ErrorNotice message={detailError} /> : null}

          {!detailLoading ? (
            <div className="env-detail-grid">
              <div>
                <h3 className="detail-title">任务列表</h3>
                {tasks.length === 0 ? (
                  <p className="small muted">暂无任务。</p>
                ) : (
                  <ul className="detail-list">
                    {tasks.map((task) => (
                      <li key={task.id}>
                        <div>
                          <div className="inline-actions">
                            <span className="mono">{task.id}</span>
                            {task.multi_turn ? (
                              <Badge tone="neutral">multi-turn</Badge>
                            ) : null}
                          </div>
                          <p className="small muted task-prompt">
                            {task.prompt || '暂无任务描述。'}
                          </p>
                        </div>
                        <span className="small muted mono">{task.timeout_seconds}s</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div>
                <h3 className="detail-title">输入物料</h3>
                {inputs.length === 0 ? (
                  <p className="small muted">暂无输入物料。</p>
                ) : (
                  <div className="input-files">
                    {inputs.map((file) => (
                      <button
                        key={file.path}
                        type="button"
                        className={`file-row ${
                          selectedInput === file.path ? 'is-active' : ''
                        }`}
                        onClick={() => setSelectedInput(file.path)}
                        disabled={file.too_large}
                        title={file.too_large ? '文件过大，无法预览' : file.path}
                      >
                        <span className="mono file-path">{file.path}</span>
                        <span className="small muted">
                          {file.too_large ? '过大' : formatBytes(file.size)}
                        </span>
                      </button>
                    ))}
                  </div>
                )}

                {selectedInput ? (
                  <div className="input-preview">
                    <div className="card-head">
                      <span className="small mono">{selectedInput}</span>
                    </div>
                    {inputLoading ? <LoadingState label="正在加载输入物料…" /> : null}
                    {inputError ? <ErrorNotice message={inputError} /> : null}
                    {inputContent !== null ? (
                      <pre className="code-block">{inputContent}</pre>
                    ) : null}
                  </div>
                ) : null}
              </div>

              <div className="meta-pane">
                <h3 className="detail-title">meta.yaml 原文</h3>
                {meta?.meta_yaml ? (
                  <pre className="code-block meta-yaml">{meta.meta_yaml}</pre>
                ) : (
                  <Notice tone="neutral">未返回 meta.yaml。</Notice>
                )}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}