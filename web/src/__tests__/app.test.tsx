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

  it('renders verdict and contract payloads for an attempt', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/v1/runs/run_1': ok({
        id: 'run_1',
        env_name: 'demo',
        task_id: 'task_a',
        status: 'completed',
        created_at: '2026-12-18T12:00:00Z',
        attempts: [
          { id: 'att_1', agent_name: 'fake', model: 'fake/model', status: 'completed' },
        ],
      }),
      '/api/v1/attempts/att_1/evidence': ok(evidenceBundle),
      '/api/v1/attempts/att_1/verdict': ok(passVerdict),
    });

    renderAt('/runs/run_1');

    expect(await screen.findByRole('heading', { name: 'run_1' })).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      '执行过程',
      '评测结果',
      '产物文件',
      'Wire 抓包',
      '契约原文',
    ]);
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: '评测结果' })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId('verdict-decision')).toHaveTextContent('通过 (PASS)'),
    );
    expect(screen.getByText('L1.schema')).toBeInTheDocument();
    expect(screen.getByText('基础与硬性检查')).toBeInTheDocument();
    expect(screen.getByText('质量与维度评估')).toBeInTheDocument();
    expect(screen.getByText('改进建议')).toBeInTheDocument();
    expect(screen.getByText('探针已校验')).toBeInTheDocument();
    expect(screen.getByText('所有硬性检查均已通过')).toBeInTheDocument();
    expect(screen.getByText(/复制复现命令/)).toBeInTheDocument();
    expect(screen.getByText('full')).toBeInTheDocument();
    expect(screen.getByText('← 返回执行记录')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '契约原文' }));

    const evidenceJson = await screen.findByTestId('evidence-json');
    const verdictJson = screen.getByTestId('verdict-json');
    expect(evidenceJson.textContent).toContain('octagon-evidence-bundle-v1');
    expect(evidenceJson.textContent).toContain('abcdef1234567890abcdef');
    expect(verdictJson.textContent).toContain('octagon-verdict-v1');
    expect(verdictJson.textContent).toContain('All hard gates passed.');
  });

  it('defaults a running attempt to 执行过程 and never shows a premature WARN verdict', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/v1/runs/run_live': ok({
        id: 'run_live',
        env_name: 'demo',
        task_id: 'task_a',
        status: 'running',
        created_at: '2026-12-18T12:00:00Z',
        attempts: [
          { id: 'att_live', agent_name: 'blade-agent', model: 'blade-1', status: 'running' },
        ],
      }),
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
      '/api/runs/run_live/attempts/att_live/events': ok([]),
    });

    renderAt('/runs/run_live');

    expect(await screen.findByRole('heading', { name: 'run_live' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '执行过程' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.getByText('实时刷新中…')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '评测结果' }));

    expect(
      await screen.findByText('任务正在执行中，完成后将自动生成评测结果。'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('verdict-decision')).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Hard gate failed without probe certification/),
    ).not.toBeInTheDocument();
  });

  it('renders finalized ATIF steps as a readable conversation stream', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/v1/runs/run_atif': ok({
        id: 'run_atif',
        env_name: 'demo',
        task_id: 'task_a',
        status: 'completed',
        attempts: [
          { id: 'att_atif', agent_name: 'blade-agent', model: 'blade-1', status: 'completed' },
        ],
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
    expect(screen.getByText('我先读取该技能的说明文件。')).toBeInTheDocument();
    expect(screen.getByText('用户')).toBeInTheDocument();
    expect(screen.getByText('思考过程')).toBeInTheDocument();
    expect(screen.getByText('工具调用')).toBeInTheDocument();
    expect(screen.getByText('Read')).toBeInTheDocument();
    expect(screen.getByText('观测结果')).toBeInTheDocument();
    expect(screen.queryByText('实时刷新中…')).not.toBeInTheDocument();
  });

  it('explains why a remote Blade Agent attempt has no Wire capture', async () => {
    installFetch({
      '/api/healthz': ok(health),
      '/api/v1/runs/run_ba': ok({
        id: 'run_ba',
        env_name: 'demo',
        task_id: 'task_a',
        status: 'completed',
        attempts: [
          { id: 'att_ba', agent_name: 'blade-agent', model: 'blade-1', status: 'completed' },
        ],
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

    expect(
      await screen.findByText(/当前为远端 Blade Agent 会话/),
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
});