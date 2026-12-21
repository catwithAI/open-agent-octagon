import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import App from '../App';

/**
 * Node 25 ships an experimental `localStorage` global without the Web Storage
 * methods, and it shadows jsdom's implementation inside the test window.
 * Install a small in-memory shim so the theme preference can be exercised.
 */
function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? (store.get(key) as string) : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

Object.defineProperty(window, 'localStorage', {
  configurable: true,
  value: createMemoryStorage(),
});

interface MockResponse {
  status?: number;
  body?: unknown;
  headers?: Record<string, string>;
}

type MockRoute = MockResponse | ((init?: RequestInit) => MockResponse);

function ok(body: unknown, status = 200): MockResponse {
  return { status, body };
}

function installFetch(routes: Record<string, MockRoute>) {
  const entries = Object.entries(routes).sort(
    ([left], [right]) => right.length - left.length,
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    const path = url.split('?')[0];
    let matched: MockRoute | undefined;
    for (const [key, value] of entries) {
      const keyPath = key.split('?')[0];
      if (
        url === key ||
        path === keyPath ||
        path.startsWith(keyPath.endsWith('/') ? keyPath : `${keyPath}/`)
      ) {
        matched = value;
        break;
      }
    }
    const resolved =
      typeof matched === 'function'
        ? matched(init)
        : (matched ?? {
            status: 404,
            body: { detail: { code: 'not_found', message: `no mock: ${url}` } },
          });
    const status = resolved.status ?? 200;
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers({
        'content-type': 'application/json',
        ...(resolved.headers ?? {}),
      }),
      json: async () => resolved.body,
      text: async () =>
        typeof resolved.body === 'string'
          ? resolved.body
          : resolved.body === undefined
            ? ''
            : JSON.stringify(resolved.body),
    } as Response;
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

const health = { ok: true, display_only: false };

const emptyRuns = { items: [], total: 0 };

const evidenceBundle = {
  schema_version: 'octagon-evidence-bundle-v1',
  attempt_id: 'att_1',
  run_id: 'run_1',
  execution_status: 'completed',
  failure_kind: null,
  provenance: {
    schema_version: 'octagon-attempt-provenance-v1',
    env_dir_hash: 'abcdef1234567890abcdef',
    task_hash: 'taskhash1234567890',
    agent: 'fake',
    agent_cli_version: '1.2.3',
    model_declared: 'fake/model',
    model_verified: 'fake/model',
    model_integrity: 'verified',
  },
  evidence: {
    atif_uri: 'file:///tmp/atif.json',
    artifacts_dir: null,
    artifacts_manifest_hash: null,
    wire_summary: {
      coverage: 'full',
      claims_checked: 3,
      unverified_claims: 0,
      security_events: [],
    },
  },
  cost: {
    source: 'local_estimate',
    status: 'settled',
    total_usd: 0.0123,
    prompt_tokens: 100,
    completion_tokens: 50,
    duration_seconds: 3.5,
  },
};

const passVerdict = {
  schema_version: 'octagon-verdict-v1',
  verdict_id: 'vrd_att_1',
  attempt_id: 'att_1',
  decision: 'pass',
  decision_reason: 'All hard gates passed.',
  provenance: evidenceBundle.provenance,
  hard_gates: [
    {
      id: 'L1.schema',
      layer: 'L1',
      status: 'pass',
      probe_certified: true,
      detail: 'evidence validates against the contract',
    },
  ],
  soft_findings: [],
  requested_changes: [],
  diff_vs_baseline: null,
  replay_cmd: 'octagon replay --verdict vrd_att_1',
};

const demoDimensions = [
  {
    name: 'deliverable_structure',
    weight: 0.25,
    description: '交付文件结构完整、页数与章节符合要求。',
  },
  {
    name: 'content_accuracy',
    weight: 0.35,
    description: '逐页比对源数据与正文指标。',
  },
  {
    name: 'visual_layout',
    weight: 0.25,
    description: '检查版式对齐、留白与安全边距。',
  },
  {
    name: 'tool_efficiency',
    weight: 0.15,
    description: '统计工具调用命中率、重试次数与 token 性价比。',
  },
];

const demoEnv = {
  name: 'demo',
  description: 'Demo 文档交付场景',
  category: 'docs',
  task_count: 1,
  tool_count: 4,
  pass_threshold: 70,
  dimensions: demoDimensions,
  available: true,
  load_error: null,
  prerequisite_warnings: [],
  multi_turn: false,
};

const scoreAttempt = {
  id: 'att_1',
  run_id: 'run_1',
  task_id: 'task_a',
  env_name: 'demo',
  agent_name: 'claude-code',
  model: 'claude-sonnet-4-5',
  status: 'completed',
  current_stage: 'completed',
  score_total: 86,
  duration_ms: 112000,
  cost_estimate: 0.48,
  error_code: null,
  error_message: null,
  failure_kind: null,
  scores: [
    {
      dimension: 'deliverable_structure',
      value: 100,
      detail: '10 页 PPTX 结构完整、OOXML 校验无损坏，页数符合要求。',
    },
    {
      dimension: 'content_accuracy',
      value: 82,
      detail: '第 6 页华东区同比增速引用为 +24.6%，源表实测为 +24.2%，偏差 0.4%。',
    },
    {
      dimension: 'visual_layout',
      value: 80,
      detail: '版式配色克制统一；第 8 页底部备注栏略接近安全边距。',
    },
    {
      dimension: 'tool_efficiency',
      value: 85,
      detail: '先读源数据再编码并自动运行版式检查；出现 1 次参数报错重试。',
    },
  ],
  external_refs: {
    agent_stats: {
      root: {
        input_tokens: 118400,
        output_tokens: 24400,
        tool_call_count: 12,
        thinking_count: 8,
      },
    },
    model_used: 'claude-sonnet-4-5',
    blade_base_url: 'https://blade.internal',
    blade_session_id: 'ba_sess_9f21c8a4',
  },
  token_usage: { input_tokens: 118400, output_tokens: 24400 },
  cost: { total_usd: 0.48, source: 'wire_exact', priced: true },
  tool_call_count: 12,
  thinking_count: 8,
  event_count: 64,
  model_integrity_status: 'verified',
};

const scoreVerdict = {
  ...passVerdict,
  requested_changes: [
    {
      priority: 'high',
      area: '内容准确性',
      problem: '第 6 页同比增速引用偏差',
      request: '将 +24.6% 校准为源表原始值 +24.2%',
      acceptance_signal: '偏差归零且重新生成页面预览',
    },
  ],
};

function runPayload(overrides: Record<string, unknown>) {
  return {
    id: 'run_1',
    env_name: 'demo',
    task_id: 'task_a',
    status: 'completed',
    created_at: '2026-12-18T12:00:00Z',
    attempts: [
      {
        id: 'att_1',
        agent_name: 'claude-code',
        model: 'claude-sonnet-4-5',
        status: 'completed',
        score_total: 86,
      },
    ],
    ...overrides,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe('Octagon 执行内核控制台', () => {
  it('navigates between 执行记录, 场景目录 and 新建执行', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/agents': ok([]),
      '/api/envs': ok([]),
      '/api/v1/runs?limit=50&offset=0': ok(emptyRuns),
      '/api/blade/models': ok({ models: [] }),
      '/api/models/providers': ok({ providers: [] }),
    });

    renderAt('/');

    expect(await screen.findByRole('heading', { name: '执行记录' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link', { name: '场景目录' }));
    expect(await screen.findByRole('heading', { name: '场景目录' })).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('link', { name: '+ 新建执行' })[0]);
    expect(await screen.findByRole('heading', { name: '新建执行' })).toBeInTheDocument();
  });

  it('marks the kernel read-only and disables 新建执行 when display_only is set', async () => {
    installFetch({
      '/api/healthz': ok({ ok: true, display_only: true }),
      '/api/agents': ok([]),
      '/api/envs': ok([]),
      '/api/v1/runs?limit=50&offset=0': ok(emptyRuns),
    });

    renderAt('/');

    expect(await screen.findByText('只读模式')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '+ 新建执行' })).toBeDisabled();
  });

  it('renders run summaries and filters the run table', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/agents': ok([
        { name: 'fake', status: 'available' },
        { name: 'claude-code', status: 'available' },
        { name: 'codex', status: 'not_found', detail: 'codex not installed' },
      ]),
      '/api/envs': ok([
        { name: 'demo-env', available: true, dimensions: [] },
        { name: 'other-env', available: true, dimensions: [] },
        { name: 'broken-env', available: false, dimensions: [] },
      ]),
      '/api/v1/runs?limit=50&offset=0': ok({
        total: 2,
        items: [
          {
            id: 'run_abc',
            env_name: 'demo-env',
            task_id: 'task_a',
            status: 'completed',
            created_at: '2026-12-18T10:00:00Z',
            attempts: [
              {
                id: 'att_1',
                agent_name: 'fake',
                model: 'fake/model',
                status: 'completed',
                duration_ms: 3500,
                money: { audited_cost_usd: 0.012 },
              },
            ],
          },
          {
            id: 'run_def',
            env_name: 'other-env',
            task_id: 'task_b',
            status: 'running',
            created_at: '2026-12-18T11:00:00Z',
            attempts: [
              {
                id: 'att_2',
                agent_name: 'claude-code',
                model: 'claude-x',
                status: 'running',
              },
            ],
          },
        ],
      }),
    });

    renderAt('/');

    expect(await screen.findByText('run_abc')).toBeInTheDocument();
    expect(screen.getByTestId('stat-total')).toHaveTextContent('2');
    expect(screen.getByTestId('stat-running')).toHaveTextContent('1');
    expect(screen.getByTestId('stat-agents')).toHaveTextContent('2');
    expect(screen.getByTestId('stat-envs')).toHaveTextContent('2');

    expect(screen.getByText('总执行数')).toBeInTheDocument();
    expect(screen.getByText('就绪 Agent')).toBeInTheDocument();
    expect(screen.getByText('已加载场景')).toBeInTheDocument();

    const row = screen.getByRole('link', { name: 'run_abc' }).closest('tr');
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent('demo-env');
    expect(row).toHaveTextContent('fake × fake/model');
    expect(row).toHaveTextContent('已完成');
    expect(row).toHaveTextContent('3.5s');
    expect(row).toHaveTextContent('$0.0120');

    fireEvent.click(screen.getByRole('button', { name: '已完成' }));
    expect(screen.queryByText('run_def')).not.toBeInTheDocument();
    expect(screen.getByText('run_abc')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '全部' }));
    fireEvent.change(screen.getByLabelText('搜索执行记录'), {
      target: { value: 'run_def' },
    });
    expect(screen.queryByText('run_abc')).not.toBeInTheDocument();
    expect(screen.getByText('run_def')).toBeInTheDocument();
  });

  it('builds a RunSpec v1 payload and submits it', async () => {
    const fetchMock = installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([
        {
          name: 'demo',
          description: 'Demo env',
          category: 'coding',
          task_count: 1,
          tool_count: 2,
          pass_threshold: 80,
          dimensions: [],
          available: true,
          load_error: null,
          prerequisite_warnings: [],
          multi_turn: false,
        },
      ]),
      '/api/envs/demo/tasks': ok([
        { id: 'task_a', prompt: 'Do the thing', timeout_seconds: 30, multi_turn: false },
      ]),
      '/api/agents': ok([
        { name: 'fake', status: 'available' },
        { name: 'claude-code', status: 'available', default_model: 'claude-x' },
      ]),
      '/api/blade/models': ok({ models: [{ id: 'blade-1' }, 'blade-2'] }),
      '/api/models/providers': ok({
        providers: { openai: { models: ['gpt-x'], default_model: 'gpt-x' } },
      }),
      '/api/v1/runs': (init) =>
        init?.method === 'POST'
          ? ok({ run_id: 'run_new', attempt_ids: ['att_new'], status: 'completed' }, 201)
          : ok(emptyRuns),
      '/api/v1/runs/run_new': ok({
        id: 'run_new',
        env_name: 'demo',
        task_id: 'task_a',
        status: 'completed',
        created_at: '2026-12-18T12:00:00Z',
        attempts: [
          { id: 'att_new', agent_name: 'claude-code', model: 'claude-x', status: 'completed' },
        ],
      }),
      '/api/v1/attempts/att_new/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_new',
        run_id: 'run_new',
      }),
      '/api/v1/attempts/att_new/verdict': ok({
        ...passVerdict,
        attempt_id: 'att_new',
      }),
    });

    renderAt('/new?env=demo');

    expect(await screen.findByRole('checkbox')).toBeChecked();
    const preview = await screen.findByTestId('run-spec-preview');
    expect(preview.textContent).toContain('"name": "demo"');
    expect(preview.textContent).toContain('"task_ids"');
    expect(preview.textContent).toContain('"caller": "octagon-console"');

    expect(screen.getByText('场景与任务')).toBeInTheDocument();
    expect(screen.getByText('目标 Agent 与模型')).toBeInTheDocument();
    expect(screen.getByText('预算与策略')).toBeInTheDocument();
    expect(screen.getByText(/高级选项：挂载资产（可选/)).toBeInTheDocument();
    expect(screen.getByText('RunSpec v1 实时预览')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('目标 Agent'), {
      target: { value: 'claude-code' },
    });
    expect(screen.getByLabelText('模型')).toHaveValue('claude-x');

    expect(
      screen.getByRole('option', { name: '评测全权限 (eval_unrestricted)' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('option', { name: '生产最小权限 (prod_sandbox)' }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '发起执行' }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) =>
            url === '/api/v1/runs' && (init as RequestInit | undefined)?.method === 'POST',
        ),
      ).toBe(true);
    });

    const call = fetchMock.mock.calls.find(
      ([url, init]) =>
        url === '/api/v1/runs' && (init as RequestInit | undefined)?.method === 'POST',
    );
    const spec = JSON.parse(String((call?.[1] as RequestInit).body));
    expect(spec.schema_version).toBe('octagon-run-spec-v1');
    expect(spec.env_ref).toEqual({ name: 'demo', version: 'v1', task_ids: ['task_a'] });
    expect(spec.target).toEqual({
      agent: 'claude-code',
      model: 'claude-x',
      policy_mode: 'eval_unrestricted',
    });
    expect(spec.budget).toEqual({ repeats: 1 });
    expect(spec.metadata.caller).toBe('octagon-console');

    expect(await screen.findByRole('heading', { name: 'run_new' })).toBeInTheDocument();
  });

  it('renders multi-dimension scores with weights, rationale and the developer contracts drawer', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_1': ok(runPayload({})),
      '/api/runs/run_1/attempts/att_1/judge-runs': ok({ items: [] }),
      '/api/runs/run_1/attempts/att_1': ok(scoreAttempt),
      '/api/v1/attempts/att_1/evidence': ok(evidenceBundle),
      '/api/v1/attempts/att_1/verdict': ok(scoreVerdict),
    });

    renderAt('/runs/run_1');

    expect(await screen.findByRole('heading', { name: 'run_1' })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: '评分与结果' })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    );
    expect(screen.getAllByRole('tab').map((tab) => tab.getAttribute('aria-label'))).toEqual([
      '评分与结果',
      '执行过程',
      '产物文件',
      'Wire 抓包',
    ]);
    expect(await screen.findByTestId('score-total')).toHaveTextContent('86');
    expect(screen.getByText('通过 · 高于及格线 70 分 +16')).toBeInTheDocument();
    expect(screen.getByText('交付契约与结构')).toBeInTheDocument();
    expect(screen.getByText('内容准确度')).toBeInTheDocument();
    expect(screen.getByText('权重 35%')).toBeInTheDocument();
    expect(screen.getByText('100 / 100')).toBeInTheDocument();
    expect(screen.getByText('85 / 100')).toBeInTheDocument();
    expect(
      screen.getByText(/第 6 页华东区同比增速引用为 \+24\.6%/),
    ).toBeInTheDocument();
    expect(screen.getByText('可执行的改进建议')).toBeInTheDocument();
    expect(screen.getByText('第 6 页同比增速引用偏差')).toBeInTheDocument();
    expect(screen.getByText('模型实测一致 ✓')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '开发者契约 (JSON)' }));

    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('开发者契约与复现数据')).toBeInTheDocument();
    const evidenceJson = await screen.findByTestId('evidence-json');
    expect(evidenceJson.textContent).toContain('octagon-evidence-bundle-v1');
    expect(evidenceJson.textContent).toContain('abcdef1234567890abcdef');

    fireEvent.click(screen.getByRole('button', { name: 'Verdict' }));

    const verdictJson = screen.getByTestId('verdict-json');
    expect(verdictJson.textContent).toContain('octagon-verdict-v1');
    expect(verdictJson.textContent).toContain('All hard gates passed.');
    expect(screen.getAllByText(/octagon replay --verdict vrd_att_1/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: '关闭 (Esc)' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('defaults a running attempt to 执行过程 and shows the friendly in-progress score view', async () => {
    const runningAttempt = {
      ...scoreAttempt,
      id: 'att_live',
      run_id: 'run_live',
      status: 'running',
      current_stage: '第 3 轮 · 生成 PPT',
      score_total: null,
      scores: [],
      cost_estimate: 0.16,
      token_usage: { input_tokens: 48200, output_tokens: 0 },
      cost: { total_usd: 0.16 },
      tool_call_count: 6,
      thinking_count: 2,
      event_count: 20,
    };
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_live': ok(
        runPayload({
          id: 'run_live',
          status: 'running',
          attempts: [
            {
              id: 'att_live',
              agent_name: 'blade-agent',
              model: 'blade-1',
              status: 'running',
            },
          ],
        }),
      ),
      '/api/runs/run_live/attempts/att_live/judge-runs': ok({ items: [] }),
      '/api/runs/run_live/attempts/att_live': ok(runningAttempt),
      '/api/v1/attempts/att_live/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_live',
        run_id: 'run_live',
        execution_status: 'running',
      }),
      // A stale/premature verdict that must not be rendered while running.
      '/api/v1/attempts/att_live/verdict': ok({
        ...passVerdict,
        attempt_id: 'att_live',
        decision: 'warn',
        decision_reason: 'Hard gate failed without probe certification: execution_completed',
      }),
      '/api/runs/run_live/attempts/att_live/atif': ok({
        status: 'pending',
        reason: 'attempt still running',
        steps: [],
      }),
      '/api/runs/run_live/attempts/att_live/events': ok([
        {
          type: 'task_started',
          ts: '2026-12-18T12:00:00Z',
          payload: { prompt: '请生成一份 PPT。' },
        },
        {
          kind: 'llm:tool_call:created',
          raw: {
            type: 'llm:tool_call:created',
            payload: {
              id: 'call_1',
              display_name: '执行命令',
              function: { name: 'Bash', arguments: '{"command":"python3 build.py"}' },
            },
          },
        },
      ]),
    });

    renderAt('/runs/run_live');

    expect(await screen.findByRole('heading', { name: 'run_live' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '执行过程' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(await screen.findByText('实时执行流')).toBeInTheDocument();
    expect(await screen.findByText('请生成一份 PPT。')).toBeInTheDocument();
    expect(screen.getByText('Bash')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '评分与结果' }));

    expect(
      await screen.findByText(/任务正在执行中，完成后将自动生成多维度评分/),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('score-total')).not.toBeInTheDocument();
    expect(screen.getByText('交付契约与结构')).toBeInTheDocument();
    expect(
      screen.queryByText(/Hard gate failed without probe certification/),
    ).not.toBeInTheDocument();
  });

  it('renders finalized ATIF steps as a paired conversation stream', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_atif': ok(
        runPayload({
          id: 'run_atif',
          attempts: [
            {
              id: 'att_atif',
              agent_name: 'blade-agent',
              model: 'blade-1',
              status: 'completed',
            },
          ],
        }),
      ),
      '/api/runs/run_atif/attempts/att_atif/judge-runs': ok({ items: [] }),
      '/api/runs/run_atif/attempts/att_atif': ok({
        ...scoreAttempt,
        id: 'att_atif',
        run_id: 'run_atif',
        agent_name: 'blade-agent',
        model: 'blade-1',
      }),
      '/api/v1/attempts/att_atif/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_atif',
        run_id: 'run_atif',
      }),
      '/api/v1/attempts/att_atif/verdict': ok({ ...passVerdict, attempt_id: 'att_atif' }),
      '/api/runs/run_atif/attempts/att_atif/atif': ok({
        status: 'ready',
        trajectory: {
          steps: [
            {
              step_id: 1,
              source: 'user',
              timestamp: '2026-12-18T12:00:00Z',
              message: '请读取说明文件。',
            },
            {
              step_id: 2,
              source: 'assistant',
              timestamp: '2026-12-18T12:00:05Z',
              model_name: 'blade-1',
              message: '我先读取该技能的说明文件。',
              reasoning_content: '先看说明，再决定下一步。',
              tool_calls: [
                {
                  id: 'call_1',
                  function: {
                    name: 'Read',
                    arguments: '{"file_path":"/sandbox/SKILL.md"}',
                  },
                },
              ],
              observation: {
                results: [{ tool_call_id: 'call_1', content: 'name: probe-skill' }],
              },
            },
          ],
        },
      }),
      '/api/runs/run_atif/attempts/att_atif/events': ok([]),
    });

    renderAt('/runs/run_atif');

    await screen.findByRole('heading', { name: 'run_atif' });
    fireEvent.click(screen.getByRole('tab', { name: '执行过程' }));

    expect(await screen.findByText('请读取说明文件。')).toBeInTheDocument();
    expect(screen.getByText('任务输入 (Prompt)')).toBeInTheDocument();
    expect(screen.getByText('我先读取该技能的说明文件。')).toBeInTheDocument();
    expect(screen.getByText('助手输出')).toBeInTheDocument();
    expect(screen.getByText(/思考过程/)).toBeInTheDocument();
    expect(screen.getByText('Read')).toBeInTheDocument();
    expect(screen.getByText('调用参数')).toBeInTheDocument();
    expect(screen.getByText('返回结果')).toBeInTheDocument();
    expect(screen.getByText('name: probe-skill')).toBeInTheDocument();
    expect(screen.queryByText('实时执行流')).not.toBeInTheDocument();
  });

  it('renders the recursive artifact tree and the artifact_sync diagnostic', async () => {
    const syncError =
      'artifact_sync: open("/workspace/outputs/presentation.pptx"): Permission denied (errno 13)';
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_sync': ok(
        runPayload({
          id: 'run_sync',
          attempts: [
            {
              id: 'att_sync',
              agent_name: 'blade-agent',
              model: 'glm-4.7',
              status: 'completed',
              score_total: 0,
            },
          ],
        }),
      ),
      '/api/runs/run_sync/attempts/att_sync/judge-runs': ok({ items: [] }),
      '/api/runs/run_sync/attempts/att_sync': ok({
        ...scoreAttempt,
        id: 'att_sync',
        run_id: 'run_sync',
        agent_name: 'blade-agent',
        model: 'glm-4.7',
        score_total: 0,
        scores: [
          { dimension: 'deliverable_structure', value: 0, detail: '未检测到交付文件。' },
          { dimension: 'content_accuracy', value: 0, detail: '交付文件缺失，无法核验。' },
        ],
        external_refs: {
          ...scoreAttempt.external_refs,
          blade_session_id: 'ba_sess_9f21c8a4',
          artifact_sync: { status: 'error', error: syncError },
        },
      }),
      '/api/v1/attempts/att_sync/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_sync',
        run_id: 'run_sync',
      }),
      '/api/v1/attempts/att_sync/verdict': ok({
        ...passVerdict,
        attempt_id: 'att_sync',
        decision: 'block',
        decision_reason: 'artifact_sync failed with Permission denied',
      }),
      '/api/runs/run_sync/attempts/att_sync/artifacts': ok({
        name: '',
        path: '',
        dirs: [
          {
            name: 'outputs',
            path: 'outputs',
            dirs: [
              {
                name: 'figures',
                path: 'outputs/figures',
                dirs: [],
                files: [
                  {
                    name: 'chart.png',
                    path: 'outputs/figures/chart.png',
                    size: 2048,
                    type: 'image',
                  },
                ],
                file_count: 1,
                total_size: 2048,
              },
            ],
            files: [
              {
                name: 'deck.pptx',
                path: 'outputs/deck.pptx',
                size: 418000,
                type: 'presentation',
              },
            ],
            file_count: 2,
            total_size: 420048,
          },
        ],
        files: [{ name: 'README.md', path: 'README.md', size: 120, type: 'text' }],
        file_count: 3,
        total_size: 420168,
        truncated: false,
      }),
      '/api/runs/run_sync/attempts/att_sync/artifact-previews/outputs/deck.pptx': ok({
        status: 'failed',
        error: { code: 'renderer_crashed', message: '演示文稿预览失败' },
        content: null,
      }),
    });

    renderAt('/runs/run_sync');

    await screen.findByRole('heading', { name: 'run_sync' });
    expect(await screen.findByTestId('score-total')).toHaveTextContent('0');
    expect(
      screen.getByText(/核心原因：产物同步失败导致交付文件缺失/),
    ).toBeInTheDocument();
    const alert = await screen.findByTestId('artifact-sync-alert');
    expect(alert).toHaveTextContent('产物同步异常');
    expect(alert).toHaveTextContent('Permission denied (errno 13)');
    expect(alert).toHaveTextContent('排查提示');

    fireEvent.click(screen.getByRole('tab', { name: '产物文件' }));

    expect(await screen.findByText('交付产物 (outputs/)')).toBeInTheDocument();
    expect(screen.getByText('deck.pptx')).toBeInTheDocument();
    expect(screen.getByText('figures')).toBeInTheDocument();
    expect(screen.getByText('chart.png')).toBeInTheDocument();
    expect(screen.getByText('README.md')).toBeInTheDocument();
    expect(await screen.findByText('演示文稿预览失败')).toBeInTheDocument();
    expect(screen.getAllByText(/Permission denied \(errno 13\)/).length).toBeGreaterThan(0);
  });

  it('normalizes a legacy flat artifact list into grouped directories', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_flat': ok(
        runPayload({
          id: 'run_flat',
          attempts: [
            {
              id: 'att_flat',
              agent_name: 'fake',
              model: 'fake/model',
              status: 'completed',
            },
          ],
        }),
      ),
      '/api/runs/run_flat/attempts/att_flat/judge-runs': ok({ items: [] }),
      '/api/runs/run_flat/attempts/att_flat': ok({
        ...scoreAttempt,
        id: 'att_flat',
        run_id: 'run_flat',
      }),
      '/api/v1/attempts/att_flat/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_flat',
        run_id: 'run_flat',
      }),
      '/api/v1/attempts/att_flat/verdict': ok({ ...passVerdict, attempt_id: 'att_flat' }),
      '/api/runs/run_flat/attempts/att_flat/artifacts': ok([
        { path: 'outputs/report.md', size: 32, type: 'text' },
        { path: 'work/build.py', size: 64, type: 'text' },
        { path: 'inputs/data.csv', size: 24, type: 'text' },
      ]),
      '/api/runs/run_flat/attempts/att_flat/artifacts/outputs/report.md': ok(
        '# 报告\n\n已完成 10 页汇报材料。',
      ),
    });

    renderAt('/runs/run_flat');

    await screen.findByRole('heading', { name: 'run_flat' });
    fireEvent.click(screen.getByRole('tab', { name: '产物文件' }));

    expect(await screen.findByText('交付产物 (outputs/)')).toBeInTheDocument();
    expect(screen.getByText('工作目录 (work/)')).toBeInTheDocument();
    expect(screen.getByText('输入文件 (inputs/)')).toBeInTheDocument();
    expect(screen.getByText('report.md')).toBeInTheDocument();
    expect(screen.getByText('build.py')).toBeInTheDocument();
    expect(screen.getByText('data.csv')).toBeInTheDocument();
    expect(await screen.findByText('报告')).toBeInTheDocument();
  });

  it('explains why a remote Blade Agent attempt has no Wire capture', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([demoEnv]),
      '/api/v1/runs/run_ba': ok(
        runPayload({
          id: 'run_ba',
          attempts: [
            {
              id: 'att_ba',
              agent_name: 'blade-agent',
              model: 'blade-1',
              status: 'completed',
            },
          ],
        }),
      ),
      '/api/runs/run_ba/attempts/att_ba/judge-runs': ok({ items: [] }),
      '/api/runs/run_ba/attempts/att_ba': ok({
        ...scoreAttempt,
        id: 'att_ba',
        run_id: 'run_ba',
        agent_name: 'blade-agent',
        model: 'blade-1',
      }),
      '/api/v1/attempts/att_ba/evidence': ok({
        ...evidenceBundle,
        attempt_id: 'att_ba',
        run_id: 'run_ba',
        provenance: { ...evidenceBundle.provenance, agent: 'blade-agent' },
        evidence: {
          ...evidenceBundle.evidence,
          wire_summary: {
            coverage: 'none',
            claims_checked: 0,
            unverified_claims: 0,
            security_events: [],
            manifest_status: 'not_available',
          },
        },
      }),
      '/api/v1/attempts/att_ba/verdict': ok({ ...passVerdict, attempt_id: 'att_ba' }),
      '/api/runs/run_ba/attempts/att_ba/wire': ok({
        items: [],
        next_cursor: null,
        manifest_status: 'not_available',
      }),
      '/api/runs/run_ba/attempts/att_ba/wire/trajectory': ok({
        status: 'not_available',
        steps: [],
      }),
    });

    renderAt('/runs/run_ba');

    await screen.findByRole('heading', { name: 'run_ba' });
    fireEvent.click(screen.getByRole('tab', { name: 'Wire 抓包' }));

    await waitFor(() =>
      expect(screen.getAllByText(/当前为远端 Blade Agent 会话/).length).toBeGreaterThan(0),
    );
    expect(
      screen.getByText(/模型请求由 BA 服务端直接发出，不经过本机 Wire 代理/),
    ).toBeInTheDocument();
  });

  it('opens scenario details, previews inputs and links to a new run', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/envs': ok([
        {
          name: 'demo',
          description: 'Demo environment',
          category: 'coding',
          task_count: 1,
          tool_count: 2,
          pass_threshold: 80,
          dimensions: [{ name: 'quality', weight: 60, role: 'scored', method: 'judge' }],
          available: true,
          load_error: null,
          prerequisite_warnings: ['docker must be running'],
          multi_turn: false,
        },
      ]),
      '/api/envs/demo/tasks': ok([
        { id: 'task_a', prompt: 'Do the thing', timeout_seconds: 30, multi_turn: false },
      ]),
      '/api/envs/demo/meta': ok({
        name: 'demo',
        meta: {},
        meta_yaml: 'name: demo\npass_threshold: 80\n',
      }),
      '/api/envs/demo/inputs': ok({
        name: 'demo',
        files: [{ path: 'notes.md', size: 11, too_large: false }],
      }),
      '/api/envs/demo/inputs/notes.md': ok('hello input'),
    });

    renderAt('/envs');

    expect(await screen.findByText('demo')).toBeInTheDocument();
    expect(screen.getByText(/quality/)).toBeInTheDocument();
    expect(screen.getByText('60')).toBeInTheDocument();
    expect(screen.getByText('docker must be running')).toBeInTheDocument();
    expect(screen.getByText('1 个任务')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /demo/i }));

    expect(await screen.findByText('task_a')).toBeInTheDocument();
    expect(screen.getByText('任务列表')).toBeInTheDocument();
    expect(screen.getByText('输入物料')).toBeInTheDocument();
    expect(screen.getByText('meta.yaml 原文')).toBeInTheDocument();
    expect(screen.getByText(/pass_threshold: 80/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /notes.md/ }));
    expect(await screen.findByText('hello input')).toBeInTheDocument();

    const runLink = screen.getAllByRole('link', { name: /使用此场景发起执行/ })[0];
    expect(runLink).toHaveAttribute('href', '/new?env=demo');
  });

  it('switches between light and dark themes and persists the choice', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/agents': ok([]),
      '/api/envs': ok([]),
      '/api/v1/runs?limit=50&offset=0': ok(emptyRuns),
    });

    renderAt('/');

    await screen.findByRole('heading', { name: '执行记录' });

    expect(document.documentElement.dataset.theme).toBe('light');
    expect(window.localStorage.getItem('octagon-theme')).toBeNull();

    const toggle = screen.getByRole('button', { name: '切换明暗主题' });
    expect(toggle).toHaveTextContent('深色');

    fireEvent.click(toggle);

    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(window.localStorage.getItem('octagon-theme')).toBe('dark');
    expect(screen.getByRole('button', { name: '切换明暗主题' })).toHaveTextContent('浅色');

    fireEvent.click(screen.getByRole('button', { name: '切换明暗主题' }));

    expect(document.documentElement.dataset.theme).toBe('light');
    expect(window.localStorage.getItem('octagon-theme')).toBe('light');
  });

  it('restores the persisted theme on mount', async () => {
    window.localStorage.setItem('octagon-theme', 'dark');

    installFetch({
      '/api/healthz': ok(health),
      '/api/agents': ok([]),
      '/api/envs': ok([]),
      '/api/v1/runs?limit=50&offset=0': ok(emptyRuns),
    });

    renderAt('/');

    await screen.findByRole('heading', { name: '执行记录' });

    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(screen.getByRole('button', { name: '切换明暗主题' })).toHaveTextContent('浅色');
  });

  it('collapses consecutive context_snapshot turns in TraceTab and renders blade llm_call telemetry in WireTab', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/blade/config': ok({ configured: true, public_web_url: 'https://agent.test' }),
      '/api/v1/runs/run_ba1': ok({
        id: 'run_ba1',
        env_name: 'demo-env',
        task_id: 'task_1',
        status: 'completed',
        created_at: '2026-12-18T10:00:00Z',
        attempts: [
          {
            id: 'att_ba1',
            agent_name: 'blade-agent',
            model: 'qwen/deepseek-v4.1-flash-1214',
            status: 'completed',
            duration_ms: 4200,
          },
        ],
      }),
      '/api/v1/attempts/att_ba1/evidence': ok({
        schema_version: 'octagon-evidence-bundle-v1',
        attempt_id: 'att_ba1',
        wire: { coverage: 'partial', claims_checked: 0, unverified_claims: 0, security_events: [] },
      }),
      '/api/v1/attempts/att_ba1/verdict': ok({
        schema_version: 'octagon-verdict-v1',
        verdict_id: 'vrd_att_ba1',
        decision: 'pass',
        summary: 'ok',
        hard_gates: [],
        soft_findings: [],
        requested_changes: [],
      }),
      '/api/runs/run_ba1/attempts/att_ba1/scores': ok({ status: 'scored', total_score: 90, scores: [] }),
      '/api/runs/run_ba1/attempts/att_ba1/atif': ok({
        status: 'ok',
        steps: [
          {
            step_id: 1,
            source: 'user',
            message:
              '<context_snapshot key="runtime-context/lazy_tool_catalog" title="可用工具">tool list</context_snapshot>',
          },
          {
            step_id: 2,
            source: 'user',
            message:
              '<context_snapshot key="runtime-context/platform_capabilities" title="平台能力">caps</context_snapshot>',
          },
          { step_id: 3, source: 'user', message: '请整理数据' },
          {
            step_id: 4,
            source: 'agent',
            message: '',
            tool_calls: [
              {
                tool_call_id: 'call_bash_01',
                function_name: 'Bash',
                arguments: { command: 'ls -la', description: '读取输入材料' },
              },
            ],
            observation: {
              results: [{ source_call_id: 'call_bash_01', content: 'brief.md' }],
            },
          },
          { step_id: 5, source: 'assistant', message: '已完成整理。' },
        ],
      }),
      '/api/runs/run_ba1/attempts/att_ba1/events': ok([]),
      '/api/runs/run_ba1/attempts/att_ba1/wire': ok({
        manifest_status: 'partial',
        items: [
          {
            record_type: 'llm_call',
            phase: 'agent_run',
            time: {
              started_at: '2026-12-18T10:00:00.000Z',
              finished_at: '2026-12-18T10:00:01.500Z',
            },
            data: {
              model_resolved: 'qwen/deepseek-v4.1-flash-1214',
              call_role: 'main',
              finish_reason: 'completed',
              usage: { input_tokens: 12000, output_tokens: 140, cache_read_tokens: 9000 },
            },
          },
        ],
      }),
      '/api/runs/run_ba1/attempts/att_ba1/wire/trajectory': ok({ steps: [] }),
      '/api/runs/run_ba1/attempts/att_ba1/files': ok({ files: [] }),
    });

    renderAt('/runs/run_ba1');

    // Switch to Trace tab
    fireEvent.click(await screen.findByRole('tab', { name: /执行过程/ }));
    const group = await screen.findByTestId('context-snapshot-group');
    expect(group).toHaveTextContent('系统上下文快照 (2 项 · 可用工具、平台能力 · 13 字符 · 约 4 tokens)');
    expect(group).not.toHaveAttribute('open');
    expect(screen.getByText('请整理数据')).toBeInTheDocument();
    const bashTool = document.getElementById('call_bash_01');
    expect(bashTool).not.toBeNull();
    expect(bashTool).toHaveTextContent('读取输入材料 · Bash');
    expect(bashTool).not.toHaveTextContent('未知工具');
    expect(bashTool).toHaveTextContent(/约 \d+ tokens/);
    expect(screen.getByText('已完成整理。')).toBeInTheDocument();

    // Switch to Wire tab
    fireEvent.click(screen.getByRole('tab', { name: /Wire 抓包/ }));
    expect(await screen.findByText('BA 服务端遥测 · 1 次调用')).toBeInTheDocument();
    const callRow = screen.getByTestId('wire-record-llm_call');
    expect(callRow).toHaveTextContent('qwen/deepseek-v4.1-flash-1214');
    expect(callRow).toHaveTextContent('输入 12,000 · 输出 140 · 缓存 9,000');
    expect(callRow).toHaveTextContent('1.50s');
  });
});