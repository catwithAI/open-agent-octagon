import type {
  AgentInfo,
  ArtifactFile,
  AttemptEvent,
  AttemptSummary,
  EnvMeta,
  EnvSummary,
  EvidenceBundle,
  Health,
  InputFile,
  RunDetail,
  RunSpec,
  RunSummary,
  TaskSummary,
  Verdict,
} from './types';

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

type JsonObject = Record<string, unknown>;

function asRecord(value: unknown): JsonObject | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function firstString(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.length > 0) return value;
  }
  return '';
}

function firstNumber(...values: unknown[]): number | null {
  for (const value of values) {
    const number = asNumber(value);
    if (number !== null) return number;
  }
  return null;
}

function firstArrayString(value: unknown): string {
  const first = asArray(value)[0];
  return typeof first === 'string' ? first : '';
}

async function readBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

function errorMessage(status: number, body: unknown): { message: string; detail: unknown } {
  const record = asRecord(body);
  const detail = record?.detail;
  const detailRecord = asRecord(detail);
  if (detailRecord) {
    const code = asString(detailRecord.code);
    const message = asString(detailRecord.message);
    return { message: message || code || `Request failed (${status})`, detail };
  }
  if (typeof detail === 'string' && detail) {
    return { message: detail, detail };
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        const record = asRecord(item);
        const location = asArray(record?.loc)
          .filter((part) => typeof part === 'string' || typeof part === 'number')
          .join('.');
        const message = asString(record?.msg);
        return [location, message].filter(Boolean).join(': ');
      })
      .filter(Boolean);
    if (messages.length > 0) {
      return { message: messages.join('; '), detail };
    }
  }
  if (typeof body === 'string' && body.trim()) {
    return { message: body.trim(), detail: body };
  }
  return { message: `Request failed (${status})`, detail: body };
}

export async function apiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const body = await readBody(response);
  if (!response.ok) {
    const { message, detail } = errorMessage(response.status, body);
    throw new ApiError(response.status, message, detail);
  }
  return body as T;
}

export async function apiText(path: string): Promise<string> {
  const response = await fetch(path);
  const text = await response.text();
  if (!response.ok) {
    let body: unknown = text;
    try {
      body = JSON.parse(text) as unknown;
    } catch {
      body = text;
    }
    const { message, detail } = errorMessage(response.status, body);
    throw new ApiError(response.status, message, detail);
  }
  return text;
}

export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return String(error);
}

// ---------------------------------------------------------------------------
// Health / discovery
// ---------------------------------------------------------------------------

export function getHealth(): Promise<Health> {
  return apiJson<Health>('/api/healthz');
}

export function normalizeEnvs(raw: unknown): EnvSummary[] {
  const result: EnvSummary[] = [];
  for (const entry of asArray(raw)) {
    const record = asRecord(entry);
    if (!record) continue;
    const name = firstString(record.name);
    if (!name) continue;
    const dimensions: EnvSummary['dimensions'] = [];
    for (const entryDimension of asArray(record.dimensions)) {
      const dimension = asRecord(entryDimension);
      if (!dimension) continue;
      dimensions.push({
        name: firstString(dimension.name, dimension.id, 'dimension'),
        weight: firstNumber(dimension.weight) ?? 0,
        description: asString(dimension.description) || asString(dimension.question),
        role: asString(dimension.role),
        method: asString(dimension.method),
      });
    }
    result.push({
      name,
      description: asString(record.description),
      category: asString(record.category),
      task_count: firstNumber(record.task_count) ?? 0,
      tool_count: firstNumber(record.tool_count) ?? 0,
      pass_threshold: firstNumber(record.pass_threshold),
      dimensions,
      available: record.available !== false,
      load_error: asString(record.load_error) || null,
      prerequisite_warnings: asArray(record.prerequisite_warnings)
        .filter((warning): warning is string => typeof warning === 'string')
        .filter(Boolean),
      multi_turn: record.multi_turn === true,
    });
  }
  return result;
}

export async function getEnvs(): Promise<EnvSummary[]> {
  return normalizeEnvs(await apiJson<unknown>('/api/envs'));
}

export function normalizeTasks(raw: unknown): TaskSummary[] {
  return asArray(raw)
    .map((entry) => {
      const record = asRecord(entry);
      if (!record) return null;
      return {
        id: firstString(record.id, record.task_id),
        prompt: asString(record.prompt),
        timeout_seconds: firstNumber(record.timeout_seconds, record.timeout) ?? 600,
        multi_turn: record.multi_turn === true,
      };
    })
    .filter((task): task is TaskSummary => task !== null && task.id.length > 0);
}

export async function getEnvTasks(name: string): Promise<TaskSummary[]> {
  const payload = await apiJson<unknown>(`/api/envs/${encodeURIComponent(name)}/tasks`);
  return normalizeTasks(payload);
}

export function normalizeEnvMeta(raw: unknown, fallbackName: string): EnvMeta {
  const record = asRecord(raw) ?? {};
  return {
    name: firstString(record.name, fallbackName),
    meta: asRecord(record.meta) ?? {},
    meta_yaml: asString(record.meta_yaml),
  };
}

export async function getEnvMeta(name: string): Promise<EnvMeta> {
  const payload = await apiJson<unknown>(`/api/envs/${encodeURIComponent(name)}/meta`);
  return normalizeEnvMeta(payload, name);
}

export function normalizeInputs(raw: unknown): InputFile[] {
  const record = asRecord(raw);
  const files = asArray(record?.files ?? raw);
  return files
    .map((entry) => {
      const file = asRecord(entry);
      if (!file) return null;
      return {
        path: firstString(file.path, file.name),
        size: firstNumber(file.size) ?? 0,
        too_large: file.too_large === true,
      };
    })
    .filter((file): file is InputFile => file !== null && file.path.length > 0);
}

export async function getEnvInputs(name: string): Promise<InputFile[]> {
  return normalizeInputs(
    await apiJson<unknown>(`/api/envs/${encodeURIComponent(name)}/inputs`),
  );
}

export function getEnvInput(name: string, path: string): Promise<string> {
  return apiText(
    `/api/envs/${encodeURIComponent(name)}/inputs/${path
      .split('/')
      .map((part) => encodeURIComponent(part))
      .join('/')}`,
  );
}

export function normalizeAgents(raw: unknown): AgentInfo[] {
  const list: AgentInfo[] = [];
  const seen = new Set<string>();

  const add = (name: string, record: JsonObject | null, fallbackAvailable = true) => {
    if (!name || seen.has(name)) return;
    seen.add(name);
    const available =
      record && typeof record.available === 'boolean'
        ? record.available
        : record && typeof record.status === 'string'
          ? record.status === 'available'
          : fallbackAvailable;
    const reason = firstString(record?.reason, record?.detail, record?.error);
    const version = firstString(record?.version, record?.cli_version);
    const defaultModel = firstString(
      record?.default_model,
      record?.defaultModel,
      record?.model,
    );
    list.push({
      name,
      available,
      reason: reason || undefined,
      version: version || undefined,
      default_model: defaultModel || undefined,
    });
  };

  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (typeof entry === 'string') add(entry, null);
      else {
        const record = asRecord(entry);
        if (record) add(firstString(record.name, record.id, record.agent), record);
      }
    }
    return list;
  }

  const record = asRecord(raw);
  if (!record) return list;
  const nested = asRecord(record.agents);
  if (nested) return normalizeAgents(nested);
  for (const [name, value] of Object.entries(record)) {
    add(name, asRecord(value));
  }
  return list;
}

export async function getAgents(): Promise<AgentInfo[]> {
  return normalizeAgents(await apiJson<unknown>('/api/agents'));
}

export function normalizeBladeModels(raw: unknown): string[] {
  const record = asRecord(raw);
  const models = asArray(record?.models ?? raw);
  return Array.from(
    new Set(
      models
        .map((entry) => {
          if (typeof entry === 'string') return entry;
          const model = asRecord(entry);
          return model
            ? firstString(model.id, model.model, model.name)
            : '';
        })
        .filter(Boolean),
    ),
  );
}

export async function getBladeModels(): Promise<string[]> {
  return normalizeBladeModels(await apiJson<unknown>('/api/blade/models'));
}

export function normalizeModelProviders(raw: unknown): string[] {
  const models = new Set<string>();
  const add = (value: unknown) => {
    if (typeof value === 'string' && value) models.add(value);
  };
  const record = asRecord(raw);
  if (!record) return [];

  const providerValue = record.providers;
  const providersRecord = asRecord(providerValue);
  if (Array.isArray(providerValue)) {
    for (const entry of providerValue) {
      if (typeof entry === 'string') {
        add(entry);
      } else {
        const provider = asRecord(entry);
        if (!provider) continue;
        asArray(provider.models).forEach(add);
        add(provider.default_model);
      }
    }
  } else if (providersRecord) {
    for (const value of Object.values(providersRecord)) {
      const provider = asRecord(value);
      if (!provider) {
        add(value);
        continue;
      }
      asArray(provider.models).forEach(add);
      add(provider.default_model);
    }
  } else {
    for (const [name, value] of Object.entries(record)) {
      if (name === 'suggested' || name === 'agent_prefix') continue;
      const provider = asRecord(value);
      if (provider) {
        asArray(provider.models).forEach(add);
        add(provider.default_model);
      }
    }
  }
  asArray(record.suggested).forEach(add);
  return Array.from(models);
}

export async function getModelProviders(): Promise<string[]> {
  return normalizeModelProviders(await apiJson<unknown>('/api/models/providers'));
}

// ---------------------------------------------------------------------------
// Runs
// ---------------------------------------------------------------------------

function normalizeAttempt(raw: unknown): AttemptSummary | null {
  const record = asRecord(raw);
  if (!record) return null;
  const id = firstString(record.id, record.attempt_id);
  if (!id) return null;
  const money = asRecord(record.money);
  const estimate = asRecord(money?.estimate);
  const durationMs = firstNumber(record.duration_ms, record.durationMs);
  const durationSeconds = firstNumber(record.duration_seconds);
  const costUsd = firstNumber(
    money?.audited_cost_usd,
    money?.total_usd,
    record.cost_usd,
    record.total_cost_usd,
    estimate?.estimate_cost_usd,
    record.estimated_cost_usd,
  );
  return {
    id,
    agent: firstString(record.agent_name, record.agent, record.agentName),
    model: firstString(record.model, record.model_used, record.modelUsed),
    status: firstString(record.status, record.execution_status, 'unknown'),
    durationMs: durationMs ?? (durationSeconds !== null ? durationSeconds * 1000 : null),
    costUsd,
    score: firstNumber(record.score_total, record.score),
    error: firstString(record.error_message, record.error_code) || null,
    wireStatus: firstString(record.wire_status) || null,
    modelIntegrity: firstString(
      record.model_integrity_status,
      asRecord(record.model_integrity)?.status,
    ) || null,
  };
}

function normalizeAttempts(raw: unknown): AttemptSummary[] {
  return asArray(raw)
    .map(normalizeAttempt)
    .filter((attempt): attempt is AttemptSummary => attempt !== null);
}

function isoDurationMs(started: unknown, ended: unknown): number | null {
  if (typeof started !== 'string' || typeof ended !== 'string') return null;
  const start = Date.parse(started);
  const end = Date.parse(ended);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;
  return end - start;
}

function sumKnown(values: Array<number | null>): number | null {
  const known = values.filter((value): value is number => value !== null);
  return known.length > 0 ? known.reduce((sum, value) => sum + value, 0) : null;
}

export function normalizeRunSummary(raw: unknown): RunSummary | null {
  const record = asRecord(raw);
  if (!record) return null;
  const id = firstString(record.id, record.run_id, record.runId);
  if (!id) return null;
  const attempts = normalizeAttempts(record.attempts);
  const firstAttempt = attempts[0];
  const firstRawAttempt = asRecord(asArray(record.attempts)[0]);
  const durationSeconds = firstNumber(record.duration_seconds);
  const durationMs =
    firstNumber(record.duration_ms, record.durationMs) ??
    (durationSeconds !== null ? durationSeconds * 1000 : null) ??
    sumKnown(attempts.map((attempt) => attempt.durationMs)) ??
    isoDurationMs(record.started_at, record.ended_at);
  const costRecord = asRecord(record.cost);
  const costUsd =
    firstNumber(
      record.cost_usd,
      record.total_cost_usd,
      costRecord?.total_usd,
      costRecord?.usd,
    ) ?? sumKnown(attempts.map((attempt) => attempt.costUsd));
  return {
    id,
    envName: firstString(record.env_name, record.env, record.envName),
    taskId: firstString(
      record.task_id,
      record.taskId,
      firstArrayString(asRecord(record.env_ref)?.task_ids),
      firstRawAttempt?.task_id,
      firstRawAttempt?.taskId,
    ),
    status: firstString(record.status, record.run_status, record.state, 'unknown'),
    createdAt:
      firstString(record.created_at, record.createdAt, record.started_at) || null,
    agent: firstString(
      record.agent,
      record.agent_name,
      asRecord(record.target)?.agent,
      firstAttempt?.agent,
    ),
    model: firstString(record.model, asRecord(record.target)?.model, firstAttempt?.model),
    attempts,
    durationMs,
    costUsd,
  };
}

export function normalizeRuns(raw: unknown): { items: RunSummary[]; total: number } {
  const record = asRecord(raw);
  const items = asArray(record?.items ?? record?.runs ?? raw)
    .map(normalizeRunSummary)
    .filter((run): run is RunSummary => run !== null);
  const total = firstNumber(record?.total) ?? items.length;
  return { items, total };
}

export async function listRuns(limit = 50, offset = 0): Promise<{
  items: RunSummary[];
  total: number;
}> {
  try {
    const payload = await apiJson<unknown>(
      `/api/v1/runs?limit=${limit}&offset=${offset}`,
    );
    return normalizeRuns(payload);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    if (error.status !== 404 && error.status !== 405 && error.status !== 501) {
      throw error;
    }
    // Kernels that predate the v1 listing endpoint still expose /api/runs.
    return normalizeRuns(
      await apiJson<unknown>(`/api/runs`),
    );
  }
}

export function normalizeRunDetail(raw: unknown): RunDetail {
  const summary = normalizeRunSummary(raw);
  if (!summary) throw new Error('Run response is missing a run id');
  return summary;
}

export async function getRun(runId: string): Promise<RunDetail> {
  try {
    return normalizeRunDetail(
      await apiJson<unknown>(`/api/v1/runs/${encodeURIComponent(runId)}`),
    );
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status !== 404 &&
      error.status !== 405 &&
      error.status !== 501
    ) {
      throw error;
    }
    return normalizeRunDetail(
      await apiJson<unknown>(`/api/runs/${encodeURIComponent(runId)}`),
    );
  }
}

export async function createRun(spec: RunSpec): Promise<{ run_id: string }> {
  const payload = await apiJson<Record<string, unknown>>('/api/v1/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(spec),
  });
  const runId = firstString(payload.run_id, payload.id, spec.run_id);
  return { run_id: runId };
}

export async function stopRun(runId: string): Promise<void> {
  try {
    await apiJson<unknown>(`/api/v1/runs/${encodeURIComponent(runId)}/stop`, {
      method: 'POST',
    });
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status !== 404 &&
      error.status !== 405 &&
      error.status !== 501
    ) {
      throw error;
    }
    await apiJson<unknown>(`/api/runs/${encodeURIComponent(runId)}/stop`, {
      method: 'POST',
    });
  }
}

export function getEvidence(attemptId: string): Promise<EvidenceBundle> {
  return apiJson<EvidenceBundle>(
    `/api/v1/attempts/${encodeURIComponent(attemptId)}/evidence`,
  );
}

export function getVerdict(attemptId: string): Promise<Verdict> {
  return apiJson<Verdict>(
    `/api/v1/attempts/${encodeURIComponent(attemptId)}/verdict`,
  );
}

export function getAtif(runId: string, attemptId: string): Promise<unknown> {
  return apiJson<unknown>(
    `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}/atif`,
  );
}

export function normalizeAttemptEvents(raw: unknown): AttemptEvent[] {
  const list = Array.isArray(raw) ? raw : asArray(asRecord(raw)?.events);
  const events: AttemptEvent[] = [];
  for (const entry of list) {
    const record = asRecord(entry);
    if (record) events.push(record as unknown as AttemptEvent);
  }
  return events;
}

/**
 * Raw per-attempt event stream (events.jsonl / blade_events.jsonl).
 * Used by the execution trace as the live view before ATIF finalizes.
 */
export async function getAttemptEvents(
  runId: string,
  attemptId: string,
): Promise<AttemptEvent[]> {
  return normalizeAttemptEvents(
    await apiJson<unknown>(
      `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}/events`,
    ),
  );
}

export function getWire(runId: string, attemptId: string): Promise<unknown> {
  return apiJson<unknown>(
    `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}/wire`,
  );
}

export function getWireTrajectory(runId: string, attemptId: string): Promise<unknown> {
  return apiJson<unknown>(
    `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}/wire/trajectory`,
  );
}

export function normalizeArtifacts(raw: unknown): ArtifactFile[] {
  const files = new Map<string, ArtifactFile>();

  const addFile = (entry: unknown, parent = '') => {
    const record = asRecord(entry);
    if (!record) return;
    const rawPath = firstString(record.path, record.name);
    if (!rawPath) return;
    const path = record.path ? rawPath : parent ? `${parent}/${rawPath}` : rawPath;
    files.set(path, {
      path,
      size: firstNumber(record.size) ?? 0,
      type: firstString(record.type) || undefined,
      mediaType: firstString(record.media_type, record.mediaType) || undefined,
    });
  };

  const addDir = (entry: unknown, parent = '') => {
    const record = asRecord(entry);
    if (!record) return;
    const dirPath = firstString(record.path, record.name) || parent;
    for (const file of asArray(record.files)) {
      addFile(file, record.path ? dirPath : parent);
    }
    for (const child of asArray(record.dirs)) addDir(child, dirPath);
  };

  if (Array.isArray(raw)) {
    raw.forEach((entry) => addFile(entry));
  } else {
    const record = asRecord(raw);
    if (record) {
      const filesList = asArray(record.files);
      const dirsList = asArray(record.dirs);
      if (filesList.length > 0 || dirsList.length > 0) {
        for (const file of filesList) addFile(file);
        for (const dir of dirsList) addDir(dir);
      } else {
        addFile(record);
      }
    }
  }
  return Array.from(files.values()).sort((a, b) => a.path.localeCompare(b.path));
}

export async function getArtifacts(
  runId: string,
  attemptId: string,
): Promise<ArtifactFile[]> {
  return normalizeArtifacts(
    await apiJson<unknown>(
      `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(attemptId)}/artifacts`,
    ),
  );
}

export function artifactUrl(runId: string, attemptId: string, path: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/attempts/${encodeURIComponent(
    attemptId,
  )}/artifacts/${path
    .split('/')
    .map((part) => encodeURIComponent(part))
    .join('/')}`;
}

export function getArtifactText(
  runId: string,
  attemptId: string,
  path: string,
): Promise<string> {
  return apiText(artifactUrl(runId, attemptId, path));
}