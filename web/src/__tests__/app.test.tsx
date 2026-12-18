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
    expect(screen.getByText('挂载资产（可选）')).toBeInTheDocument();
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
    expect(spec.budget).toEqual({ timeout_seconds: 600, repeats: 1 });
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
    await waitFor(() =>
      expect(screen.getByTestId('verdict-decision')).toHaveTextContent('PASS'),
    );
    expect(screen.getByText('L1.schema')).toBeInTheDocument();
    expect(screen.getByText('L1/L2 硬门禁')).toBeInTheDocument();
    expect(screen.getByText('L3 软发现')).toBeInTheDocument();
    expect(screen.getByText('改进建议')).toBeInTheDocument();
    expect(screen.getByText('probe_certified')).toBeInTheDocument();
    expect(screen.getByText(/复制复现命令/)).toBeInTheDocument();
    expect(screen.getByText('full')).toBeInTheDocument();
    expect(screen.getByText('← 返回执行记录')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '契约原文 (JSON)' }));

    const evidenceJson = await screen.findByTestId('evidence-json');
    const verdictJson = screen.getByTestId('verdict-json');
    expect(evidenceJson.textContent).toContain('octagon-evidence-bundle-v1');
    expect(evidenceJson.textContent).toContain('abcdef1234567890abcdef');
    expect(verdictJson.textContent).toContain('octagon-verdict-v1');
    expect(verdictJson.textContent).toContain('All hard gates passed.');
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