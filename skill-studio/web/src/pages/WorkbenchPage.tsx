import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  api,
  readableError,
  type AssetCreateBody,
} from "../api/client";
import type {
  AssetSnapshotSummary,
  BenchmarkCreateBody,
  BenchmarkSummary,
  Capabilities,
  KernelEnv,
  KernelModel,
  StudioAsset,
  TestCase,
} from "../api/types";
import { Badge, passTone } from "../components/Badge";
import { IssueCountBadges } from "../components/IssueBadges";
import { EmptyState, ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import {
  chronologicalVersions,
  fileToBase64,
  makeAssetId,
  normalizeTaskIds,
  percent,
  promptSnippet,
  scenarioDisplay,
  shortHash,
  slugFromFilename,
  versionLabel,
} from "../lib/format";

const FALLBACK_AGENTS = [
  "blade-agent",
  "claude-code",
  "codex",
  "kimi-code",
  "opencode",
  "mimo-code",
  "dsh",
];

type LaunchMode = "prompt" | "kernel";

const DEFAULT_SKILL_MD = `---
name: new-skill
description: 说明这个 Skill 解决什么问题、何时触发
---

# 执行流程（按顺序完成，缺一不可）

1. 读取任务上下文，确认输入物料齐全。
2. 按步骤执行，关键判断必须落到脚本或显式 Checklist。
3. 【强制验收】运行自检脚本，贴出 exit code 0 的原始输出后再交付。
`;

function modelName(model: KernelModel): string {
  return model.model || model.id || model.name || model.label || "";
}

function modelTier(model: KernelModel, name: string): string {
  if (model.tier) return model.tier;
  if (model.description) return model.description;
  const value = name.toLowerCase();
  if (/(opus|gpt-5|max|pro|sonnet-4)/.test(value)) return "强模型基线 · 验证能力上限";
  if (/(flash|mini|lite|haiku|fast|small)/.test(value)) return "弱 / 快模型 · 验证下限与鲁棒性";
  return "主力模型 · 验证日常表现";
}

function latestSummary(snapshot: AssetSnapshotSummary | undefined): BenchmarkSummary | null {
  return snapshot?.latest_benchmark ?? null;
}

/** 预期检查点：textarea 每行一条，去掉空行。 */
function parseExpectedChecks(raw: string): string[] {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function assetDescription(asset: StudioAsset | null): string {
  if (!asset) return "";
  const description = asset.metadata?.description;
  return typeof description === "string" && description.trim()
    ? description
    : "由 Skill Studio 管理的不可变 Skill 快照链。";
}

interface NewSkillDialogProps {
  onClose: () => void;
  onCreated: (assetId: string) => void;
  onError: (message: string) => void;
}

function NewSkillDialog({ onClose, onCreated, onError }: NewSkillDialogProps) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [content, setContent] = useState(DEFAULT_SKILL_MD);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      onError("请填写 Skill 名称");
      return;
    }
    setBusy(true);
    try {
      const body: AssetCreateBody = {
        kind: "skill",
        asset_id: makeAssetId(trimmed),
        name: trimmed,
        source: "studio",
        metadata: { description: description.trim() || "通过 Skill Studio 新建的 Skill" },
      };
      const asset = await api.createAsset(body);
      const skillMd = content
        .replace(/^name:.*$/m, `name: ${trimmed}`)
        .replace(/^description:.*$/m, `description: ${description.trim() || "描述这个 Skill 的用途与触发场景"}`);
      await api.createSnapshot(asset.id, {
        content: { files: [{ path: "SKILL.md", content: skillMd }] },
        note: "初版 SKILL.md",
      });
      onCreated(asset.id);
    } catch (error) {
      onError(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <form
        className="card modal"
        role="dialog"
        aria-label="新建 Skill"
        onClick={(event) => event.stopPropagation()}
        onSubmit={handleSubmit}
      >
        <div className="card-header">
          <div>
            <div className="card-title">新建 Skill</div>
            <div className="card-sub">创建资产并写入初版 SKILL.md，自动生成 v1 不可变快照</div>
          </div>
          <button className="btn btn-sm" type="button" onClick={onClose}>
            关闭
          </button>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div className="field">
            <label htmlFor="new-skill-name">Skill 名称</label>
            <input
              id="new-skill-name"
              className="field-input"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="例如 ppt-from-zero-master"
              autoFocus
            />
          </div>
          <div className="field">
            <label htmlFor="new-skill-description">一句话说明</label>
            <input
              id="new-skill-description"
              className="field-input"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="这个 Skill 解决什么问题、何时触发"
            />
          </div>
          <div className="field">
            <label htmlFor="new-skill-content">初始 SKILL.md</label>
            <textarea
              id="new-skill-content"
              className="code-editor"
              style={{ minHeight: 240 }}
              value={content}
              onChange={(event) => setContent(event.target.value)}
            />
          </div>
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
          <button className="btn" type="button" onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" type="submit" disabled={busy}>
            {busy ? "正在创建…" : "创建并生成 v1"}
          </button>
        </div>
      </form>
    </div>
  );
}

interface ImportDialogProps {
  assets: StudioAsset[];
  selectedAssetId: string | null;
  onClose: () => void;
  onImported: (assetId: string) => void;
  onError: (message: string) => void;
}

function ImportZipDialog({
  assets,
  selectedAssetId,
  onClose,
  onImported,
  onError,
}: ImportDialogProps) {
  const [file, setFile] = useState<File | null>(null);
  const [target, setTarget] = useState(selectedAssetId ? "current" : "new");
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file) {
      onError("请选择要导入的 ZIP 文件");
      return;
    }
    if (target === "current" && !selectedAssetId) {
      onError("请先选择一个 Skill，或改为新建 Skill");
      return;
    }
    setBusy(true);
    try {
      const base64 = await fileToBase64(file);
      let assetId = selectedAssetId;
      if (target === "new" || !assetId) {
        const skillName = name.trim() || slugFromFilename(file.name) || "imported-skill";
        const asset = await api.createAsset({
          kind: "skill",
          asset_id: makeAssetId(skillName),
          name: skillName,
          source: "studio",
          metadata: { description: `通过 ZIP 导入：${file.name}` },
        });
        assetId = asset.id;
      }
      await api.importZip(assetId, {
        filename: file.name,
        zip_base64: base64,
        note: note.trim() || `导入 ${file.name}`,
      });
      onImported(assetId);
    } catch (error) {
      onError(readableError(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <form
        className="card modal"
        role="dialog"
        aria-label="导入 Skill ZIP"
        onClick={(event) => event.stopPropagation()}
        onSubmit={handleSubmit}
      >
        <div className="card-header">
          <div>
            <div className="card-title">导入 Skill ZIP</div>
            <div className="card-sub">安全解压 ZIP 并生成不可变快照（必须包含 SKILL.md）</div>
          </div>
          <button className="btn btn-sm" type="button" onClick={onClose}>
            关闭
          </button>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div className="field">
            <label htmlFor="zip-file">ZIP 文件</label>
            <input
              id="zip-file"
              className="field-input"
              type="file"
              accept=".zip,application/zip"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
          </div>
          <div className="field">
            <label htmlFor="zip-target">导入到</label>
            <select
              id="zip-target"
              className="field-select"
              value={target}
              onChange={(event) => setTarget(event.target.value)}
            >
              <option value="new">新建 Skill</option>
              <option value="current" disabled={!selectedAssetId}>
                当前选中的 Skill
              </option>
            </select>
          </div>
          {target === "new" ? (
            <div className="field">
              <label htmlFor="zip-name">新 Skill 名称（留空则用文件名）</label>
              <input
                id="zip-name"
                className="field-input"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如 from-zip-skill"
              />
            </div>
          ) : (
            <div className="notice">
              将向所选 Skill 追加快照：
              {assets.find((item) => item.id === selectedAssetId)?.name ?? selectedAssetId}
            </div>
          )}
          <div className="field">
            <label htmlFor="zip-note">修改说明（可选）</label>
            <input
              id="zip-note"
              className="field-input"
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="例如：导入 v2 版式校验脚本"
            />
          </div>
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 16 }}>
          <button className="btn" type="button" onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" type="submit" disabled={busy}>
            {busy ? "正在导入…" : "导入并生成快照"}
          </button>
        </div>
      </form>
    </div>
  );
}

interface VersionTableProps {
  versions: AssetSnapshotSummary[];
  modelColumns: string[];
  assetId: string;
}

function VersionEvolutionTable({
  versions,
  modelColumns,
  assetId,
}: VersionTableProps) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="data-table">
        <thead>
          <tr>
            <th>快照版本</th>
            <th>修改说明</th>
            <th>测试场景</th>
            {modelColumns.map((model) => (
              <th key={model}>{model}</th>
            ))}
            <th>登记问题</th>
            <th>整体稳定性</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {versions.map((snapshot, index) => {
            const summary = latestSummary(snapshot);
            const scenario = scenarioDisplay(
              summary?.env_ref,
              summary?.metadata,
              30,
            );
            const previousRate = latestSummary(versions[index - 1])?.pass_rate ?? null;
            const rate = summary?.pass_rate ?? null;
            const delta =
              rate !== null && previousRate !== null ? rate - previousRate : null;
            const isCurrent = index === versions.length - 1;
            return (
              <tr
                key={snapshot.snapshot_hash}
                style={isCurrent ? { background: "var(--accent-soft)" } : undefined}
              >
                <td className="mono">
                  <strong>{versionLabel(index)}</strong>
                  <div style={{ color: "var(--text-dim)" }}>
                    {shortHash(snapshot.snapshot_hash)}
                  </div>
                </td>
                <td style={{ color: "var(--text-muted)", minWidth: 180 }}>
                  {snapshot.note || "（无修改说明）"}
                </td>
                <td style={{ minWidth: 160, maxWidth: 240 }}>
                  {summary ? (
                    scenario.adhoc ? (
                      <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                        <Badge tone="green">自定义 Prompt</Badge>
                        <span
                          title={scenario.prompt ?? undefined}
                          style={{ fontSize: 11.5, color: "var(--text-muted)" }}
                        >
                          {scenario.label}
                        </span>
                      </div>
                    ) : (
                      <span
                        className="mono"
                        style={{ fontSize: 11.5, color: "var(--text-muted)" }}
                      >
                        {scenario.label}
                      </span>
                    )
                  ) : (
                    <span style={{ color: "var(--text-dim)", fontSize: 12 }}>—</span>
                  )}
                </td>
                {modelColumns.map((model) => {
                  const entry = summary?.per_model.find((item) => item.model === model);
                  if (!entry) {
                    return (
                      <td key={model}>
                        <Badge tone="muted">—</Badge>
                      </td>
                    );
                  }
                  return (
                    <td key={model}>
                      <Badge tone={passTone(entry.pass_rate)}>
                        {entry.passed_runs}/{entry.capability_runs}
                      </Badge>
                    </td>
                  );
                })}
                <td>
                  {summary ? (
                    <IssueCountBadges counts={summary.issue_counts} />
                  ) : (
                    <span style={{ color: "var(--text-dim)", fontSize: 12 }}>—</span>
                  )}
                </td>
                <td style={{ minWidth: 140 }}>
                  {summary ? (
                    <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                      <strong>
                        {summary.passed_runs}/{summary.capability_runs}（
                        {percent(summary.pass_rate)}）
                      </strong>
                      {delta !== null ? (
                        <span
                          style={{
                            fontSize: 11.5,
                            color:
                              delta > 0
                                ? "var(--green)"
                                : delta < 0
                                  ? "var(--red)"
                                  : "var(--text-muted)",
                          }}
                        >
                          {delta > 0 ? "▲" : delta < 0 ? "▼" : "＝"} 较{" "}
                          {versionLabel(index - 1)} {delta > 0 ? "+" : ""}
                          {(delta * 100).toFixed(1)}%
                        </span>
                      ) : (
                        <span style={{ fontSize: 11.5, color: "var(--text-dim)" }}>
                          暂无上一版基线
                        </span>
                      )}
                    </div>
                  ) : (
                    <Badge tone="muted">待评测</Badge>
                  )}
                </td>
                <td>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    <Link className="btn btn-sm" to={`/assets/${assetId}/edit`}>
                      编辑
                    </Link>
                    {snapshot.latest_benchmark_id ? (
                      <Link
                        className="btn btn-sm btn-primary"
                        to={`/benchmarks/${snapshot.latest_benchmark_id}`}
                      >
                        查看矩阵
                      </Link>
                    ) : (
                      <span className="badge badge-muted">暂无评测</span>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function WorkbenchPage() {
  const navigate = useNavigate();
  const toast = useToast();

  const [assets, setAssets] = useState<StudioAsset[]>([]);
  const [assetsLoading, setAssetsLoading] = useState(true);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [asset, setAsset] = useState<StudioAsset | null>(null);
  const [versions, setVersions] = useState<AssetSnapshotSummary[]>([]);
  const [versionIndex, setVersionIndex] = useState<
    Record<string, AssetSnapshotSummary[]>
  >({});
  const [assetLoading, setAssetLoading] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  const [envs, setEnvs] = useState<KernelEnv[]>([]);
  const [models, setModels] = useState<KernelModel[]>([]);
  const [agents, setAgents] = useState<string[]>(FALLBACK_AGENTS);
  const [kernelBase, setKernelBase] = useState<string | null>(null);
  const [kernelError, setKernelError] = useState<string | null>(null);

  const [snapshotHash, setSnapshotHash] = useState("");
  const [launchMode, setLaunchMode] = useState<LaunchMode>("prompt");
  const [envName, setEnvName] = useState("");
  const [envVersion, setEnvVersion] = useState("v1");
  const [taskInput, setTaskInput] = useState("");
  const [promptText, setPromptText] = useState("");
  const [expectedChecksInput, setExpectedChecksInput] = useState("");
  const [testCases, setTestCases] = useState<TestCase[]>([]);
  const [testCasesLoading, setTestCasesLoading] = useState(false);
  const [testCaseBusy, setTestCaseBusy] = useState(false);
  const [activeCaseId, setActiveCaseId] = useState<string | null>(null);
  const [testCaseVersion, setTestCaseVersion] = useState(0);
  const [agent, setAgent] = useState("blade-agent");
  const [repeats, setRepeats] = useState(3);
  const [selectedModels, setSelectedModels] = useState<string[]>([]);
  const [customModels, setCustomModels] = useState<string[]>([]);
  const [customModelInput, setCustomModelInput] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [showNewSkill, setShowNewSkill] = useState(false);
  const [showImport, setShowImport] = useState(false);

  const loadAssets = useCallback(async () => {
    setAssetsLoading(true);
    try {
      const result = await api.listAssets();
      setAssets(result.items);
      setAssetsError(null);
      setSelectedId((current) => {
        if (current && result.items.some((item) => item.id === current)) return current;
        return result.items[0]?.id ?? null;
      });

      // 列表徽章需要每个 Skill 最新一次评测摘要；逐个拉版本链（数量很小）。
      const entries = await Promise.all(
        result.items.map(async (item) => {
          try {
            const list = await api.listAssetVersions(item.id);
            return [item.id, chronologicalVersions(list.items)] as const;
          } catch {
            return [item.id, [] as AssetSnapshotSummary[]] as const;
          }
        }),
      );
      setVersionIndex(Object.fromEntries(entries));
    } catch (error) {
      setAssetsError(readableError(error));
    } finally {
      setAssetsLoading(false);
    }
  }, []);

  const loadKernelDirectories = useCallback(async () => {
    const [capabilities, envResult, modelResult] = await Promise.allSettled([
      api.getCapabilities(),
      api.listKernelEnvs(),
      api.listKernelModels(),
    ]);

    const problems: string[] = [];

    if (capabilities.status === "fulfilled") {
      const value: Capabilities = capabilities.value;
      if (Array.isArray(value.supported_agents) && value.supported_agents.length) {
        setAgents(value.supported_agents);
      }
      if (value.kernel_web_base_url) setKernelBase(value.kernel_web_base_url);
    }

    if (envResult.status === "fulfilled") {
      const items = envResult.value.items ?? [];
      setEnvs(items);
      if (envResult.value.kernel_web_base_url) {
        setKernelBase(envResult.value.kernel_web_base_url);
      }
      if (items.length && !envName) {
        const first = items[0];
        setEnvName(first.name);
        if (first.version) setEnvVersion(first.version);
      }
    } else {
      problems.push(`场景目录：${readableError(envResult.reason)}`);
    }

    if (modelResult.status === "fulfilled") {
      const items = modelResult.value.items ?? [];
      setModels(items);
      const names = items.map(modelName).filter(Boolean);
      if (names.length) {
        setSelectedModels((current) => (current.length ? current : names.slice(0, 3)));
      }
    } else {
      problems.push(`模型目录：${readableError(modelResult.reason)}`);
    }

    setKernelError(problems.length ? problems.join("；") : null);
  }, [envName]);

  useEffect(() => {
    void loadAssets();
  }, [loadAssets, reloadToken]);

  useEffect(() => {
    void loadKernelDirectories();
    // 只在首次进入工作台时拉取一次目录，避免把用户的选择覆盖掉。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!selectedId) {
      setAsset(null);
      setVersions([]);
      return;
    }
    let active = true;
    setAssetLoading(true);
    api
      .getAsset(selectedId)
      .then((value) => {
        if (!active) return;
        setAsset(value);
        const list = chronologicalVersions(value.snapshots);
        setVersions(list);
        setSnapshotHash(list.length ? list[list.length - 1].snapshot_hash : "");
      })
      .catch((error: unknown) => {
        if (!active) return;
        setAssetsError(readableError(error));
      })
      .finally(() => {
        if (active) setAssetLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId, reloadToken]);

  useEffect(() => {
    if (!selectedId) {
      setTestCases([]);
      setActiveCaseId(null);
      return;
    }
    let active = true;
    setTestCasesLoading(true);
    api
      .listTestCases(selectedId)
      .then((result) => {
        if (!active) return;
        setTestCases(result.items);
        setActiveCaseId((current) =>
          current && result.items.some((item) => item.id === current)
            ? current
            : null,
        );
      })
      .catch(() => {
        if (active) setTestCases([]);
      })
      .finally(() => {
        if (active) setTestCasesLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId, testCaseVersion]);

  const modelOptions = useMemo(() => {
    const options: { name: string; tier: string }[] = [];
    const seen = new Set<string>();
    for (const item of models) {
      const name = modelName(item);
      if (!name || seen.has(name)) continue;
      seen.add(name);
      options.push({ name, tier: modelTier(item, name) });
    }
    for (const name of customModels) {
      if (seen.has(name)) continue;
      seen.add(name);
      options.push({ name, tier: "自定义模型" });
    }
    return options;
  }, [models, customModels]);

  const modelColumns = useMemo(() => {
    const names: string[] = [];
    for (const snapshot of versions) {
      for (const entry of snapshot.latest_benchmark?.per_model ?? []) {
        if (!names.includes(entry.model)) names.push(entry.model);
      }
    }
    return names.slice(0, 5);
  }, [versions]);

  const currentVersion = versions[versions.length - 1];
  const selectedSnapshot = versions.find(
    (snapshot) => snapshot.snapshot_hash === snapshotHash,
  );
  const selectedEnv = envs.find((item) => item.name === envName);
  const envTaskOptions = (selectedEnv?.tasks ?? [])
    .map((task) => task.id ?? task.name ?? task.title ?? "")
    .filter(Boolean);

  const taskIds = taskInput.trim() ? normalizeTaskIds(taskInput) : [];
  const totalRuns = selectedModels.length * repeats;

  function toggleModel(name: string) {
    setSelectedModels((current) =>
      current.includes(name)
        ? current.filter((item) => item !== name)
        : [...current, name],
    );
  }

  function addCustomModel() {
    const name = customModelInput.trim();
    if (!name) return;
    if (!modelOptions.some((option) => option.name === name)) {
      setCustomModels((current) => [...current, name]);
    }
    setSelectedModels((current) =>
      current.includes(name) ? current : [...current, name],
    );
    setCustomModelInput("");
  }

  function applyTestCase(item: TestCase) {
    setActiveCaseId(item.id);
    setPromptText(item.prompt);
    setExpectedChecksInput((item.expected_checks ?? []).join("\n"));
  }

  async function handleSaveTestCase() {
    if (!selectedId) {
      toast.show("请先选择一个 Skill", "error");
      return;
    }
    const prompt = promptText.trim();
    if (!prompt) {
      toast.show("请先填写测试 Prompt，再存为常用用例", "error");
      return;
    }
    setTestCaseBusy(true);
    try {
      const created = await api.createTestCase(selectedId, {
        name: promptSnippet(prompt, 24) || "未命名用例",
        prompt,
        expected_checks: parseExpectedChecks(expectedChecksInput),
      });
      setTestCases((current) => [created, ...current]);
      setActiveCaseId(created.id);
      toast.show(`已存为常用用例「${created.name}」`);
    } catch (error) {
      toast.show(readableError(error), "error");
    } finally {
      setTestCaseBusy(false);
    }
  }

  async function handleDeleteTestCase(caseId: string) {
    if (!selectedId) return;
    try {
      await api.deleteTestCase(selectedId, caseId);
      setTestCases((current) => current.filter((item) => item.id !== caseId));
      setActiveCaseId((current) => (current === caseId ? null : current));
      setTestCaseVersion((value) => value + 1);
      toast.show("已删除常用用例");
    } catch (error) {
      toast.show(readableError(error), "error");
    }
  }

  async function handleLaunch() {
    if (!selectedId || !snapshotHash) {
      toast.show("请先选择要评测的快照版本", "error");
      return;
    }
    const promptFirst = launchMode === "prompt";
    if (promptFirst && !promptText.trim()) {
      toast.show("请输入测试 Prompt", "error");
      return;
    }
    if (!promptFirst && !envName.trim()) {
      toast.show("请选择或填写测试场景", "error");
      return;
    }
    if (selectedModels.length === 0) {
      toast.show("请至少选择一个测试模型", "error");
      return;
    }
    setSubmitting(true);
    try {
      const targets = selectedModels.map((model) => ({
        agent,
        model,
        policy_mode: "eval_unrestricted",
      }));
      const budget = {
        timeout_seconds: 900,
        max_cost_usd: 2,
        repeats,
      };
      // Prompt-First 默认路径：完全不带 env_ref，由 Studio 合成 __adhoc__ 场景。
      const body: BenchmarkCreateBody = promptFirst
        ? {
            asset_id: selectedId,
            snapshot_hash: snapshotHash,
            targets,
            prompt: promptText.trim(),
            expected_checks: parseExpectedChecks(expectedChecksInput),
            budget,
            mode: "stability",
            async_mode: true,
            ...(activeCaseId ? { test_case_id: activeCaseId } : {}),
          }
        : {
            asset_id: selectedId,
            snapshot_hash: snapshotHash,
            targets,
            env_ref: {
              name: envName.trim(),
              version: envVersion.trim() || "v1",
              task_ids: taskIds,
            },
            budget,
            mode: "stability",
            async_mode: true,
          };
      const benchmark = await api.createBenchmark(body);
      toast.show(
        `已启动多模型稳定性评测 ${benchmark.benchmark_id}（${selectedModels.length} 模型 × ${repeats} 次）`,
      );
      navigate(`/benchmarks/${benchmark.benchmark_id}`);
    } catch (error) {
      toast.show(readableError(error), "error");
    } finally {
      setSubmitting(false);
    }
  }

  function handleAssetCreated(assetId: string) {
    setShowNewSkill(false);
    setShowImport(false);
    setReloadToken((value) => value + 1);
    setSelectedId(assetId);
    toast.show("已创建 Skill 并生成不可变快照");
  }

  return (
    <div>
      <div className="hero">
        <div>
          <h1>Skill 工作台</h1>
          <p>
            选择不可变快照，搭配强 / 中 / 弱多模型与重复次数，验证 Skill 的能力边界与执行稳定性；
            纵向对比 v1 → v2 → v3 的迭代提升与零回归。
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button className="btn" type="button" onClick={() => setShowImport(true)}>
            + 导入 Skill ZIP
          </button>
          <button
            className="btn btn-primary"
            type="button"
            onClick={() => setShowNewSkill(true)}
          >
            + 新建 Skill
          </button>
        </div>
      </div>

      {assetsError && assets.length > 0 ? (
        <div className="notice" role="alert" style={{ marginBottom: 16 }}>
          部分 Skill 数据加载失败：{assetsError}
        </div>
      ) : null}

      {assetsLoading ? (
        <LoadingState label="正在读取 Skill 列表…" />
      ) : assetsError && assets.length === 0 ? (
        <ErrorState message={assetsError} onRetry={() => setReloadToken((v) => v + 1)} />
      ) : assets.length === 0 ? (
        <EmptyState
          title="还没有任何 Skill"
          description="导入一个 Skill ZIP，或直接新建 Skill 并写入初版 SKILL.md，即可开始多模型稳定性评测。"
          action={
            <div style={{ display: "flex", gap: 8, justifyContent: "center" }}>
              <button className="btn" type="button" onClick={() => setShowImport(true)}>
                + 导入 Skill ZIP
              </button>
              <button
                className="btn btn-primary"
                type="button"
                onClick={() => setShowNewSkill(true)}
              >
                + 新建 Skill
              </button>
            </div>
          }
        />
      ) : (
        <div className="split-main">
          <div className="card">
            <div className="card-header">
              <div className="card-title">
                Skill 列表 <Badge tone="muted">{assets.length}</Badge>
              </div>
            </div>
            <div className="skill-list">
              {assets.map((item) => {
                const listVersions =
                  item.id === selectedId && versions.length
                    ? versions
                    : (versionIndex[item.id] ?? []);
                const latest = listVersions[listVersions.length - 1];
                const summary = latestSummary(latest);
                const rate = summary?.pass_rate ?? null;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`skill-item${item.id === selectedId ? " skill-item-active" : ""}`}
                    aria-pressed={item.id === selectedId}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="skill-name">{item.name}</span>
                      {summary ? (
                        <Badge tone={passTone(rate)}>
                          {summary.passed_runs}/{summary.capability_runs} 稳定
                        </Badge>
                      ) : (
                        <Badge tone="muted">待评测</Badge>
                      )}
                    </div>
                    <div className="skill-desc">
                      {typeof item.metadata?.description === "string"
                        ? item.metadata.description
                        : "不可变快照链管理的 Skill"}
                    </div>
                    <div className="skill-foot">
                      <span className="mono">
                        {latest
                          ? `${versionLabel(listVersions.length - 1)} · ${shortHash(latest.snapshot_hash)}`
                          : "尚无快照"}
                      </span>
                      <span>
                        {summary
                          ? `${summary.per_model.length} 模型 · ${summary.total_runs} 次执行`
                          : "尚未评测"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
            {assetLoading && !asset ? (
              <LoadingState label="正在读取版本演进…" />
            ) : (
              <div className="card">
                <div className="card-header">
                  <div>
                    <div className="card-title">
                      {asset?.name ?? "Skill"}
                      <Badge tone="blue" className="mono">
                        {versions.length ? `${versionLabel(versions.length - 1)}（当前）` : "无快照"}
                      </Badge>
                    </div>
                    <div className="card-sub" style={{ marginTop: 3 }}>
                      版本演进概览 · {assetDescription(asset)}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <Link className="btn btn-sm" to={`/assets/${selectedId}/edit`}>
                      编辑 SKILL.md
                    </Link>
                    {currentVersion?.latest_benchmark_id ? (
                      <Link
                        className="btn btn-sm btn-primary"
                        to={`/benchmarks/${currentVersion.latest_benchmark_id}`}
                      >
                        查看当前稳定性矩阵 →
                      </Link>
                    ) : null}
                  </div>
                </div>

                {versions.length === 0 ? (
                  <div className="notice">
                    该 Skill 还没有快照。请通过「编辑 SKILL.md」或「导入 Skill ZIP」生成 v1 快照。
                  </div>
                ) : (
                  <VersionEvolutionTable
                    versions={versions}
                    modelColumns={modelColumns}
                    assetId={selectedId ?? ""}
                  />
                )}
              </div>
            )}

            <div className="card">
              <div className="card-header">
                <div>
                  <div className="card-title">发起多模型稳定性评测</div>
                  <div className="card-sub">
                    验证同一 Skill 快照在不同强弱模型与多次重复下的能力与稳定性
                  </div>
                </div>
                <Badge tone={launchMode === "prompt" ? "green" : "blue"}>
                  {launchMode === "prompt"
                    ? "直接写任务 · 无需 Kernel 场景"
                    : "复用 Kernel 基准场景"}
                </Badge>
              </div>

              <div
                className="launch-tabs"
                role="tablist"
                aria-label="评测启动方式"
              >
                <button
                  type="button"
                  role="tab"
                  id="launch-tab-prompt"
                  aria-selected={launchMode === "prompt"}
                  className={`launch-tab${launchMode === "prompt" ? " launch-tab-active" : ""}`}
                  onClick={() => setLaunchMode("prompt")}
                >
                  自定义测试 Prompt（推荐）
                </button>
                <button
                  type="button"
                  role="tab"
                  id="launch-tab-kernel"
                  aria-selected={launchMode === "kernel"}
                  className={`launch-tab${launchMode === "kernel" ? " launch-tab-active" : ""}`}
                  onClick={() => setLaunchMode("kernel")}
                >
                  复用 Kernel 基准场景（高级）
                </button>
              </div>

              {launchMode === "prompt" ? (
                <div
                  role="tabpanel"
                  aria-labelledby="launch-tab-prompt"
                  data-testid="prompt-first-panel"
                  style={{ marginBottom: 16 }}
                >
                  <div className="field" style={{ marginBottom: 12 }}>
                    <label>常用测试用例</label>
                    <div className="case-chips">
                      {testCasesLoading ? (
                        <span className="card-sub">正在读取常用用例…</span>
                      ) : null}
                      {!testCasesLoading && testCases.length === 0 ? (
                        <span className="card-sub">
                          还没有常用用例，填好 Prompt 后点「+ 存为常用用例」即可复用。
                        </span>
                      ) : null}
                      {testCases.map((item) => (
                        <span
                          key={item.id}
                          className={`case-chip${activeCaseId === item.id ? " case-chip-active" : ""}`}
                        >
                          <button
                            type="button"
                            className="case-chip-main"
                            title={item.prompt}
                            aria-pressed={activeCaseId === item.id}
                            onClick={() => applyTestCase(item)}
                          >
                            {item.name}
                          </button>
                          <button
                            type="button"
                            className="case-chip-delete"
                            aria-label={`删除用例 ${item.name}`}
                            title="删除该常用用例"
                            onClick={() => void handleDeleteTestCase(item.id)}
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                    <div style={{ marginTop: 8 }}>
                      <button
                        className="btn btn-sm"
                        type="button"
                        onClick={() => void handleSaveTestCase()}
                        disabled={testCaseBusy || !selectedId || !promptText.trim()}
                      >
                        {testCaseBusy ? "正在保存…" : "+ 存为常用用例"}
                      </button>
                    </div>
                  </div>

                  <div className="field" style={{ marginBottom: 12 }}>
                    <label htmlFor="benchmark-prompt">测试 Prompt</label>
                    <textarea
                      id="benchmark-prompt"
                      className="field-input"
                      style={{ minHeight: 110, resize: "vertical" }}
                      value={promptText}
                      onChange={(event) => {
                        setPromptText(event.target.value);
                        setActiveCaseId(null);
                      }}
                      placeholder="直接输入要让 Agent 用这个 Skill 完成的任务，例如：帮我根据 Q3 销售数据生成 10 页商业汇报 PPT"
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="benchmark-expected-checks">
                      预期检查点（可选，每行一条）
                    </label>
                    <textarea
                      id="benchmark-expected-checks"
                      className="field-input"
                      style={{ minHeight: 72, resize: "vertical" }}
                      value={expectedChecksInput}
                      onChange={(event) => {
                        setExpectedChecksInput(event.target.value);
                        setActiveCaseId(null);
                      }}
                      placeholder={"例如：\n输出 10 页 slide\n包含至少 2 张图表"}
                    />
                  </div>
                </div>
              ) : (
                <div
                  role="tabpanel"
                  aria-labelledby="launch-tab-kernel"
                  data-testid="kernel-env-panel"
                  style={{ marginBottom: 16 }}
                >
                  <div className="form-grid" style={{ marginBottom: 14 }}>
                    <div className="field">
                      <label htmlFor="benchmark-env">
                        测试场景 / 任务（来自 Kernel /api/envs）
                      </label>
                      {envs.length ? (
                        <select
                          id="benchmark-env"
                          className="field-select"
                          value={envName}
                          onChange={(event) => {
                            const next = event.target.value;
                            setEnvName(next);
                            setTaskInput("");
                            const env = envs.find((item) => item.name === next);
                            if (env?.version) setEnvVersion(env.version);
                          }}
                        >
                          <option value="">请选择测试场景</option>
                          {envs.map((env) => (
                            <option key={env.name} value={env.name}>
                              {env.name}
                              {env.task_count ? ` · ${env.task_count} 个任务` : ""}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id="benchmark-env"
                          className="field-input"
                          value={envName}
                          onChange={(event) => setEnvName(event.target.value)}
                          placeholder="Kernel 目录不可用，请手动填写场景名，例如 ppt-from-zero-10-slide"
                        />
                      )}
                    </div>

                    <div className="field">
                      <label htmlFor="benchmark-env-version">场景版本</label>
                      <input
                        id="benchmark-env-version"
                        className="field-input"
                        value={envVersion}
                        onChange={(event) => setEnvVersion(event.target.value)}
                        placeholder="v1"
                      />
                    </div>

                    <div className="field">
                      <label htmlFor="benchmark-task">任务 ID（可选）</label>
                      {envTaskOptions.length ? (
                        <select
                          id="benchmark-task"
                          className="field-select"
                          value={taskInput}
                          onChange={(event) => setTaskInput(event.target.value)}
                        >
                          <option value="">全部任务</option>
                          {envTaskOptions.map((task) => (
                            <option key={task} value={task}>
                              {task}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id="benchmark-task"
                          className="field-input"
                          value={taskInput}
                          onChange={(event) => setTaskInput(event.target.value)}
                          placeholder="留空表示该场景全部任务；多个用逗号分隔"
                        />
                      )}
                    </div>
                  </div>

                  {kernelError ? (
                    <div className="notice" style={{ marginBottom: 14 }} role="status">
                      Kernel 目录暂不可用（{kernelError}）。可手动填写场景名称 / 版本 / 任务后继续。
                    </div>
                  ) : null}
                </div>
              )}

              <div className="form-grid" style={{ marginBottom: 14 }}>
                <div className="field">
                  <label htmlFor="benchmark-snapshot">待测快照版本</label>
                  <select
                    id="benchmark-snapshot"
                    className="field-select"
                    value={snapshotHash}
                    onChange={(event) => setSnapshotHash(event.target.value)}
                  >
                    {versions.length === 0 ? <option value="">暂无快照</option> : null}
                    {chronologicalVersions(versions)
                      .map((snapshot, index) => (
                        <option key={snapshot.snapshot_hash} value={snapshot.snapshot_hash}>
                          {versionLabel(index)} · {shortHash(snapshot.snapshot_hash)}
                          {snapshot.note ? `（${snapshot.note}）` : ""}
                        </option>
                      ))
                      .reverse()}
                  </select>
                </div>

                <div className="field">
                  <label htmlFor="benchmark-agent">执行 Agent</label>
                  <select
                    id="benchmark-agent"
                    className="field-select"
                    value={agent}
                    onChange={(event) => setAgent(event.target.value)}
                  >
                    {agents.map((name) => (
                      <option key={name} value={name}>
                        {name}
                        {name === "blade-agent" ? "（动态挂载 Skill）" : ""}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="field">
                  <label htmlFor="benchmark-repeats">每模型重复次数（稳定性验证）</label>
                  <select
                    id="benchmark-repeats"
                    className="field-select"
                    value={repeats}
                    onChange={(event) => setRepeats(Number(event.target.value))}
                  >
                    <option value={1}>1 次（快速冒烟调试）</option>
                    <option value={3}>3 次（推荐：可暴露偶发翻车）</option>
                    <option value={5}>5 次（高置信度发版验收）</option>
                  </select>
                </div>
              </div>

              <div className="field" style={{ marginBottom: 14 }}>
                <label>选择测试模型矩阵（强 / 中 / 弱搭配）</label>
                {modelOptions.length === 0 ? (
                  <div className="notice">未发现可选模型，请在下方添加自定义模型。</div>
                ) : (
                  <div className="model-checks">
                    {modelOptions.map((option) => {
                      const checked = selectedModels.includes(option.name);
                      return (
                        <label
                          key={option.name}
                          className={`model-chip${checked ? " model-chip-checked" : ""}`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleModel(option.name)}
                          />
                          <div>
                            <strong>{option.name}</strong>
                            <span className="model-tier">{option.tier}</span>
                          </div>
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>

              <div
                style={{
                  display: "flex",
                  gap: 8,
                  marginBottom: 14,
                  flexWrap: "wrap",
                  alignItems: "center",
                }}
              >
                <input
                  className="field-input"
                  style={{ maxWidth: 320 }}
                  value={customModelInput}
                  onChange={(event) => setCustomModelInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      addCustomModel();
                    }
                  }}
                  placeholder="自定义模型名，例如 provider/model-id"
                  aria-label="自定义模型"
                />
                <button className="btn btn-sm" type="button" onClick={addCustomModel}>
                  添加模型
                </button>
                <span className="card-sub">
                  已选 {selectedModels.length} 个模型，共 {totalRuns} 次独立会话执行
                </span>
              </div>

              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 12,
                  flexWrap: "wrap",
                }}
              >
                <span className="card-sub">
                  {selectedSnapshot
                    ? `将评测 ${versionLabel(versions.indexOf(selectedSnapshot))} · ${shortHash(selectedSnapshot.snapshot_hash)}`
                    : "请选择一个待测快照"}
                  {selectedModels.length > 0
                    ? ` · ${selectedModels.length} 模型 × ${repeats} 次 = ${totalRuns} 次异步执行`
                    : ""}
                  {launchMode === "prompt"
                    ? activeCaseId
                      ? " · 使用已保存的常用用例"
                      : " · Prompt-First"
                    : envName.trim()
                      ? ` · 基准场景 ${envName.trim()}`
                      : " · 请选择 Kernel 基准场景"}
                  {kernelBase ? ` · 轨迹将跳转 ${kernelBase}` : ""}
                </span>
                <button
                  className="btn btn-primary"
                  type="button"
                  onClick={() => void handleLaunch()}
                  disabled={
                    submitting ||
                    !selectedId ||
                    !snapshotHash ||
                    selectedModels.length === 0 ||
                    (launchMode === "prompt"
                      ? !promptText.trim()
                      : !envName.trim())
                  }
                >
                  {submitting ? "正在提交…" : "开始稳定性评测 →"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {showNewSkill ? (
        <NewSkillDialog
          onClose={() => setShowNewSkill(false)}
          onCreated={handleAssetCreated}
          onError={(message) => toast.show(message, "error")}
        />
      ) : null}

      {showImport ? (
        <ImportZipDialog
          assets={assets}
          selectedAssetId={selectedId}
          onClose={() => setShowImport(false)}
          onImported={handleAssetCreated}
          onError={(message) => toast.show(message, "error")}
        />
      ) : null}

      {toast.node}
    </div>
  );
}