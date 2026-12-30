import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, readableError } from "../api/client";
import { SUPPORTED_AGENTS } from "../api/normalize";
import type { EnrollCodeResponse, RunnerNode, SupportedAgent } from "../api/types";
import { EmptyState, ErrorState, LoadingState } from "../components/States";
import { useToast } from "../components/Toast";
import { copyText, formatDateTime, formatRelativeTime } from "../lib/format";

const NETWORK_NOTICE =
  "网络连通提示：接入的个人电脑（执行节点）需能同时访问本服务与被测制品地址；Layer 2 派单前会自动执行 1 秒连通性预检，不通立即终止且不消耗任何模型 Token。现阶段所有在线节点进入共享评测池，随时可一键暂停接单。";

const STATUS_LABEL: Record<RunnerNode["status"], string> = {
  online: "在线",
  paused: "已暂停",
  offline: "离线",
};

const STATUS_TONE: Record<RunnerNode["status"], string> = {
  online: "green",
  paused: "amber",
  offline: "",
};

const AGENT_LABEL: Record<SupportedAgent, string> = {
  claude: "claude",
  codex: "codex",
  agy: "agy",
  opencode: "opencode",
};

function capabilityFor(runner: RunnerNode, agent: SupportedAgent) {
  return runner.agents.find((item) => item.name === agent);
}

export default function RunnersPage() {
  const toast = useToast();
  const [runners, setRunners] = useState<RunnerNode[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const [enroll, setEnroll] = useState<EnrollCodeResponse | null>(null);
  const [creatingEnroll, setCreatingEnroll] = useState(false);
  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    api
      .listRunners()
      .then((items) => {
        if (!active) return;
        setRunners(items);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(readableError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [reloadToken]);

  async function handleCreateEnroll() {
    if (creatingEnroll) return;
    setCreatingEnroll(true);
    try {
      const result = await api.createEnrollCode();
      setEnroll(result);
      toast.show("已生成一次性配对命令，15 分钟内有效");
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setCreatingEnroll(false);
    }
  }

  async function handleCopyCommand() {
    if (!enroll) return;
    const ok = await copyText(enroll.install_command);
    if (ok) {
      toast.show("已复制配对命令，请在本机终端执行");
    } else {
      toast.show("复制失败，请手动选中命令复制", "error");
    }
  }

  function setBusy(runnerId: string, busy: boolean) {
    setBusyIds((current) => {
      if (busy) return { ...current, [runnerId]: true };
      const next = { ...current };
      delete next[runnerId];
      return next;
    });
  }

  async function handleTogglePause(runner: RunnerNode) {
    if (busyIds[runner.runner_id]) return;
    const nextPaused = !runner.paused;
    setBusy(runner.runner_id, true);
    try {
      await api.updateRunner(runner.runner_id, { paused: nextPaused });
      setRunners((current) =>
        current.map((item) =>
          item.runner_id === runner.runner_id
            ? {
                ...item,
                paused: nextPaused,
                status: nextPaused
                  ? "paused"
                  : item.status === "paused"
                    ? "online"
                    : item.status,
              }
            : item,
        ),
      );
      toast.show(nextPaused ? `已暂停「${runner.name}」接单` : `已恢复「${runner.name}」接单`);
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setBusy(runner.runner_id, false);
    }
  }

  async function handleAdjustConcurrency(runner: RunnerNode, delta: number) {
    const next = Math.max(1, Math.min(16, runner.max_concurrency + delta));
    if (next === runner.max_concurrency || busyIds[runner.runner_id]) return;
    setBusy(runner.runner_id, true);
    try {
      await api.updateRunner(runner.runner_id, { max_concurrency: next });
      setRunners((current) =>
        current.map((item) =>
          item.runner_id === runner.runner_id ? { ...item, max_concurrency: next } : item,
        ),
      );
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setBusy(runner.runner_id, false);
    }
  }

  async function handleDelete(runner: RunnerNode) {
    if (busyIds[runner.runner_id]) return;
    setBusy(runner.runner_id, true);
    try {
      await api.deleteRunner(runner.runner_id);
      setRunners((current) => current.filter((item) => item.runner_id !== runner.runner_id));
      toast.show(`已移除节点「${runner.name}」`);
    } catch (err) {
      toast.show(readableError(err), "error");
    } finally {
      setBusy(runner.runner_id, false);
    }
  }

  return (
    <div className="view-enter">
      <div className="section-head">
        <div>
          <h1>执行节点</h1>
          <p>
            接入本机已登录的 AI CLI（claude / codex / agy / opencode）与 Playwright，为 Layer 2 分布式深度试跑提供 Leader 与视觉 Worker 算力；节点纯出向长轮询，无需公网端口或内网穿透。
          </p>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => void handleCreateEnroll()}
          disabled={creatingEnroll}
        >
          {creatingEnroll ? "生成中…" : "+ 接入本机（生成配对命令）"}
        </button>
      </div>

      <div className="notice l2-notice" role="note" style={{ marginBottom: 14 }}>
        {NETWORK_NOTICE}
      </div>

      {enroll ? (
        <div className="card install-card" data-testid="enroll-panel">
          <div className="card-title">
            <span>本机接入命令（一次性配对码）</span>
            <span className="card-sub">
              有效期至 {formatDateTime(enroll.expires_at)} · 15 分钟内有效，仅可使用一次
            </span>
          </div>
          <div className="install-cmd-row">
            <code className="install-cmd" data-testid="install-command">
              {enroll.install_command}
            </code>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => void handleCopyCommand()}>
              复制命令
            </button>
          </div>
          <div className="install-expiry">
            配对码 <code className="ic">{enroll.enroll_code}</code> 服务端仅保存哈希、不落明文；过期后请重新生成。
          </div>
          <ol className="install-steps">
            <li>
              在本机终端执行上方一行命令：脚本自动探测本机{" "}
              <code className="ic">claude</code> / <code className="ic">codex</code> /{" "}
              <code className="ic">agy</code> / <code className="ic">opencode</code> 与 Playwright 环境。
            </li>
            <li>使用配对码向 Hub 换取本机持久凭证（machine_token 以 0600 权限保存到本机）。</li>
            <li>
              启动纯出向常驻进程（心跳 15 秒 + 领单 3 秒长轮询），无需内网穿透，也不暴露任何入站端口。
            </li>
          </ol>
        </div>
      ) : null}

      {loading && runners.length === 0 ? (
        <LoadingState label="正在读取执行节点列表…" />
      ) : error && runners.length === 0 ? (
        <ErrorState message={error} onRetry={() => setReloadToken((value) => value + 1)} />
      ) : runners.length === 0 ? (
        <div className="card">
          <EmptyState
            title="还没有接入任何执行节点"
            description="点击右上角「+ 接入本机（生成配对命令）」，在个人电脑上运行一行配对命令即可加入共享执行池；节点仅需能同时访问本服务与被测制品地址。"
            action={
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void handleCreateEnroll()}
                disabled={creatingEnroll}
              >
                + 接入本机（生成配对命令）
              </button>
            }
          />
        </div>
      ) : (
        <div className="runner-list">
          {runners.map((runner) => {
            const busy = Boolean(busyIds[runner.runner_id]);
            const status = runner.paused ? "paused" : runner.status;
            return (
              <article
                className="card runner-card"
                key={runner.runner_id}
                data-testid={`runner-${runner.runner_id}`}
              >
                <div className="runner-head">
                  <div className="runner-identity">
                    <div className="runner-name-row">
                      <h2>{runner.name}</h2>
                      <span className={`tag ${STATUS_TONE[status]}`.trim()}>
                        {STATUS_LABEL[status]}
                      </span>
                    </div>
                    <div className="runner-host">
                      <code className="ic">{runner.hostname || "unknown-host"}</code>
                      <span>
                        {runner.os || "unknown"} / {runner.arch || "unknown"}
                      </span>
                    </div>
                  </div>
                  <div className="runner-actions">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleTogglePause(runner)}
                      disabled={busy}
                    >
                      {runner.paused ? "恢复接单" : "暂停接单"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger-ghost"
                      onClick={() => void handleDelete(runner)}
                      disabled={busy}
                    >
                      移除节点
                    </button>
                  </div>
                </div>

                <div className="runner-body">
                  <div className="runner-section">
                    <div className="runner-label">本机已探测 CLI 与浏览器</div>
                    <div className="cli-badges">
                      {SUPPORTED_AGENTS.map((agent) => {
                        const cap = capabilityFor(runner, agent);
                        const available = Boolean(cap?.available);
                        return (
                          <span
                            key={agent}
                            className={`cli-badge${available ? " on" : " off"}`}
                            title={
                              available
                                ? `${AGENT_LABEL[agent]}${cap?.version ? ` v${cap.version}` : ""}${
                                    cap?.path ? ` · ${cap.path}` : ""
                                  }`
                                : `${AGENT_LABEL[agent]} 未检测到`
                            }
                            aria-label={`${AGENT_LABEL[agent]} ${available ? "可用" : "未检测"}`}
                          >
                            {AGENT_LABEL[agent]}
                          </span>
                        );
                      })}
                      <span
                        className={`cli-badge playwright${runner.has_playwright ? " on" : " off"}`}
                        title={runner.has_playwright ? "Playwright 就绪" : "未检测到 Playwright"}
                      >
                        Playwright {runner.has_playwright ? "✓" : "✗"}
                      </span>
                    </div>
                  </div>

                  <div className="runner-meta-grid">
                    <div className="runner-meta-box">
                      <div className="runner-label">并发占用（进行中 / 上限）</div>
                      <div className="runner-concurrency">
                        <b data-testid={`runner-concurrency-${runner.runner_id}`}>
                          {runner.active_jobs} / {runner.max_concurrency}
                        </b>
                        <div className="concurrency-steps">
                          <button
                            type="button"
                            className="btn btn-sm"
                            aria-label={`减少 ${runner.name} 最大并发`}
                            onClick={() => void handleAdjustConcurrency(runner, -1)}
                            disabled={busy || runner.max_concurrency <= 1}
                          >
                            −
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            aria-label={`增加 ${runner.name} 最大并发`}
                            onClick={() => void handleAdjustConcurrency(runner, 1)}
                            disabled={busy || runner.max_concurrency >= 16}
                          >
                            +
                          </button>
                        </div>
                      </div>
                    </div>
                    <div className="runner-meta-box">
                      <div className="runner-label">最近心跳</div>
                      <div className="runner-heartbeat">{formatRelativeTime(runner.last_seen_at)}</div>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <div className="runner-foot-link">
        <Link className="btn btn-sm" to="/new">
          去发起带 Layer 2 的体检 →
        </Link>
      </div>

      {toast.node}
    </div>
  );
}
