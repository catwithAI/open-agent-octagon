import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, readableError } from "../api/client";
import type {
  AccountSpec,
  AuditReport,
  AuditTargetPayload,
  Layer2Config,
  ResolvedTarget,
  ResolveResult,
  ResolveStep,
  RunnerNode,
  SavedCredential,
  SupportedAgent,
  TokenUsage,
} from "../api/types";
import { useToast } from "../components/Toast";
import { GRADE_CONCLUSION } from "../lib/audit";
import {
  formatDurationMs,
  formatRate,
  formatScore,
  formatTokens,
  hostOf,
  shorten,
} from "../lib/format";

type InputMode = "auto" | "manual";
type LogTone = "info" | "ok" | "warn" | "err" | "running";
type RunStatus = "idle" | "running" | "done" | "error";

interface LogLine {
  tone: LogTone;
  text: string;
}

interface AccountRow extends AccountSpec {
  key: string;
}

interface Draft {
  name: string;
  base_url: string;
  agent: string;
  model: string;
  mode: string;
  gateway_cookie: string;
  source_dir: string;
  user_prompt: string;
  session_id: string;
  credential_host: string;
  token_usage: TokenUsage | null;
  accounts: AccountRow[];
}

let accountSeq = 0;

function newAccountRow(init?: Partial<AccountSpec>): AccountRow {
  accountSeq += 1;
  return {
    key: `acc-${accountSeq}`,
    label: init?.label ?? "",
    role: init?.role ?? "",
    identity: init?.identity ?? "",
    password: init?.password ?? "",
    is_privileged: init?.is_privileged ?? false,
  };
}

function initialDraft(): Draft {
  return {
    name: "",
    base_url: "",
    agent: "blade-agent",
    model: "",
    mode: "",
    gateway_cookie: "",
    source_dir: "",
    user_prompt: "",
    session_id: "",
    credential_host: "",
    token_usage: null,
    accounts: [newAccountRow({ is_privileged: true }), newAccountRow({ is_privileged: false })],
  };
}

function stepToLogLine(step: ResolveStep): LogLine {
  const tone: LogTone =
    step.status === "ok"
      ? "ok"
      : step.status === "warn"
        ? "warn"
        : step.status === "err"
          ? "err"
          : "info";
  const raw = step.text.trim();
  const mark = step.status === "ok" ? "✓" : step.status === "warn" ? "!" : step.status === "err" ? "✗" : "›";
  const alreadyMarked = /^[✓✗!›•]/.test(raw);
  return { tone, text: alreadyMarked ? raw : `${mark} ${raw}` };
}

function accountTagText(acc: AccountSpec): string {
  const who = acc.label || acc.identity || "账号";
  const role = acc.role || "user";
  return `${who} · ${role}${acc.is_privileged ? "（高权）" : ""}`;
}

/* ---------- Shared editable fields (collapsed in auto mode, direct in manual mode) ---------- */

interface SharedFieldsProps {
  draft: Draft;
  onChange: (patch: Partial<Draft>) => void;
  onAccountChange: (key: string, patch: Partial<AccountSpec>) => void;
  onAddAccount: () => void;
  onRemoveAccount: (key: string) => void;
}

function SharedFields({
  draft,
  onChange,
  onAccountChange,
  onAddAccount,
  onRemoveAccount,
}: SharedFieldsProps) {
  return (
    <div className="shared-fields">
      <div className="form-grid">
        <div className="field">
          <label htmlFor="target-name">制品名称 *</label>
          <input
            id="target-name"
            value={draft.name}
            onChange={(event) => onChange({ name: event.target.value })}
            placeholder="例如：社区洗车行次卡储值核销"
          />
        </div>
        <div className="field">
          <label htmlFor="target-url">活体访问地址 URL *</label>
          <input
            id="target-url"
            value={draft.base_url}
            onChange={(event) => onChange({ base_url: event.target.value })}
            placeholder="https://xxx.bladeai.site 或 http://127.0.0.1:21000"
            spellCheck={false}
          />
        </div>
      </div>

      <div className="form-grid">
        <div className="field">
          <label htmlFor="target-agent">来源 Agent</label>
          <input
            id="target-agent"
            value={draft.agent}
            onChange={(event) => onChange({ agent: event.target.value })}
            placeholder="blade-agent / claude-code / codex"
          />
        </div>
        <div className="field">
          <label htmlFor="target-mode">运行模式（mode）</label>
          <input
            id="target-mode"
            value={draft.mode}
            onChange={(event) => onChange({ mode: event.target.value })}
            placeholder="enterprise / agile / default"
          />
        </div>
      </div>

      <div className="form-grid">
        <div className="field">
          <label htmlFor="target-model">使用模型</label>
          <input
            id="target-model"
            value={draft.model}
            onChange={(event) => onChange({ model: event.target.value })}
            placeholder="local/Qwen4-35B-A3B-FP8"
          />
        </div>
        <div className="field">
          <label htmlFor="target-cookie">
            网关鉴权 Cookie（自动继承自上方平台鉴权，外部制品留空）
          </label>
          <input
            id="target-cookie"
            value={draft.gateway_cookie}
            onChange={(event) => onChange({ gateway_cookie: event.target.value })}
            placeholder="blade_token=eyJ...（可选，本地 127.0.0.1 留空）"
            spellCheck={false}
          />
        </div>
      </div>

      <div className="field">
        <label htmlFor="target-source">
          源码目录（自动拉取快照时留空，本地目录体检时选填）
        </label>
        <input
          id="target-source"
          value={draft.source_dir}
          onChange={(event) => onChange({ source_dir: event.target.value })}
          placeholder="/tmp/app-audit-src/... 或本地源码目录（可选）"
          spellCheck={false}
        />
      </div>

      <div className="field">
        <label>多角色测试账号（至少 1 高权 + 1 普通账号以启用跨角色越权红队）</label>
        <div className="acc-rows">
          {draft.accounts.map((acc, index) => (
            <div className="acc-row" key={acc.key}>
              <input
                aria-label={`账号 ${index + 1} 称呼`}
                value={acc.label}
                onChange={(event) => onAccountChange(acc.key, { label: event.target.value })}
                placeholder="称呼"
              />
              <input
                aria-label={`账号 ${index + 1} 角色`}
                value={acc.role}
                onChange={(event) => onAccountChange(acc.key, { role: event.target.value })}
                placeholder="角色（manager）"
              />
              <input
                aria-label={`账号 ${index + 1} 登录账号`}
                value={acc.identity}
                onChange={(event) => onAccountChange(acc.key, { identity: event.target.value })}
                placeholder="登录账号 / 邮箱"
              />
              <input
                aria-label={`账号 ${index + 1} 密码`}
                value={acc.password}
                onChange={(event) => onAccountChange(acc.key, { password: event.target.value })}
                placeholder="密码"
                autoComplete="off"
              />
              <label className="acc-priv">
                <input
                  type="checkbox"
                  checked={acc.is_privileged}
                  onChange={(event) =>
                    onAccountChange(acc.key, { is_privileged: event.target.checked })
                  }
                />
                高权
              </label>
              <button
                type="button"
                className="btn btn-sm acc-remove"
                aria-label={`删除账号 ${index + 1}`}
                onClick={() => onRemoveAccount(acc.key)}
                disabled={draft.accounts.length <= 1}
              >
                删除
              </button>
            </div>
          ))}
        </div>
        <button type="button" className="btn btn-sm add-account-btn" onClick={onAddAccount}>
          + 添加账号
        </button>
      </div>

      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="target-prompt">
          用户原始需求原话（用于 Layer 3 减法与凭空卡点审查）
        </label>
        <textarea
          id="target-prompt"
          value={draft.user_prompt}
          onChange={(event) => onChange({ user_prompt: event.target.value })}
          placeholder="粘贴用户原始需求原话，便于审查额外建设与凭空卡点…"
        />
      </div>
    </div>
  );
}

export default function NewAuditPage() {
  const navigate = useNavigate();
  const toast = useToast();

  const [mode, setMode] = useState<InputMode>("auto");
  const [draft, setDraft] = useState<Draft>(initialDraft);

  const [chatUrl, setChatUrl] = useState("");
  const [savedCredentials, setSavedCredentials] = useState<SavedCredential[]>([]);
  const [credsLoading, setCredsLoading] = useState(true);
  const [credSelection, setCredSelection] = useState("");
  const [token, setToken] = useState("");
  const [rememberCred, setRememberCred] = useState(true);

  const [resolving, setResolving] = useState(false);
  const [resolveResult, setResolveResult] = useState<ResolveResult | null>(null);
  const [resolveError, setResolveError] = useState<string | null>(null);
  const [resolveLogs, setResolveLogs] = useState<LogLine[]>([]);

  // 解析结果自带的网关鉴权 Cookie（由平台鉴权自动继承）：
  // 不直接回填到可见输入框，仅在提交 AuditTarget 时自动携带；手动填写仍可覆盖。
  const [inheritedCookie, setInheritedCookie] = useState("");

  const [runBrowser, setRunBrowser] = useState(true);
  const [runApiRedteam, setRunApiRedteam] = useState(true);
  const [runStatic, setRunStatic] = useState(true);

  const [runners, setRunners] = useState<RunnerNode[]>([]);
  const [runnersLoaded, setRunnersLoaded] = useState(false);
  const [layer2Enabled, setLayer2Enabled] = useState(false);
  const [layer2RunnerId, setLayer2RunnerId] = useState("");
  const [layer2LeaderAgent, setLayer2LeaderAgent] = useState<SupportedAgent>("claude");
  const [layer2LeaderModel, setLayer2LeaderModel] = useState("");
  const [layer2WorkerAgent, setLayer2WorkerAgent] = useState<SupportedAgent>("agy");
  const [layer2WorkerModel, setLayer2WorkerModel] = useState("");
  const [layer2WorkerConcurrency, setLayer2WorkerConcurrency] = useState(2);
  const [layer2MaxSteps, setLayer2MaxSteps] = useState(25);
  const layer2AutoPicked = useRef(false);
  const [runStatus, setRunStatus] = useState<RunStatus>("idle");
  const [runLogs, setRunLogs] = useState<LogLine[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const [runResult, setRunResult] = useState<AuditReport | null>(null);
  const [elapsedMs, setElapsedMs] = useState(0);

  const navigateTimer = useRef<number | null>(null);

  /* ---------- Load saved domain credentials ---------- */
  useEffect(() => {
    let active = true;
    api
      .listCredentials()
      .then((items) => {
        if (active) setSavedCredentials(items);
      })
      .catch(() => {
        if (active) setSavedCredentials([]);
      })
      .finally(() => {
        if (active) setCredsLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  /* ---------- Load online runner pool for Layer 2 ---------- */
  useEffect(() => {
    let active = true;
    api
      .listRunners()
      .then((items) => {
        if (active) setRunners(items);
      })
      .catch(() => {
        if (active) setRunners([]);
      })
      .finally(() => {
        if (active) setRunnersLoaded(true);
      });
    return () => {
      active = false;
    };
  }, []);

  const onlineRunners = runners.filter((runner) => runner.status === "online" && !runner.paused);

  useEffect(() => {
    if (!layer2Enabled || layer2AutoPicked.current) return;
    if (onlineRunners.length > 0) {
      layer2AutoPicked.current = true;
      setLayer2RunnerId(onlineRunners[0].runner_id);
    }
  }, [layer2Enabled, onlineRunners]);

  function handleToggleLayer2(checked: boolean) {
    setLayer2Enabled(checked);
    if (!checked) return;
    const firstOnline = onlineRunners[0];
    if (firstOnline) {
      layer2AutoPicked.current = true;
      setLayer2RunnerId(firstOnline.runner_id);
    } else {
      layer2AutoPicked.current = false;
      setLayer2RunnerId("");
    }
  }

  /* ---------- Live elapsed timer while audit is running ---------- */
  useEffect(() => {
    if (runStatus !== "running") return;
    const startedAt = Date.now();
    setElapsedMs(0);
    const timer = window.setInterval(() => {
      setElapsedMs(Date.now() - startedAt);
    }, 250);
    return () => window.clearInterval(timer);
  }, [runStatus]);

  /* ---------- Clear pending auto-navigation timer on unmount ---------- */
  useEffect(
    () => () => {
      if (navigateTimer.current !== null) {
        window.clearTimeout(navigateTimer.current);
        navigateTimer.current = null;
      }
    },
    [],
  );

  const effectiveCred = credSelection || (savedCredentials.length > 0 ? `saved:${savedCredentials[0].id}` : "paste");
  const selectionValid =
    effectiveCred === "paste" ||
    savedCredentials.some((item) => `saved:${item.id}` === effectiveCred);
  const credValue = selectionValid
    ? effectiveCred
    : savedCredentials.length > 0
      ? `saved:${savedCredentials[0].id}`
      : "paste";
  const isPasteCred = credValue === "paste";
  const selectedSavedId = credValue.startsWith("saved:") ? credValue.slice("saved:".length) : null;
  const selectedSavedCredential =
    savedCredentials.find((item) => item.id === selectedSavedId) ?? null;

  const statusLabel =
    runStatus === "idle"
      ? "待命"
      : runStatus === "running"
        ? `执行中 · 已用时 ${(elapsedMs / 1000).toFixed(1)}s`
        : runStatus === "done"
          ? "已完成"
          : "失败";

  const defaultRunLogs: LogLine[] = [
    { tone: "info", text: `$ app-audit run "${draft.name.trim() || "待测制品"}" --gate` },
    {
      tone: "info",
      text: "粘贴对话链接点「自动解析」，或填写参数后点「立即开始黑盒体检」查看实时过程…",
    },
  ];

  function updateDraft(patch: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...patch }));
  }

  function updateAccount(key: string, patch: Partial<AccountSpec>) {
    setDraft((current) => ({
      ...current,
      accounts: current.accounts.map((acc) => (acc.key === key ? { ...acc, ...patch } : acc)),
    }));
  }

  function addAccount() {
    setDraft((current) => ({
      ...current,
      accounts: [...current.accounts, newAccountRow()],
    }));
  }

  function removeAccount(key: string) {
    setDraft((current) =>
      current.accounts.length <= 1
        ? current
        : { ...current, accounts: current.accounts.filter((acc) => acc.key !== key) },
    );
  }

  function applyResolvedToDraft(target: ResolvedTarget) {
    setDraft((current) => ({
      ...current,
      name: target.name,
      base_url: target.base_url,
      agent: target.agent,
      mode: target.mode,
      model: target.model,
      gateway_cookie: "",
      source_dir: target.source_dir ?? current.source_dir,
      user_prompt: target.user_prompt,
      session_id: target.session_id,
      credential_host: target.credential_host || current.credential_host,
      token_usage: target.token_usage ?? null,
      accounts:
        target.accounts.length > 0
          ? target.accounts.map((acc) => newAccountRow(acc))
          : current.accounts,
    }));
  }

  async function persistCredential(
    chatUrlValue: string,
    pastedToken: string,
    alreadySaved: boolean,
  ) {
    const domain = hostOf(chatUrlValue);
    let saved = alreadySaved;
    if (!saved) {
      try {
        // 对齐后端 POST /api/credentials：{ host, auth_value, label }。
        await api.saveCredential({
          host: domain,
          auth_value: pastedToken,
          label: "控制台保存",
        });
        saved = true;
      } catch {
        // 解析请求已携带 save_credential=true，由后端兜底保存
      }
    }
    let items: SavedCredential[] = [];
    try {
      items = await api.listCredentials();
      setSavedCredentials(items);
    } catch {
      // 刷新失败不影响本次解析结果
    }
    if (saved) {
      const matched = items.find(
        (item) =>
          Boolean(domain) &&
          (item.domain === domain || domain.endsWith(item.domain) || item.domain.endsWith(domain)),
      );
      if (matched) setCredSelection(`saved:${matched.id}`);
      setResolveLogs((current) => [
        ...current,
        { tone: "ok", text: `✓ 已记住 ${domain || "该域名"} 的平台鉴权，下次免填` },
      ]);
    }
  }

  async function handleResolve() {
    if (resolving) return;
    const url = chatUrl.trim();
    if (!url) {
      toast.show("请粘贴 Blade Agent 原对话链接", "error");
      return;
    }
    const pasted = token.trim();
    if (isPasteCred && !pasted) {
      toast.show("请粘贴平台鉴权 Cookie / blade_token / PAT Key，或选择已保存的鉴权", "error");
      return;
    }

    const saveRequested = isPasteCred && rememberCred && Boolean(pasted);
    setResolving(true);
    setResolveError(null);
    setResolveResult(null);
    setResolveLogs([
      {
        tone: "running",
        text: `POST /api/resolvers/blade-agent  chat_url=${shorten(url, 62)}`,
      },
    ]);

    try {
      // 对齐后端 BladeAgentResolveRequest：auth / credential_host / save_credential。
      const result = await api.resolveBladeAgent(
        {
          chat_url: url,
          auth: isPasteCred ? pasted : "",
          credential_host: isPasteCred ? "" : (selectedSavedCredential?.domain ?? ""),
          save_credential: saveRequested,
          credential_label: saveRequested ? "控制台保存" : "",
        },
        { token: isPasteCred ? pasted : "" },
      );
      setResolveResult(result);
      setResolveLogs(result.steps.map(stepToLogLine));

      if (!result.ok) {
        const message = result.message || "对话链接自动解析失败";
        setResolveError(message);
        toast.show(message, "error");
        return;
      }

      applyResolvedToDraft(result.target);
      setInheritedCookie(result.target.gateway_cookie || (isPasteCred ? pasted : ""));
      toast.show(`已从对话链接自动解析「${result.target.name || "目标制品"}」全部体检参数`);

      if (saveRequested) {
        void persistCredential(url, pasted, result.credentialSaved);
      }
    } catch (err) {
      const message = readableError(err);
      setResolveError(message);
      setResolveLogs((current) => [...current, { tone: "err", text: `✗ ${message}` }]);
      toast.show(message, "error");
    } finally {
      setResolving(false);
    }
  }

  async function handleStartAudit() {
    if (runStatus === "running") return;

    const name = draft.name.trim();
    const baseUrl = draft.base_url.trim();
    if (!name || !baseUrl) {
      toast.show("请先填写制品名称与活体访问地址（自动解析或手动填写）", "error");
      return;
    }

    const accounts: AccountSpec[] = draft.accounts
      .map((acc) => ({
        label: acc.label.trim(),
        role: acc.role.trim() || "user",
        identity: acc.identity.trim(),
        password: acc.password.trim(),
        is_privileged: acc.is_privileged,
      }))
      .filter((acc) => Boolean(acc.label || acc.identity || acc.password));

    const normalizedMaxSteps = Math.max(1, Math.min(100, Math.round(layer2MaxSteps) || 25));

    const layer2Config: Layer2Config | null = layer2Enabled
      ? {
          enabled: true,
          runner_id: onlineRunners.some((runner) => runner.runner_id === layer2RunnerId)
            ? layer2RunnerId
            : "",
          leader_agent: layer2LeaderAgent,
          leader_model: layer2LeaderModel.trim(),
          worker_agent: layer2WorkerAgent,
          worker_model: layer2WorkerModel.trim(),
          worker_concurrency: layer2WorkerConcurrency,
          max_steps_per_mission: normalizedMaxSteps,
        }
      : null;

    const payload: AuditTargetPayload = {
      name,
      base_url: baseUrl,
      user_prompt: draft.user_prompt.trim(),
      accounts,
      gateway_cookie: draft.gateway_cookie.trim() || inheritedCookie,
      source_dir: draft.source_dir.trim() || null,
      agent: draft.agent.trim() || "unknown",
      model: draft.model.trim() || "unknown",
      mode: draft.mode.trim() || "unknown",
      session_id: draft.session_id.trim(),
      credential_host: draft.credential_host.trim(),
      run_browser: runBrowser,
      run_api_redteam: runApiRedteam,
      run_static: runStatic,
      token_usage: draft.token_usage ?? null,
      ...(layer2Config ? { layer2: layer2Config } : {}),
    };

    const selected = [
      runBrowser
        ? "browser_crawl · 多角色爬点与步骤截图"
        : null,
      runApiRedteam ? "api_redteam · 跨角色 API 越权红队" : null,
      runStatic ? "static_source · 源码静态异味探针" : null,
    ].filter((value): value is string => Boolean(value));

    const runningLines: LogLine[] =
      selected.length > 0
        ? selected.map((label, index) => ({
            tone: "running",
            text: `[${index + 1}/${selected.length}] ${label}`,
          }))
        : [{ tone: "warn", text: "未选择任何探针，本次体检将没有有效证据" }];

    if (navigateTimer.current !== null) {
      window.clearTimeout(navigateTimer.current);
      navigateTimer.current = null;
    }
    setRunStatus("running");
    setRunError(null);
    setRunResult(null);
    setRunLogs([{ tone: "info", text: `$ app-audit run "${name}" --gate` }, ...runningLines]);

    try {
      const report = await api.createAudit(payload);
      const score = formatScore(report.total_score);
      const doneLines: LogLine[] = [
        { tone: "info", text: `$ app-audit run "${name}" --gate` },
        { tone: "ok", text: `✓ 探针执行回执（${report.probes.length} 项）` },
        ...report.probes.map((probe): LogLine => {
          const tone: LogTone =
            probe.status === "ok" ? "ok" : probe.status === "error" ? "err" : "info";
          const mark = probe.status === "ok" ? "✓" : probe.status === "error" ? "✗" : "•";
          return {
            tone,
            text: `${mark} ${probe.name}（${probe.duration_ms}ms）：${probe.detail || "无补充说明"}`,
          };
        }),
        {
          tone: report.grade === "ERR" ? "warn" : "ok",
          text: `[scoring] 总分 ${score}/100 → Grade ${report.grade}（${
            GRADE_CONCLUSION[report.grade] ?? ""
          }）`,
        },
        { tone: "ok", text: "✓ 已入库总览体检表，并生成 bug-list.html / audit-report.json" },
      ];

      setRunResult(report);
      setRunLogs(doneLines);
      setRunStatus("done");
      toast.show(`体检完成（Grade ${report.grade} · ${score} 分），正在打开详情…`);

      if (report.audit_id) {
        navigateTimer.current = window.setTimeout(() => {
          navigateTimer.current = null;
          navigate(`/audits/${encodeURIComponent(report.audit_id)}`);
        }, 1200);
      }
    } catch (err) {
      const message = readableError(err);
      setRunStatus("error");
      setRunError(message);
      setRunLogs((current) => [
        ...current.map((line) =>
          line.tone === "running"
            ? {
                tone: "err" as LogTone,
                text: `✗ ${line.text.replace(/^\[\d+\/\d+\]\s*/, "")}`,
              }
            : line,
        ),
        { tone: "err", text: `✗ 体检失败：${message}` },
      ]);
      toast.show(message, "error");
    }
  }

  function openRunDetail() {
    if (!runResult?.audit_id) return;
    if (navigateTimer.current !== null) {
      window.clearTimeout(navigateTimer.current);
      navigateTimer.current = null;
    }
    navigate(`/audits/${encodeURIComponent(runResult.audit_id)}`);
  }

  return (
    <div className="view-enter">
      <div className="section-head">
        <div>
          <h1>发起新制品黑盒体检</h1>
          <p>
            只需贴一条原对话链接（鉴权按域名保存一次即可复用），自动拉取活体预览地址、多角色测试账号、原始需求与源码快照；也支持手动输入任意外部
            Web 制品。
          </p>
        </div>
      </div>

      <div className="grid-12 new-audit-grid">
        {/* ==================== Left: locate target ==================== */}
        <div className="card">
          <div className="card-title">
            <span>1. 定位被测制品</span>
            <span className="card-sub">
              {mode === "auto"
                ? "对应 POST /api/resolvers/blade-agent → POST /api/audits"
                : "对应 POST /api/audits（通用外部制品）"}
            </span>
          </div>

          <div className="mode-tabs" role="tablist" aria-label="制品定位方式">
            <button
              type="button"
              role="tab"
              id="mode-tab-auto"
              aria-selected={mode === "auto"}
              aria-controls="panel-auto"
              className={`mode-tab${mode === "auto" ? " active" : ""}`}
              onClick={() => setMode("auto")}
            >
              ⚡ 对话链接自动解析（推荐）
            </button>
            <button
              type="button"
              role="tab"
              id="mode-tab-manual"
              aria-selected={mode === "manual"}
              aria-controls="panel-manual"
              className={`mode-tab${mode === "manual" ? " active" : ""}`}
              onClick={() => setMode("manual")}
            >
              手动填写（通用外部 Web 制品）
            </button>
          </div>

          {mode === "auto" ? (
            <div id="panel-auto" role="tabpanel" aria-labelledby="mode-tab-auto" data-testid="auto-panel">
              <div className="field">
                <label htmlFor="chat-url">
                  原对话链接 *（粘贴即可自动识别制品 URL、账号、模型与源码）
                </label>
                <div className="url-bar">
                  <input
                    id="chat-url"
                    value={chatUrl}
                    onChange={(event) => setChatUrl(event.target.value)}
                    placeholder="https://agent-xxx.bladeai.com.cn/p/3/chat/2026-..."
                    autoComplete="off"
                    spellCheck={false}
                  />
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void handleResolve()}
                    disabled={resolving || credsLoading}
                  >
                    {resolving ? "解析中…" : "⚡ 自动解析"}
                  </button>
                </div>
              </div>

              <div className="field">
                <label htmlFor="cred-select">
                  平台鉴权（同一域名只需填一次，自动复用给预览域与文件拉取）
                </label>
                <div className="cred-row">
                  <select
                    id="cred-select"
                    value={credValue}
                    onChange={(event) => setCredSelection(event.target.value)}
                    disabled={credsLoading}
                  >
                    {savedCredentials.map((cred) => (
                      <option key={cred.id} value={`saved:${cred.id}`}>
                        {cred.label}
                      </option>
                    ))}
                    <option value="paste">
                      {savedCredentials.length > 0
                        ? "粘贴新的 Cookie / blade_token / PAT Key"
                        : "粘贴 Cookie / blade_token / PAT Key"}
                    </option>
                  </select>
                  {isPasteCred ? (
                    <input
                      id="auth-token"
                      aria-label="平台鉴权令牌"
                      type="password"
                      value={token}
                      onChange={(event) => setToken(event.target.value)}
                      placeholder="粘贴浏览器 Cookie（含 blade_token=...）或 Bearer PAT Key…"
                      autoComplete="off"
                      disabled={credsLoading}
                    />
                  ) : (
                    <input
                      id="auth-token"
                      aria-label="平台鉴权令牌"
                      value="已复用本机保存的 blade_token（可从左侧切换替换）"
                      readOnly
                      className="readonly-input"
                    />
                  )}
                </div>
                {!isPasteCred && selectedSavedCredential ? (
                  <div className="field-hint">
                    已保存鉴权：
                    {selectedSavedCredential.detail || "仅显示脱敏预览"} ·
                    同一域名自动复用给预览域与文件拉取
                  </div>
                ) : null}
                {isPasteCred ? (
                  <label className="check-line" htmlFor="remember-cred">
                    <input
                      id="remember-cred"
                      type="checkbox"
                      checked={rememberCred}
                      onChange={(event) => setRememberCred(event.target.checked)}
                    />
                    <span>记住该域名鉴权，下次免填</span>
                  </label>
                ) : null}
                {!credsLoading && savedCredentials.length === 0 && isPasteCred ? (
                  <div className="field-hint">
                    尚未保存任何域名鉴权；勾选「记住该域名鉴权，下次免填」后，下次可直接复用。
                  </div>
                ) : null}
              </div>

              {resolveResult && resolveResult.ok ? (
                <div className="resolved-box" data-testid="resolved-summary">
                  <div className="resolved-head">
                    <div className="resolved-title-row">
                      <span className="tag green">已自动识别 5 项上下文</span>
                      <b>{resolveResult.target.name || "未命名制品"}</b>
                    </div>
                    <span className="card-sub">
                      {resolveResult.target.agent || "unknown"} /{" "}
                      {resolveResult.target.mode || "unknown"} ·{" "}
                      {resolveResult.target.model || "unknown"}
                    </span>
                  </div>
                  <div className="resolved-grid">
                    <div className="resolved-item">
                      <div className="rk">制品名称与来源对话</div>
                      <div className="rv">
                        {resolveResult.target.name || "—"}
                        <div className="resolved-sub mono">
                          {resolveResult.target.chatUrl || chatUrl}
                        </div>
                      </div>
                    </div>
                    <div className="resolved-item">
                      <div className="rk">
                        活体预览地址（来自 <code className="ic">/ports</code>）
                      </div>
                      <div className="rv">
                        <code className="ic">
                          {resolveResult.target.base_url || "未发现活体预览地址"}
                        </code>
                      </div>
                    </div>
                    <div className="resolved-item">
                      <div className="rk">多角色账号（来自交付消息 + seed 兜底）</div>
                      <div className="rv resolved-accounts">
                        {resolveResult.target.accounts.length > 0 ? (
                          resolveResult.target.accounts.map((acc, index) => (
                            <span
                              key={`${acc.identity}-${index}`}
                              className={acc.is_privileged ? "tag purple" : "tag"}
                            >
                              {accountTagText(acc)}
                            </span>
                          ))
                        ) : (
                          <span className="card-sub">未识别到账号，可在下方手动补充</span>
                        )}
                      </div>
                    </div>
                    <div className="resolved-item">
                      <div className="rk">
                        源码静态扫描快照（来自 <code className="ic">/ls</code> +{" "}
                        <code className="ic">/files</code>，免 SSH）
                      </div>
                      <div className="rv">{resolveResult.target.sourceSummary}</div>
                    </div>
                    <div className="resolved-item">
                      <div className="rk">生成 Token（来自 /stats · BA 口径）</div>
                      <div className="rv">
                        {resolveResult.target.token_usage ? (
                          <>
                            <b>{formatTokens(resolveResult.target.token_usage.total_tokens)}</b>
                            {!resolveResult.target.token_usage.complete ? (
                              <span className="tag amber" style={{ marginLeft: 6 }}>
                                部分采样
                              </span>
                            ) : null}
                            <div className="resolved-sub mono">
                              入 {formatTokens(resolveResult.target.token_usage.prompt_tokens)} · 出{" "}
                              {formatTokens(resolveResult.target.token_usage.completion_tokens)}
                              {resolveResult.target.token_usage.cache_hit_ratio != null
                                ? ` · 缓存命中 ${formatRate(
                                    resolveResult.target.token_usage.cache_hit_ratio <= 1
                                      ? resolveResult.target.token_usage.cache_hit_ratio * 100
                                      : resolveResult.target.token_usage.cache_hit_ratio,
                                  )}%`
                                : ""}
                              {` · ${resolveResult.target.token_usage.model_requests} 次请求 · ${formatDurationMs(
                                resolveResult.target.token_usage.duration_ms,
                              )}`}
                            </div>
                          </>
                        ) : (
                          <span className="card-sub">暂未获取到（不影响体检）</span>
                        )}
                      </div>
                    </div>
                    <div className="resolved-item resolved-item-wide">
                      <div className="rk">原始需求原话（来自第 1 条用户消息）</div>
                      <div
                        className="rv resolved-prompt"
                        title={resolveResult.target.user_prompt}
                      >
                        {resolveResult.target.user_prompt || "未识别到原始需求"}
                      </div>
                    </div>
                  </div>
                  <div className="resolved-foot">
                    ✓ 已自动填充到下方体检参数，可直接点击「▶ 立即开始黑盒体检」；需要修改请展开微调。
                  </div>
                </div>
              ) : null}

              {resolveLogs.length > 0 ? (
                <div className="resolve-log-wrap" data-testid="resolve-log">
                  <div className="resolve-log-title">解析步骤</div>
                  <div className="run-log" role="log" aria-label="解析步骤日志">
                    {resolveLogs.map((line, index) => (
                      <div key={index} className={`run-line ${line.tone}`}>
                        {line.tone === "running" ? (
                          <span className="spinner" aria-hidden="true" />
                        ) : null}
                        <span>{line.text}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              {resolveError ? (
                <div className="notice error" role="alert" style={{ marginTop: 12 }}>
                  {resolveError}
                </div>
              ) : null}

              <details className="adv-details">
                <summary>
                  <span className="adv-arrow" aria-hidden="true">
                    ▸
                  </span>
                  需要微调？展开查看或覆盖自动解析出的完整字段（URL / 账号 / 原始需求）
                </summary>
                <SharedFields
                  draft={draft}
                  onChange={updateDraft}
                  onAccountChange={updateAccount}
                  onAddAccount={addAccount}
                  onRemoveAccount={removeAccount}
                />
              </details>
            </div>
          ) : (
            <div
              id="panel-manual"
              role="tabpanel"
              aria-labelledby="mode-tab-manual"
              data-testid="manual-form"
            >
              <p className="notice" style={{ marginBottom: 14 }}>
                适用于任意外部 Web 制品：填写活体访问地址、可选网关 Cookie、多角色测试账号与原始需求即可发起通用黑盒体检。
              </p>
              <SharedFields
                draft={draft}
                onChange={updateDraft}
                onAccountChange={updateAccount}
                onAddAccount={addAccount}
                onRemoveAccount={removeAccount}
              />
            </div>
          )}
        </div>

        {/* ==================== Right: probes + live status ==================== */}
        <div className="stack">
          <div className="card">
            <div className="card-title">
              <span>2. 探针组合与门禁选项</span>
              <span className="card-sub">Layer 1 全自动黑盒</span>
            </div>

            <label className="probe-toggle">
              <input
                type="checkbox"
                checked={runBrowser}
                onChange={(event) => setRunBrowser(event.target.checked)}
                disabled={runStatus === "running"}
              />
              <span className="probe-toggle-body">
                <span className="probe-toggle-title">
                  <b>Layer 1a · Playwright 多角色爬点与步骤截图</b>{" "}
                  <code className="probe-code">run_browser</code>
                </span>
                <span className="card-sub probe-desc">
                  遍历菜单与弹窗，捕获 HTTP≥400、报错横幅、15 位原始 ID、外链 CDN，按步截图
                </span>
              </span>
            </label>

            <label className="probe-toggle">
              <input
                type="checkbox"
                checked={runApiRedteam}
                onChange={(event) => setRunApiRedteam(event.target.checked)}
                disabled={runStatus === "running"}
              />
              <span className="probe-toggle-body">
                <span className="probe-toggle-title">
                  <b>Layer 1b · 跨角色 API 越权红队</b>{" "}
                  <code className="probe-code">run_api_redteam</code>
                </span>
                <span className="card-sub probe-desc">
                  低权直打 user/roleAssignment/setting 表，命中后自动复原不污染数据
                </span>
              </span>
            </label>

            <label className="probe-toggle">
              <input
                type="checkbox"
                checked={runStatic}
                onChange={(event) => setRunStatic(event.target.checked)}
                disabled={runStatus === "running"}
              />
              <span className="probe-toggle-body">
                <span className="probe-toggle-title">
                  <b>Layer 1c · 源码静态异味探针</b>{" "}
                  <code className="probe-code">run_static</code>
                </span>
                <span className="card-sub probe-desc">
                  检测绕过 generated/client.ts、expand[0]、未关 autoCancellation、硬编码员工名
                </span>
              </span>
            </label>

            <label className="probe-toggle">
              <input
                type="checkbox"
                checked={layer2Enabled}
                onChange={(event) => handleToggleLayer2(event.target.checked)}
                disabled={runStatus === "running"}
              />
              <span className="probe-toggle-body">
                <span className="probe-toggle-title">
                  <b>Layer 2 · 分布式 AI 深度试跑（Leader 强模型 + 多快速视觉 Worker）</b>
                </span>
                <span className="card-sub probe-desc">
                  在 Layer 1 基础地图之上由 Leader 规划业务边界任务，多个快速视觉 Worker 并发真实点测并截图，终审合并进报告
                </span>
              </span>
            </label>

            {layer2Enabled ? (
              <div className="l2-config" data-testid="layer2-config">
                <div className="notice warn l2-reach-hint">
                  请确保所选执行节点可直连被测制品地址，开跑前会先做 1 秒预检
                </div>

                <div className="l2-field">
                  <label htmlFor="layer2-runner">执行节点</label>
                  <select
                    id="layer2-runner"
                    value={
                      onlineRunners.some((runner) => runner.runner_id === layer2RunnerId)
                        ? layer2RunnerId
                        : ""
                    }
                    onChange={(event) => {
                      layer2AutoPicked.current = true;
                      setLayer2RunnerId(event.target.value);
                    }}
                    disabled={runStatus === "running"}
                  >
                    <option value="">任意在线节点（自动分配）</option>
                    {onlineRunners.map((runner) => (
                      <option key={runner.runner_id} value={runner.runner_id}>
                        {runner.name}（{runner.hostname || runner.runner_id}）
                      </option>
                    ))}
                  </select>
                </div>

                {runnersLoaded && onlineRunners.length === 0 ? (
                  <div className="notice warn l2-no-runner">
                    当前没有在线执行节点：请先前往{" "}
                    <Link to="/runners" className="l2-inline-link">
                      执行节点页
                    </Link>{" "}
                    点击「+ 接入本机」接入一台电脑。
                  </div>
                ) : null}

                <div className="l2-row">
                  <div className="l2-field">
                    <label htmlFor="layer2-leader-agent">Leader CLI</label>
                    <select
                      id="layer2-leader-agent"
                      value={layer2LeaderAgent}
                      onChange={(event) =>
                        setLayer2LeaderAgent(event.target.value as SupportedAgent)
                      }
                      disabled={runStatus === "running"}
                    >
                      <option value="claude">claude</option>
                      <option value="codex">codex</option>
                      <option value="agy">agy</option>
                      <option value="opencode">opencode</option>
                    </select>
                  </div>
                  <div className="l2-field">
                    <label htmlFor="layer2-leader-model">Leader 模型（可选）</label>
                    <input
                      id="layer2-leader-model"
                      value={layer2LeaderModel}
                      onChange={(event) => setLayer2LeaderModel(event.target.value)}
                      placeholder="留空用默认，或填如 opus / gpt-5.4"
                      disabled={runStatus === "running"}
                    />
                  </div>
                </div>

                <div className="l2-row">
                  <div className="l2-field">
                    <label htmlFor="layer2-worker-agent">Worker CLI</label>
                    <select
                      id="layer2-worker-agent"
                      value={layer2WorkerAgent}
                      onChange={(event) => setLayer2WorkerAgent(event.target.value as SupportedAgent)}
                      disabled={runStatus === "running"}
                    >
                      <option value="agy">agy</option>
                      <option value="opencode">opencode</option>
                      <option value="claude">claude</option>
                      <option value="codex">codex</option>
                    </select>
                  </div>
                  <div className="l2-field">
                    <label htmlFor="layer2-worker-model">Worker 快速视觉模型（可选）</label>
                    <input
                      id="layer2-worker-model"
                      value={layer2WorkerModel}
                      onChange={(event) => setLayer2WorkerModel(event.target.value)}
                      placeholder="如 flash / deepseek-v4.1-flash"
                      disabled={runStatus === "running"}
                    />
                  </div>
                </div>

                <div className="l2-row">
                  <div className="l2-field">
                    <label htmlFor="layer2-worker-concurrency">Worker 并发</label>
                    <select
                      id="layer2-worker-concurrency"
                      value={layer2WorkerConcurrency}
                      onChange={(event) => setLayer2WorkerConcurrency(Number(event.target.value))}
                      disabled={runStatus === "running"}
                    >
                      <option value={1}>1 路并发</option>
                      <option value={2}>2 路并发</option>
                      <option value={3}>3 路并发</option>
                      <option value={4}>4 路并发</option>
                    </select>
                  </div>
                  <div className="l2-field">
                    <label htmlFor="layer2-max-steps">单任务步数上限</label>
                    <input
                      id="layer2-max-steps"
                      type="number"
                      min={1}
                      max={100}
                      step={1}
                      value={layer2MaxSteps}
                      onChange={(event) => setLayer2MaxSteps(Number(event.target.value))}
                      disabled={runStatus === "running"}
                    />
                  </div>
                </div>
              </div>
            ) : null}

            <div className="probe-actions">
              <button
                type="button"
                className="btn btn-primary start-btn"
                onClick={() => void handleStartAudit()}
                disabled={runStatus === "running"}
              >
                {runStatus === "running" ? "正在体检中…" : "▶ 立即开始黑盒体检"}
              </button>
            </div>

            {!runBrowser && !runApiRedteam && !runStatic ? (
              <div className="notice warn" style={{ marginTop: 10 }}>
                未选择任何探针：没有有效体检证据时，结果会被判为「环境异常 · 体检未完成」。
              </div>
            ) : null}
          </div>

          <div className="card">
            <div className="card-title">
              <span>3. 实时执行状态</span>
              <span className="card-sub" data-testid="run-status-label">
                {statusLabel}
              </span>
            </div>
            <div className="run-log" role="log" aria-label="实时执行状态日志">
              {(runLogs.length > 0 ? runLogs : defaultRunLogs).map((line, index) => (
                <div key={index} className={`run-line ${line.tone}`}>
                  {line.tone === "running" ? (
                    <span className="spinner" aria-hidden="true" />
                  ) : null}
                  <span>{line.text}</span>
                </div>
              ))}
            </div>

            {runStatus === "done" && runResult ? (
              <div className="run-result" role="status">
                <div className="run-result-main">
                  <span className={`grade ${runResult.grade}`}>
                    Grade {runResult.grade} · {formatScore(runResult.total_score)} 分
                  </span>
                  <span className="run-result-text">
                    {runResult.audit_id
                      ? "体检完成，正在跳转到详情页…"
                      : "体检完成，但响应缺少 audit_id"}
                  </span>
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={openRunDetail}
                  disabled={!runResult.audit_id}
                >
                  查看本次体检详情 →
                </button>
              </div>
            ) : null}

            {runStatus === "error" && runError ? (
              <div className="notice error" role="alert" style={{ marginTop: 12 }}>
                体检失败：{runError}
              </div>
            ) : null}
          </div>
        </div>
      </div>

      {toast.node}
    </div>
  );
}
