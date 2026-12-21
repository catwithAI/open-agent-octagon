import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, readableError } from "../api/client";
import type {
  AssetSnapshotSummary,
  Diagnosis,
  ReviewItem,
  Snapshot,
  SnapshotFile,
  StudioAsset,
} from "../api/types";
import { Badge, passTone } from "../components/Badge";
import FileTree from "../components/FileTree";
import SkillCodeEditor from "../components/SkillCodeEditor";
import { ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import { REVIEW_LABELS, normalizeDiagnosis, reviewScore } from "../lib/diagnosis";
import { changedPaths } from "../lib/diff";
import {
  chronologicalVersions,
  score100,
  shortHash,
  versionLabel,
} from "../lib/format";

const REVIEW_TONE: Record<string, "green" | "amber" | "red" | "muted"> = {
  good: "green",
  flawed: "amber",
  bad: "red",
};

function orderFiles(files: SnapshotFile[]): SnapshotFile[] {
  return [...files].sort((left, right) => {
    if (left.path === "SKILL.md") return -1;
    if (right.path === "SKILL.md") return 1;
    return left.path.localeCompare(right.path);
  });
}

function latestBenchmarkId(snapshots: AssetSnapshotSummary[]): string | null {
  for (let index = snapshots.length - 1; index >= 0; index -= 1) {
    const id = snapshots[index].latest_benchmark_id;
    if (id) return id;
  }
  return null;
}

export default function SkillEditorPage() {
  const { id } = useParams<{ id: string }>();
  const assetId = id ?? "";
  const [searchParams] = useSearchParams();
  const fromBenchmark = searchParams.get("fromBenchmark");
  const navigate = useNavigate();
  const toast = useToast();

  const [asset, setAsset] = useState<StudioAsset | null>(null);
  const [snapshots, setSnapshots] = useState<AssetSnapshotSummary[]>([]);
  const [baseSnapshot, setBaseSnapshot] = useState<Snapshot | null>(null);
  const [files, setFiles] = useState<SnapshotFile[]>([]);
  const [selectedPath, setSelectedPath] = useState("SKILL.md");
  const [note, setNote] = useState("");
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null);
  const [reviews, setReviews] = useState<ReviewItem[]>([]);
  const [retestBenchmarkId, setRetestBenchmarkId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"none" | "failed_only" | "all" | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const detail = await api.getAsset(assetId);
      setAsset(detail);
      const list = chronologicalVersions(detail.snapshots);
      setSnapshots(list);
      const latest = list[list.length - 1];
      if (!latest) {
        setError("该 Skill 还没有任何快照，请先在工作台导入 ZIP 或新建 Skill。");
        setLoading(false);
        return;
      }
      const snapshot = await api.getSnapshot(latest.snapshot_hash);
      const ordered = orderFiles(
        Array.isArray(snapshot.content?.files) ? snapshot.content.files : [],
      );
      setBaseSnapshot(snapshot);
      setFiles(ordered);
      setSelectedPath(ordered[0]?.path ?? "SKILL.md");
      setError(null);

      const targetBenchmarkId = fromBenchmark ?? latestBenchmarkId(list);
      if (targetBenchmarkId) {
        try {
          const benchmark = await api.getBenchmark(targetBenchmarkId);
          if (benchmark.status === "completed") {
            setRetestBenchmarkId(benchmark.benchmark_id);
            try {
              const payload = await api.getBenchmarkDiagnosis(benchmark.benchmark_id);
              setDiagnosis(normalizeDiagnosis(payload, benchmark));
            } catch {
              setDiagnosis(normalizeDiagnosis(null, benchmark));
            }
            try {
              const reviewList = await api.listReviews(benchmark.benchmark_id);
              setReviews(Array.isArray(reviewList.items) ? reviewList.items : []);
            } catch {
              // 人工评定接口不可用时仍可基于 L1 归因改写。
            }
          }
        } catch {
          // 诊断上下文加载失败不阻塞改写，仍可保存快照。
        }
      }
    } catch (cause) {
      setError(readableError(cause));
    } finally {
      setLoading(false);
    }
  }, [assetId, fromBenchmark]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const baseFiles = baseSnapshot?.content?.files ?? [];
  const currentFile = files.find((file) => file.path === selectedPath) ?? files[0];
  const modifiedPaths = useMemo(
    () => changedPaths(baseFiles, files),
    [baseFiles, files],
  );
  const dirty = modifiedPaths.length > 0;
  const failedModels = useMemo(
    () =>
      (diagnosis?.perModel ?? []).filter(
        (model) => model.passRate !== null && model.passRate < 1,
      ),
    [diagnosis],
  );
  const manualIssues = useMemo(
    () => reviews.filter((review) => review.rating !== "good" || review.note.trim().length > 0),
    [reviews],
  );

  function updateContent(value: string) {
    if (!currentFile) return;
    setFiles((current) =>
      current.map((file) =>
        file.path === currentFile.path ? { ...file, content: value } : file,
      ),
    );
  }

  function handleAddFile(path: string) {
    setFiles((current) => [...current, { path, content: "" }]);
    setSelectedPath(path);
    toast.show(`已新建 ${path}，保存快照后生效`);
  }

  function handleDeleteFile(path: string) {
    setFiles((current) => {
      const next = current.filter((file) => file.path !== path);
      if (path === selectedPath) {
        setSelectedPath(next[0]?.path ?? "SKILL.md");
      }
      return next;
    });
    toast.show(`已标记删除 ${path}，保存快照后生效`);
  }

  async function handleSave(scope: "none" | "failed_only" | "all") {
    if (!baseSnapshot) return;
    if (scope !== "none" && !retestBenchmarkId) {
      toast.show("该 Skill 还没有已完成的评测，无法复测；请先在工作台发起稳定性评测", "error");
      return;
    }
    setBusy(scope);
    try {
      const merged = files.map((file) => ({
        ...file,
        content: file.content ?? "",
      }));
      const created = await api.createSnapshot(assetId, {
        content: { ...baseSnapshot.content, files: merged },
        parent_snapshot_hash: baseSnapshot.snapshot_hash,
        note:
          note.trim() ||
          (scope === "failed_only"
            ? "改写后仅复测失败模型"
            : scope === "all"
              ? "改写后全矩阵复测"
              : "手动保存新快照"),
      });

      if (scope === "none") {
        toast.show(`已保存不可变快照 ${shortHash(created.snapshot_hash)}`);
        await loadData();
        return;
      }

      const retest = await api.retestBenchmark(retestBenchmarkId as string, {
        snapshot_hash: created.snapshot_hash,
        scope,
        async_mode: true,
      });
      toast.show(
        `已保存 ${shortHash(created.snapshot_hash)}，正在${
          scope === "failed_only" ? "仅复测失败模型" : "全矩阵复测"
        }（${retest.benchmark_id}）`,
      );
      navigate(`/benchmarks/${retest.benchmark_id}`);
    } catch (cause) {
      toast.show(readableError(cause), "error");
    } finally {
      setBusy(null);
    }
  }

  if (loading) {
    return <LoadingState label="正在读取快照文件树…" />;
  }

  if (error || !baseSnapshot) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <ErrorState
          message={error ?? "快照加载失败"}
          onRetry={() => {
            void loadData();
          }}
        />
        <div className="card">
          <Link className="btn" to="/">
            返回工作台
          </Link>
        </div>
      </div>
    );
  }

  const currentVersionNumber = snapshots.length;
  const nextVersionNumber = currentVersionNumber + 1;

  return (
    <div>
      <div className="hero">
        <div>
          <h1>
            改写 Skill 并复测（基于 {versionLabel(currentVersionNumber - 1)} → 生成{" "}
            {versionLabel(nextVersionNumber - 1)}）
          </h1>
          <p>
            盯着弱模型刚翻车的根因直接改 <span className="mono">SKILL.md</span>
            ，确认本地 Diff 后一键复测：支持「只复测失败模型」快速验证，或「全矩阵复测」确保强模型零回归。
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {retestBenchmarkId ? (
            <Link className="btn btn-sm" to={`/benchmarks/${retestBenchmarkId}`}>
              查看上次评测矩阵
            </Link>
          ) : null}
          <Link className="btn btn-sm" to="/">
            返回工作台
          </Link>
        </div>
      </div>

      <div className="editor-layout">
        <div className="card" style={{ padding: 14 }}>
          <div className="card-title" style={{ fontSize: 13, marginBottom: 10 }}>
            {asset?.name ?? "Skill"} 快照文件树（{versionLabel(currentVersionNumber - 1)}）
          </div>
          <FileTree
            files={files}
            selectedPath={currentFile?.path ?? "SKILL.md"}
            modifiedPaths={modifiedPaths}
            onSelect={setSelectedPath}
            onAddFile={handleAddFile}
            onDeleteFile={handleDeleteFile}
            emptyHint="快照中没有文件，请新建 SKILL.md。"
          />
          <div className="card-sub" style={{ marginTop: 12 }}>
            当前快照：<span className="mono">{shortHash(baseSnapshot.snapshot_hash)}</span>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <div>
              <div className="card-title mono">{currentFile?.path ?? "SKILL.md"}</div>
              <div className="card-sub">
                保存将生成不可变新快照 {versionLabel(nextVersionNumber - 1)}，不覆盖历史成绩
              </div>
            </div>
            <Badge tone={dirty ? "amber" : "muted"}>
              {dirty ? `${modifiedPaths.length} 个文件已修改` : "未修改"}
            </Badge>
          </div>

          {currentFile ? (
            <SkillCodeEditor
              key={currentFile.path}
              path={currentFile.path}
              value={currentFile.content ?? ""}
              baseValue={
                baseFiles.find((file) => file.path === currentFile.path)?.content ?? ""
              }
              encoding={currentFile.encoding}
              onChange={updateContent}
              onSaveShortcut={() => void handleSave("none")}
              height="420px"
              minHeight={360}
            />
          ) : (
            <div className="notice">快照中没有文件，请先添加 SKILL.md。</div>
          )}

          <div className="field" style={{ marginTop: 12 }}>
            <label htmlFor="snapshot-note">修改说明（写入快照 note）</label>
            <input
              id="snapshot-note"
              className="field-input"
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="例如：精简指令 + 把 check_layout.py 校验改为强制 Step 3"
            />
          </div>

          <div
            style={{
              display: "flex",
              gap: 8,
              marginTop: 12,
              flexWrap: "wrap",
              alignItems: "center",
            }}
          >
            <button
              className="btn"
              type="button"
              onClick={() => void handleSave("none")}
              disabled={busy !== null}
            >
              {busy === "none" ? "正在保存…" : "保存新快照"}
            </button>
            <button
              className="btn btn-green"
              type="button"
              onClick={() => void handleSave("failed_only")}
              disabled={busy !== null || !retestBenchmarkId}
            >
              {busy === "failed_only" ? "正在保存并复测…" : "保存并仅复测失败模型"}
            </button>
            <button
              className="btn btn-primary"
              type="button"
              onClick={() => void handleSave("all")}
              disabled={busy !== null || !retestBenchmarkId}
            >
              {busy === "all" ? "正在保存并复测…" : "保存并全矩阵复测"}
            </button>
            <span className="card-sub">
              {dirty ? `${modifiedPaths.length} 个文件已修改` : "尚未修改任何文件"}
              {!retestBenchmarkId ? " · 还没有可复测的已完成评测" : ""}
            </span>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <div>
              <div className="card-title" style={{ fontSize: 13.5 }}>
                本次要解决的问题
              </div>
              <div className="card-sub">
                {retestBenchmarkId
                  ? `来自评测 ${retestBenchmarkId}`
                  : "等待首次稳定性评测结果"}
              </div>
            </div>
            <Badge tone={failedModels.length + manualIssues.length ? "amber" : "green"}>
              {manualIssues.length
                ? `${manualIssues.length} 个人工抽检问题`
                : failedModels.length
                  ? `${failedModels.length} 个失败模型`
                  : "暂无失败模型"}
            </Badge>
          </div>

          {reviews.length ? (
            <div className="problem-group" data-testid="editor-review-notes">
              <div className="problem-group-title">人工评定问题备注</div>
              {reviews.map((review) => (
                <div className="suggestion" key={`editor-review-${review.attempt_id}`}>
                  <div className="suggestion-head">
                    <strong>
                      <span className="mono">{review.model}</span>
                      <span style={{ marginLeft: 8 }}>
                        <Badge tone={REVIEW_TONE[review.rating] ?? "muted"}>
                          {REVIEW_LABELS[review.rating] ?? review.rating}
                        </Badge>
                      </span>
                    </strong>
                    <Badge tone="muted">{score100(reviewScore(review))} 分</Badge>
                  </div>
                  <p style={{ fontSize: 12 }}>
                    {review.note.trim() || "未填写具体问题备注。"}
                  </p>
                  <div className="suggestion-signal">
                    来自评测 {review.benchmark_id} · attempt {shortHash(review.attempt_id, 8)}
                  </div>
                </div>
              ))}
            </div>
          ) : null}

          {!diagnosis ? (
            <div className="notice">
              还没有可用的评测归因。先在工作台发起一次多模型稳定性评测，失败模型与改写建议会自动出现在这里。
            </div>
          ) : (
            <>
              {failedModels.length ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 10 }}>
                  {failedModels.map((model) => (
                    <div
                      key={`${model.agent}-${model.model}`}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        fontSize: 12.5,
                      }}
                    >
                      <span className="mono" style={{ overflowWrap: "anywhere" }}>
                        {model.model}
                      </span>
                      <Badge tone={passTone(model.passRate)}>
                        {model.passed}/{model.capability} 通过
                      </Badge>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="notice" style={{ marginBottom: 10 }}>
                  {manualIssues.length
                    ? "L1 全部通过，但人工抽检发现瑕疵：请对照上方问题备注改写 SKILL.md，再用复测验证。"
                    : "上次评测全部模型均通过硬门禁，可直接全矩阵复测验证零回归。"}
                </div>
              )}

              {diagnosis.attributions.slice(0, 3).map((attribution) => (
                <div className="suggestion" key={attribution.id}>
                  <div className="suggestion-head">
                    <strong style={{ fontSize: 12.5 }}>{attribution.title}</strong>
                    <Badge
                      tone={
                        attribution.severity === "high"
                          ? "red"
                          : attribution.severity === "medium"
                            ? "amber"
                            : "blue"
                      }
                    >
                      {attribution.severity === "high"
                        ? "必修"
                        : attribution.severity === "medium"
                          ? "建议"
                          : "可选"}
                    </Badge>
                  </div>
                  <p style={{ fontSize: 12 }}>{attribution.suggestion}</p>
                  {attribution.acceptance ? (
                    <div className="suggestion-signal">
                      验收信号：{attribution.acceptance}
                    </div>
                  ) : null}
                </div>
              ))}

              {diagnosis.attributions.length === 0 && !manualIssues.length ? (
                <div className="notice">L1 未检测到能力性失败，无需改写。</div>
              ) : null}
            </>
          )}

          <div
            style={{
              marginTop: 12,
              padding: 12,
              borderRadius: 10,
              background: "var(--bg-subtle)",
              border: "1px solid var(--border)",
              fontSize: 12,
              color: "var(--text-muted)",
            }}
          >
            <strong style={{ color: "var(--text)", display: "block", marginBottom: 4 }}>
              两段式复测推荐：
            </strong>
            1. 先点「保存并仅复测失败模型」快速验证弱模型是否拉到 3/3（耗时短、成本低）；
            <br />
            2. 确认弱模型稳定后，再点「保存并全矩阵复测」确保强模型零回归并签发证书。
          </div>
        </div>
      </div>

      {toast.node}
    </div>
  );
}