import type { AssetSpec, RunSpec } from '../api/types';

export interface AssetDraft extends AssetSpec {}

export interface RunSpecInput {
  runId: string;
  envName: string;
  taskIds: string[];
  agent: string;
  model: string;
  policyMode: 'eval_unrestricted' | 'prod_sandbox';
  timeoutSeconds?: number | null;
  repeats: number;
  maxCostUsd?: number | null;
  assets: AssetDraft[];
}

export function createRunId(): string {
  const stamp = Date.now().toString(36);
  const random = Math.random().toString(36).slice(2, 8);
  return `run_${stamp}_${random}`;
}

export function buildRunSpec(input: RunSpecInput, metadata: Record<string, unknown> = {}): RunSpec {
  const assets = input.assets
    .filter(
      (asset) =>
        asset.source.trim() ||
        asset.asset_id.trim() ||
        asset.snapshot_hash.trim(),
    )
    .map((asset) => ({
      kind: asset.kind.trim() || 'skill',
      source: asset.source.trim(),
      asset_id: asset.asset_id.trim(),
      snapshot_hash: asset.snapshot_hash.trim(),
    }));

  const budget: RunSpec['budget'] = {
    repeats: Math.max(1, Math.round(input.repeats || 1)),
  };
  if (
    input.timeoutSeconds !== undefined &&
    input.timeoutSeconds !== null &&
    Number.isFinite(input.timeoutSeconds) &&
    input.timeoutSeconds > 0
  ) {
    budget.timeout_seconds = Math.max(1, Math.round(input.timeoutSeconds));
  }
  if (
    input.maxCostUsd !== undefined &&
    input.maxCostUsd !== null &&
    Number.isFinite(input.maxCostUsd)
  ) {
    budget.max_cost_usd = Math.max(0, input.maxCostUsd);
  }

  return {
    schema_version: 'octagon-run-spec-v1',
    run_id: input.runId,
    target: {
      agent: input.agent,
      model: input.model.trim(),
      policy_mode: input.policyMode,
    },
    env_ref: {
      name: input.envName,
      version: 'v1',
      task_ids: input.taskIds,
    },
    assets,
    budget,
    metadata: {
      caller: 'octagon-console',
      ...metadata,
    },
  };
}