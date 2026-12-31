"""WorkBuddyAdapter — 通过 WorkBuddy / CodeBuddy CLI 子进程调用并采集双向流量。

实测契约（macOS WorkBuddy Desktop 5.13.2 内置 `@genie/agent-cli` 2.185.0）：

1. **可执行文件与精简 Bundle 路由**：
   - 优先读取 `WORKBUDDY_CLI_PATH`，其次在 PATH 查找 `workbuddy` / `codebuddy`，
     宿主机模式下回退 macOS 桌面端内置路径
     `/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy`。
   - WorkBuddy 桌面端内置 CLI 仅打包 `dist/codebuddy-lite-wb.mjs`，必须注入
     `CODEBUDDY_FORCE_LITE_WB_BUNDLE=1` 才能命中该 bundle；独立 npm 安装的
     `@tencent-ai/codebuddy-code` 在该环境变量下会自动按 `lite-wb → headless → full`
     逐级回退，两套发行形态天然兼容。
   - 非交互全自动执行传 `-p <prompt> --output-format stream-json --verbose -y`
     并配合 `CODEBUDDY_IS_SANDBOX=1`（隔离 attempt 环境下放行高风险工具调用确认）。

2. **三段双向流量采集（路径 1）**：
   - **Hop 2（Agent ⇄ LLM 反向代理）**：
     WorkBuddy 的 `CustomModelsProductProvider` 在 `productName=WorkBuddy` 时读
     `$HOME/.workbuddy/models.json`，在 `productName=CodeBuddy` 时读
     `$HOME/.codebuddy/models.json`。我们在 attempt 专属隔离 `HOME` 下双写两处。
     `models.json` 的 `url` 为完整 Chat Completions 端点（自动补齐 `/chat/completions`）：
     开启 Wire 时指向 `http://127.0.0.1:8100/internal/wire-proxy/<attempt>/<provider>/chat/completions`，
     `apiKey` 填入短期 `capture_token`（WorkBuddy 以 `Authorization: Bearer <token>`
     发出，`proxy_api` 校验后由 `http_proxy` 剥离并换上真实上游/成本核算 key，
     **任何密钥与 capture_token 均不上命令行 argv**）。
     轮级关联头（`X-Octagon-Turn-Id` / `X-Octagon-Turn-Index`）及非敏感自定义头
     同时写入 `models.json` 并通过 `-H "Name: Value"` 透传。
   - **Hop 3（Agent ⇄ MCP 双向字节泵）**：
     通过 `--mcp-config <path> --strict-mcp-config` 仅加载当前场景声明并经
     `backend.wire.mcp_tap` 包装的 MCP Server，彻底隔离宿主机全局/工作区 `.mcp.json`。
   - **Hop 1（Host ⇄ CLI 事件流）**：
     `stream-json` 输出与 Claude Code 同构（`system/init`、`assistant`、`user`、
     `system/usage_update`、`result`），首行可能带 `serve <port>` 引导行（过滤不落
     `events.jsonl`），自定义模型的 `model` 字段带 `custom-local:` 前缀（归一剥离）。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..conversation.deadline import (
    ERROR_BUDGET_EXHAUSTED_BETWEEN_TURNS,
    AttemptBudgetExhausted,
    AttemptDeadline,
)
from ..conversation.plan import effective_conversation
from ..conversation.summary import summarize_conversation
from ..conversation.turns import render_turn_prompt, with_turn_ext
from ..conversation.writer import CONVERSATION_FILENAME, ConversationTraceWriter
from ..cost.credential import resolve_agent_base_url, resolve_agent_key
from ..model_providers import (
    ModelProviderSection,
    ModelRef,
    parse_model_ref,
    resolve_api_key,
)
from ..process.launcher import (
    AgentLauncher,
    AttemptSandbox,
    AttemptSpec,
    ExecSpec,
    HostLauncher,
)
from ..wire.turn_correlation import HEADER_TURN_ID, HEADER_TURN_INDEX
from .base import (
    AdapterCapabilities,
    AdapterResult,
    AdapterRunInput,
    ConversationTurn,
    build_security_meta,
    prompt_context,
    time_budget_notice,
)
from .cli_common import (
    append_stderr_file,
    cancel_stream_drain,
    close_quietly,
    drain_stream_to_bytes,
    finish_stream_drain,
)
from .token_usage import (
    compact_usage,
    empty_usage,
    estimate_tokens_from_event,
    result_usage_tokens,
    usage_detail,
)

logger = logging.getLogger(__name__)

# attempt_id → WorkBuddy session UUID 的确定性命名空间。
_WB_SESSION_NAMESPACE = uuid.UUID("9c8b4e61-2c44-4d39-9e77-5a1f08b7c421")

_DEFAULT_MAX_INPUT_TOKENS = 200_000
_DEFAULT_MAX_OUTPUT_TOKENS = 16_384

_CUSTOM_LOCAL_PREFIX = "custom-local:"
_BOOTSTRAP_SERVE_LINE_RE = re.compile(r"^serve\s+\d+$")

# CLI 版本探测缓存：(cli_path, mtime) → version | None
_CLI_VERSION_CACHE: dict[tuple[str, float], str | None] = {}

# macOS WorkBuddy Desktop 内置的 CLI 候选路径（仅宿主机模式回退使用）。
_MACOS_BUNDLED_CLI_CANDIDATES: tuple[Path, ...] = (
    Path("/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"),
    Path.home() / "Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy",
)

# 绝不允许出现在命令行 `-H` 参数上的敏感/认证头名（小写）。
_FORBIDDEN_ARGV_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "cookie",
    "set-cookie",
    "x-octagon-capture-token",
})

_DYNAMIC_HEADER_PREFIXES = ("x-eval-", "x-octagon-")


def strip_custom_local_prefix(model: str | None) -> str | None:
    """剥离 WorkBuddy 自定义模型内部附加的 `custom-local:` 前缀。"""
    if not model:
        return model
    cleaned = model.strip()
    if cleaned.startswith(_CUSTOM_LOCAL_PREFIX):
        return cleaned[len(_CUSTOM_LOCAL_PREFIX):]
    return cleaned


def ensure_chat_completions_url(base_url: str) -> str:
    """将 provider / wire-proxy base URL 规范化为 `/chat/completions` 完整端点。

    WorkBuddy `models.json` 的 `url` 字段直接作为请求目标 URL（内部逻辑为
    `ensured /chat/completions`）。对形如 `https://openrouter.ai/api/v1` 或
    `http://127.0.0.1:8100/internal/wire-proxy/<att>/<prov>` 的前缀补齐
    `/chat/completions`，使其既满足 WorkBuddy 客户端要求，也能命中 `http_proxy`
    的模型完整性校验路由（`path == "chat/completions"`）。
    """
    trimmed = base_url.rstrip("/")
    if trimmed.lower().endswith("/chat/completions"):
        return trimmed
    return f"{trimmed}/chat/completions"


def resolve_host_workbuddy_cli(
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """宿主机上定位 WorkBuddy / CodeBuddy CLI 可执行文件。

    优先级：
    1. `WORKBUDDY_CLI_PATH` 环境变量（显式指定）；
    2. PATH 中的 `workbuddy` 或 `codebuddy`；
    3. macOS `/Applications/WorkBuddy.app` 内置 CLI。
    """
    env_override = os.environ.get("WORKBUDDY_CLI_PATH", "").strip()
    if env_override:
        candidate = Path(env_override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    for binary in ("workbuddy", "codebuddy"):
        found = which(binary)
        if found:
            return found
    for bundled in _MACOS_BUNDLED_CLI_CANDIDATES:
        try:
            if bundled.is_file() and os.access(bundled, os.X_OK):
                return str(bundled)
        except OSError:
            continue
    return None


def _resolve_sandbox_or_host_cli(sandbox: AttemptSandbox) -> str | None:
    """根据执行场合定位 CLI：容器沙盒内只查镜像 PATH，宿主机支持桌面端内置路径回退。"""
    if sandbox.locus != "host":
        return sandbox.resolve_cli("workbuddy") or sandbox.resolve_cli("codebuddy")
    env_override = os.environ.get("WORKBUDDY_CLI_PATH", "").strip()
    if env_override:
        candidate = Path(env_override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    found = sandbox.resolve_cli("workbuddy") or sandbox.resolve_cli("codebuddy")
    if found:
        return found
    for bundled in _MACOS_BUNDLED_CLI_CANDIDATES:
        try:
            if bundled.is_file() and os.access(bundled, os.X_OK):
                return str(bundled)
        except OSError:
            continue
    return None


def _detect_cli_version(cli_path: str) -> str | None:
    """best-effort 探测宿主机 CLI 版本（`--version` 有独立快路径，无需加载 bundle）。"""
    try:
        stat = Path(cli_path).stat()
    except OSError:
        return None
    key = (cli_path, stat.st_mtime)
    if key in _CLI_VERSION_CACHE:
        return _CLI_VERSION_CACHE[key]
    detected: str | None = None
    try:
        proc = subprocess.run(
            [cli_path, "--version"],
            capture_output=True,
            timeout=3.0,
        )
        lines = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if lines:
            detected = lines[0].strip()
    except Exception:  # noqa: BLE001
        detected = None
    _CLI_VERSION_CACHE[key] = detected
    return detected


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def _sanitize_header_value(value: Any) -> str:
    return str(value).replace("\r", "").replace("\n", "").strip()


def _turn_headers(turn: Any) -> dict[str, str]:
    headers: dict[str, str] = {}
    turn_id = getattr(turn, "turn_id", None)
    if turn_id is not None:
        clean_id = _sanitize_header_value(turn_id)
        if clean_id:
            headers[HEADER_TURN_ID] = clean_id
    turn_index = getattr(turn, "turn_index", None)
    if turn_index is not None:
        clean_idx = _sanitize_header_value(turn_index)
        if clean_idx:
            headers[HEADER_TURN_INDEX] = clean_idx
    return headers


def _parse_header_block(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    parsed: dict[str, str] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        name, val = line.split(":", 1)
        clean_name = _sanitize_header_value(name)
        if clean_name:
            parsed[clean_name] = _sanitize_header_value(val)
    return parsed


def _merge_non_secret_headers(
    static_headers: dict[str, str],
    dynamic_headers: dict[str, str],
) -> dict[str, str]:
    """合并非敏感自定义头：x-octagon-*/x-eval-* 动态值覆盖静态值，绝不混入凭证头。"""
    ordered: list[str] = []
    values: dict[str, tuple[str, str]] = {}

    for name, value in static_headers.items():
        clean_name = _sanitize_header_value(name)
        if not clean_name or clean_name.lower() in _FORBIDDEN_ARGV_HEADERS:
            continue
        low = clean_name.lower()
        if low not in values:
            values[low] = (clean_name, _sanitize_header_value(value))
            ordered.append(low)

    for name, value in dynamic_headers.items():
        clean_name = _sanitize_header_value(name)
        if not clean_name or clean_name.lower() in _FORBIDDEN_ARGV_HEADERS:
            continue
        low = clean_name.lower()
        clean_val = _sanitize_header_value(value)
        if low not in values:
            values[low] = (clean_name, clean_val)
            ordered.append(low)
        elif low.startswith(_DYNAMIC_HEADER_PREFIXES):
            values[low] = (values[low][0], clean_val)

    return {values[k][0]: values[k][1] for k in ordered}


def _clear_stale_wb_session(iso_home: Path, session_id: str) -> None:
    """清理同 attempt 重跑时隔离 HOME 内残留的相同 session 文件。"""
    for dirname in (".codebuddy", ".workbuddy"):
        root = iso_home / dirname
        if not root.is_dir():
            continue
        for path in root.rglob(f"{session_id}.jsonl"):
            try:
                path.unlink()
                logger.info("清理同 attempt 重跑残留的 WorkBuddy session 文件: %s", path)
            except OSError as exc:  # pragma: no cover
                logger.warning("清理 WorkBuddy session 文件失败 %s: %s", path, exc)


def _write_server_side_tools_deny(iso_home: Path) -> None:
    """在隔离 HOME 的 settings.json 中禁用服务端联网工具。"""
    for dirname in (".workbuddy", ".codebuddy"):
        cfg_dir = iso_home / dirname
        cfg_dir.mkdir(parents=True, exist_ok=True)
        path = cfg_dir / "settings.json"
        try:
            current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            current = {}
        permissions = current.setdefault("permissions", {})
        deny = list(permissions.get("deny") or [])
        for tool in ("WebSearch", "WebFetch"):
            if tool not in deny:
                deny.append(tool)
        permissions["deny"] = deny
        _write_json_atomic(path, current)


def _extract_snapshot_turn_usage(event: dict[str, Any]) -> dict[str, Any] | None:
    """从 WorkBuddy `system/usage_update` (kind=snapshot) 提取轮级 usage 兜底。"""
    if event.get("type") != "system" or event.get("subtype") != "usage_update":
        return None
    meta = event.get("_meta")
    if not isinstance(meta, dict):
        return None
    turn_usage = meta.get("codebuddy.ai/turnUsage")
    if not isinstance(turn_usage, dict) or turn_usage.get("kind") != "snapshot":
        return None
    total = turn_usage.get("total")
    if not isinstance(total, dict):
        return None
    usage = total.get("usage")
    return usage if isinstance(usage, dict) else None


def _extract_result_error(final_result: dict[str, Any] | None) -> str | None:
    """WorkBuddy 在连接/执行错误时可能以 returncode=0 退出，错误写在 result.errors[]。"""
    if not isinstance(final_result, dict) or not final_result.get("is_error"):
        return None
    errors = final_result.get("errors")
    if isinstance(errors, list):
        parts = [str(e).strip() for e in errors if str(e).strip()]
        if parts:
            return "; ".join(parts)[:500]
    err_str = final_result.get("result") or final_result.get("error")
    if isinstance(err_str, str) and err_str.strip():
        return err_str.strip()[:500]
    return None


def _classify_outcome(
    returncode: int | None,
    final_result: dict[str, Any] | None,
    error_message: str | None,
) -> str:
    if error_message and "timeout" in error_message.lower():
        return "timeout"
    if returncode is None:
        return "cli_error"
    if final_result:
        subtype = str(final_result.get("subtype") or "")
        if "budget" in subtype:
            return "timeout"
        if subtype == "success" and not final_result.get("is_error"):
            return "completed"
        if final_result.get("is_error"):
            return "cli_error"
    if returncode != 0:
        return "cli_error"
    return "completed"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _append_jsonl(path: Path, data: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, default=str) + "\n")


class WorkBuddyAdapter:
    """通过 WorkBuddy / CodeBuddy CLI 运行评测并通过反代 + MCP tap 采集双向流量。"""

    agent_name = "workbuddy"
    capabilities = AdapterCapabilities(
        execution_locus="host",
        network_required="public_internet",
        interaction_answer=False,
        iterative_session=True,
    )

    def __init__(
        self,
        *,
        model: str,
        octagon_project_path: str | Path = ".",
        providers: dict[str, ModelProviderSection] | None = None,
        launcher: AgentLauncher | None = None,
    ) -> None:
        self.launcher: AgentLauncher = launcher or HostLauncher()
        self.capabilities = dataclasses.replace(
            type(self).capabilities,
            execution_locus=self.launcher.locus,
        )
        self.model = model
        self.octagon_project_path = str(Path(octagon_project_path).resolve())
        self.providers = providers or {}

    @property
    def wire_capture_capabilities(self) -> dict[str, Any]:
        """声明消费全部四类 Wire 注入（反代 URL、请求头/capture_token、进程 env、MCP 包装）。"""
        return {
            "process_env": True,
            "llm_base_url": True,
            "llm_headers": True,
            "mcp_rewrites": True,
        }

    def _build_models_payload(
        self,
        *,
        model_ref: ModelRef,
        target_url: str,
        api_key: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": model_ref.model,
            "name": model_ref.model,
            "vendor": "custom",
            "apiKey": api_key,
            "url": ensure_chat_completions_url(target_url),
            "maxInputTokens": _DEFAULT_MAX_INPUT_TOKENS,
            "maxOutputTokens": _DEFAULT_MAX_OUTPUT_TOKENS,
            "supportsToolCall": True,
            "supportsImages": True,
        }
        if headers:
            entry["headers"] = dict(headers)
        return {
            "models": [entry],
            "availableModels": [model_ref.model],
        }

    def _write_models_config(
        self,
        *,
        iso_home: Path,
        ro_dir: Path,
        payload: dict[str, Any],
    ) -> Path:
        """双写 `.workbuddy/models.json` 与 `.codebuddy/models.json`，并在只读目录留快照。

        注意快照不能含明文真实 provider key；但当 Wire 开启时 `apiKey` 是短期一次性
        `capture_token`（跑完即 revoke）。为安全起见，只读交付快照将 `apiKey` 掩码，
        真实 `models.json` 仅落在 attempt 隔离 HOME 内。
        """
        for dirname in (".workbuddy", ".codebuddy"):
            _write_json_atomic(iso_home / dirname / "models.json", payload)

        sanitized = json.loads(json.dumps(payload))
        for item in sanitized.get("models", []):
            if isinstance(item, dict) and item.get("apiKey"):
                item["apiKey"] = "[REDACTED]"
        snapshot_path = ro_dir / "workbuddy_models.json"
        _write_json_atomic(snapshot_path, sanitized)
        return snapshot_path

    def _write_mcp_config(
        self,
        task: AdapterRunInput,
        ro_dir: Path,
        *,
        sandbox: AttemptSandbox | None = None,
    ) -> Path | None:
        if not task.mcp_servers:
            return None
        servers: dict[str, dict[str, Any]] = {}
        for spec in task.mcp_servers:
            command = spec.command
            args = list(spec.args)
            rewrite = task.wire_injection.mcp_rewrites.get(spec.name)
            if task.wire_injection.enabled and rewrite is not None:
                args = [*rewrite.args_prefix, command, *args]
                command = rewrite.command
            server: dict[str, Any] = {
                "command": command,
                "args": args,
                "env": {
                    "OCTAGON_ATTEMPT_ID": task.attempt_id,
                    "OCTAGON_ENV_TOKEN": task.env_token,
                    "OCTAGON_BASE_URL": (
                        sandbox.translate_url(task.env_base_url)
                        if sandbox is not None
                        else task.env_base_url
                    ),
                },
            }
            if spec.cwd:
                server["cwd"] = spec.cwd
            servers[spec.name] = server
        path = ro_dir / "mcp_config.json"
        _write_json_atomic(path, {"mcpServers": servers})
        return path

    def _render_prompt(self, task: AdapterRunInput) -> str:
        parts = [task.task_prompt]
        context = prompt_context(task.task_context) if task.task_context else {}
        if context:
            parts.append("")
            parts.append("上下文：")
            parts.append(json.dumps(context, ensure_ascii=False, indent=2))
        return "\n".join(parts)

    async def run(
        self,
        task: AdapterRunInput,
        env: Any,
        data_path: Path,
    ) -> AdapterResult:
        data_path = Path(data_path)
        attempt_spec = AttemptSpec(
            attempt_id=task.attempt_id,
            data_path=data_path,
            agent_name=self.agent_name,
            run_id=task.run_id,
            workspace=data_path / "attempts" / task.attempt_id / "skill_workspace",
        )
        async with self.launcher.attempt(attempt_spec) as sandbox:
            return await self._run_inner(task, env, data_path, sandbox)

    async def _run_inner(
        self,
        task: AdapterRunInput,
        env: Any,
        data_path: Path,
        sandbox: AttemptSandbox,
    ) -> AdapterResult:
        attempt_dir = data_path / "attempts" / task.attempt_id
        attempt_dir.mkdir(parents=True, exist_ok=True)
        workspace = attempt_dir / "skill_workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        events_path = attempt_dir / "events.jsonl"
        thinking_path = attempt_dir / "thinking.jsonl"

        cli_path = _resolve_sandbox_or_host_cli(sandbox)
        if not cli_path:
            return AdapterResult(
                attempt_id=task.attempt_id,
                status="cli_not_found",
                error_code="workbuddy_not_in_path",
                error_message=(
                    "workbuddy / codebuddy CLI not found in PATH or WorkBuddy.app"
                ),
            )
        cli_version = _detect_cli_version(cli_path) if sandbox.locus == "host" else None

        model_ref = parse_model_ref(self.model, self.providers)
        iso_home = sandbox.host_home(attempt_dir / ".wb-iso-home")
        (iso_home / ".workbuddy").mkdir(parents=True, exist_ok=True)
        (iso_home / ".codebuddy").mkdir(parents=True, exist_ok=True)

        subprocess_env = {**os.environ}
        subprocess_env["HOME"] = sandbox.path(iso_home)
        subprocess_env["CODEBUDDY_FORCE_LITE_WB_BUNDLE"] = "1"
        subprocess_env["CODEBUDDY_IS_SANDBOX"] = "1"

        server_side_network = "available"
        if sandbox.server_side_tools == "deny":
            _write_server_side_tools_deny(iso_home)
            server_side_network = "disabled"

        target_url: str | None = None
        upstream_api_key: str | None = None
        static_custom_headers: dict[str, str] = {}

        if model_ref.provider is not None:
            provider = self.providers[model_ref.provider]
            target_url = resolve_agent_base_url(
                task.run_id, provider.base_url, task.attempt_id
            )
            upstream_api_key, _used_run_key = resolve_agent_key(
                task.run_id,
                resolve_api_key(provider),
                task.attempt_id,
                provider.base_url,
            )
            if upstream_api_key is None and provider.api_key_env:
                return AdapterResult(
                    attempt_id=task.attempt_id,
                    status="auth_failed",
                    error_code="provider_api_key_missing",
                    error_message=(
                        f"provider {model_ref.provider!r} 缺 API key："
                        f"环境变量 {provider.api_key_env} 未设置，"
                        f"octagon.yaml model_providers.{model_ref.provider}.api_key 也未填"
                    ),
                )
            static_custom_headers = _parse_header_block(provider.custom_headers)

        wi = task.wire_injection
        wire_dynamic_headers: dict[str, str] = {}
        effective_model_api_key: str | None = upstream_api_key
        if wi.enabled:
            subprocess_env.update(wi.process_env)
            if wi.llm_base_url:
                target_url = sandbox.translate_url(wi.llm_base_url)
            if wi.llm_headers:
                wire_dynamic_headers.update(wi.llm_headers)
            if wi.capture_token:
                # 关键设计：capture_token 写入隔离 HOME 的 models.json apiKey，
                # WorkBuddy 发请求时以 `Authorization: Bearer <capture_token>` 送达
                # wire_proxy（_extract_capture_token 原生支持 Bearer 提取，随后
                # http_proxy 剥离入站 Authorization 并注入真实上游/run key）。
                # 这样 capture_token 与真实 API key 均永远不会出现在命令行 argv 上。
                effective_model_api_key = wi.capture_token
                subprocess_env["OCTAGON_WIRE_CAPTURE_TOKEN"] = wi.capture_token

        base_non_secret_headers = _merge_non_secret_headers(
            static_custom_headers, wire_dynamic_headers
        )

        ro_dir = sandbox.host_ro(attempt_dir)
        mcp_config_path = self._write_mcp_config(task, ro_dir, sandbox=sandbox)
        prompt = self._render_prompt(task)
        budget_notice = (
            time_budget_notice(task.timeout_seconds)
            if task.notify_model_of_timeout
            else None
        )

        plan = effective_conversation(task)
        session_required = (
            (not plan.is_legacy) or task.iteration_turn_handler is not None
        )
        wb_session_id = str(uuid.uuid5(_WB_SESSION_NAMESPACE, task.attempt_id))
        if session_required:
            _clear_stale_wb_session(iso_home, wb_session_id)

        def _sync_turn_models_and_headers(turn: Any) -> dict[str, str]:
            per_turn = _merge_non_secret_headers(
                base_non_secret_headers,
                _turn_headers(turn),
            )
            if target_url is not None:
                payload = self._build_models_payload(
                    model_ref=model_ref,
                    target_url=target_url,
                    api_key=effective_model_api_key or "octagon-unbound-key",
                    headers=per_turn or None,
                )
                self._write_models_config(
                    iso_home=iso_home,
                    ro_dir=ro_dir,
                    payload=payload,
                )
            return per_turn

        def _build_cmd(
            turn: Any,
            *,
            is_first: bool,
            request_headers: dict[str, str],
        ) -> list[str]:
            turn_prompt = render_turn_prompt(task, turn, base_prompt=prompt)
            cmd = [
                cli_path,
                "-p",
                turn_prompt,
                "--output-format",
                "stream-json",
                "--verbose",
                "--model",
                model_ref.model,
                "-y",
            ]
            if not session_required:
                pass
            elif is_first:
                cmd += ["--session-id", wb_session_id]
            else:
                cmd += ["--resume", wb_session_id]

            if mcp_config_path is not None:
                cmd += [
                    "--mcp-config",
                    sandbox.path(mcp_config_path),
                    "--strict-mcp-config",
                ]
            else:
                # 无场景 MCP 时同样隔绝工作区或外部的残留 MCP 配置。
                cmd += [
                    "--mcp-config",
                    '{"mcpServers":{}}',
                    "--strict-mcp-config",
                ]

            if sandbox.server_side_tools == "deny":
                cmd += ["--disallowedTools", "WebSearch", "WebFetch"]

            if budget_notice and is_first:
                cmd += ["--append-system-prompt", budget_notice]

            for h_name, h_val in request_headers.items():
                cmd += ["-H", f"{h_name}: {h_val}"]

            return cmd

        events_count = 0
        thinking_count = 0
        tool_call_count = 0
        seen_tool_use_ids: set[str] = set()
        total_usage: dict[str, int | None] = empty_usage()
        estimated_input_tokens = 0
        estimated_output_tokens = 0
        last_event_at: str | None = None
        final_result: dict[str, Any] | None = None
        error_message: str | None = None
        model_used: str | None = None
        reported_session_id: str | None = None
        started_at = datetime.now(timezone.utc)

        deadline = AttemptDeadline(task.timeout_seconds)
        conversation_trace = ConversationTraceWriter(
            attempt_dir / CONVERSATION_FILENAME,
            attempt_id=task.attempt_id,
        )
        current_turn_id: str | None = None
        current_turn_index: int | None = None
        proc: asyncio.subprocess.Process | None = None

        try:
            conversation_trace.conversation_started(
                turn_count=len(plan.turns),
                is_legacy=plan.is_legacy,
                score_turn_id=plan.score_turn.turn_id,
            )

            async def _run_turn(turn: Any, *, is_first: bool) -> None:
                nonlocal proc, events_count, thinking_count, last_event_at
                nonlocal tool_call_count, final_result, reported_session_id
                nonlocal estimated_input_tokens, estimated_output_tokens
                nonlocal model_used, error_message

                turn_base = dict(total_usage)
                final_result = None
                snapshot_usage: dict[str, Any] | None = None

                request_headers = _sync_turn_models_and_headers(turn)
                cmd = _build_cmd(
                    turn,
                    is_first=is_first,
                    request_headers=request_headers,
                )

                async def _consume() -> None:
                    nonlocal events_count, thinking_count, last_event_at
                    nonlocal tool_call_count, final_result, snapshot_usage
                    nonlocal estimated_input_tokens, estimated_output_tokens
                    nonlocal model_used, reported_session_id
                    assert turn_proc.stdout is not None
                    async for raw_line in turn_proc.stdout:
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        # WorkBuddy lite-wb 启动首行会向 stdout 打 `serve 0`，
                        # 属内部引导回显而非协议事件，跳过以免污染 events.jsonl。
                        if _BOOTSTRAP_SERVE_LINE_RE.match(line):
                            continue

                        ts = _now_iso()
                        last_event_at = ts

                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            _append_jsonl(
                                events_path,
                                with_turn_ext(
                                    {"timestamp": ts, "raw_line": line},
                                    current_turn_id,
                                    current_turn_index,
                                ),
                            )
                            events_count += 1
                            continue

                        if not isinstance(data, dict):
                            continue

                        event_sequence = events_count
                        _append_jsonl(
                            events_path,
                            with_turn_ext(
                                {"timestamp": ts, **data},
                                current_turn_id,
                                current_turn_index,
                            ),
                        )
                        events_count += 1
                        est_input, est_output = estimate_tokens_from_event(data)
                        estimated_input_tokens += est_input
                        estimated_output_tokens += est_output

                        sid = data.get("session_id")
                        if isinstance(sid, str) and sid:
                            reported_session_id = sid

                        msg_type = data.get("type")

                        if msg_type == "system" and data.get("subtype") == "init":
                            raw_model = strip_custom_local_prefix(data.get("model"))
                            model_used = raw_model or model_used

                        elif msg_type == "system" and data.get("subtype") == "usage_update":
                            snap = _extract_snapshot_turn_usage(data)
                            if snap is not None:
                                snapshot_usage = snap

                        elif msg_type == "assistant":
                            message = data.get("message")
                            if not isinstance(message, dict):
                                message = {}
                            raw_model = strip_custom_local_prefix(message.get("model"))
                            model_used = raw_model or model_used
                            content = message.get("content")
                            if isinstance(content, list):
                                for block_index, block in enumerate(content):
                                    if not isinstance(block, dict):
                                        continue
                                    if block.get("type") == "tool_use":
                                        tool_id = block.get("id")
                                        dedupe_key = (
                                            f"id:{tool_id}"
                                            if tool_id
                                            else f"event:{event_sequence}:block:{block_index}"
                                        )
                                        if dedupe_key not in seen_tool_use_ids:
                                            seen_tool_use_ids.add(dedupe_key)
                                            tool_call_count += 1
                                    elif block.get("type") == "thinking":
                                        thinking_count += 1
                                        _append_jsonl(
                                            thinking_path,
                                            {
                                                "timestamp": ts,
                                                "sequence": thinking_count,
                                                "content": block.get("thinking", ""),
                                                "type": "thinking",
                                            },
                                        )
                            for field, value in usage_detail(
                                message.get("usage") or {}
                            ).items():
                                if value is None:
                                    continue
                                total_usage[field] = (total_usage.get(field) or 0) + value

                        elif msg_type == "result":
                            final_result = data
                            result_input, result_output = result_usage_tokens(data)
                            if result_input:
                                total_usage["input_tokens"] = (
                                    (turn_base.get("input_tokens") or 0) + result_input
                                )
                            if result_output:
                                total_usage["output_tokens"] = (
                                    (turn_base.get("output_tokens") or 0) + result_output
                                )
                            for field, value in usage_detail(
                                data.get("usage") or {}
                            ).items():
                                if field in ("input_tokens", "output_tokens"):
                                    continue
                                if value is None:
                                    continue
                                total_usage[field] = (
                                    (turn_base.get(field) or 0) + value
                                )

                stderr_task: asyncio.Task[bytes] | None = None
                stderr_bytes = b""
                turn_env = dict(subprocess_env)
                env_keep = {
                    "CODEBUDDY_FORCE_LITE_WB_BUNDLE",
                    "CODEBUDDY_IS_SANDBOX",
                }
                if wi.enabled and wi.process_env:
                    env_keep.update(wi.process_env.keys())

                try:
                    async with sandbox.exec(
                        ExecSpec(
                            argv=cmd,
                            cwd=str(workspace),
                            env=turn_env,
                            turn_id=getattr(turn, "turn_id", None),
                            env_keep=frozenset(env_keep),
                        )
                    ) as proc:
                        turn_proc = proc
                        stderr_task = asyncio.create_task(
                            drain_stream_to_bytes(turn_proc.stderr),
                        )
                        try:
                            await asyncio.wait_for(
                                _consume(),
                                timeout=deadline.remaining(),
                            )
                            await asyncio.wait_for(turn_proc.wait(), timeout=5)
                        except asyncio.TimeoutError:
                            error_message = f"timeout after {task.timeout_seconds}s"
                    stderr_bytes = await finish_stream_drain(stderr_task)
                finally:
                    await cancel_stream_drain(stderr_task)

                # 若 result 未报有效 token 而 usage_update snapshot 有值，用 snapshot 兜底。
                if snapshot_usage is not None and not (
                    total_usage.get("input_tokens") or total_usage.get("output_tokens")
                ):
                    for field, value in usage_detail(snapshot_usage).items():
                        if value is None:
                            continue
                        total_usage[field] = (turn_base.get(field) or 0) + value

                result_err = _extract_result_error(final_result)
                if result_err and not error_message:
                    error_message = result_err

                if stderr_bytes:
                    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
                    if stderr_text:
                        append_stderr_file(
                            attempt_dir / "stderr.txt",
                            stderr_text,
                            turn_index=getattr(turn, "turn_index", current_turn_index),
                        )
                        if (
                            not error_message
                            and turn_proc.returncode
                            and turn_proc.returncode != 0
                        ):
                            error_message = stderr_text[:500]

            completed_all_turns = False
            for index, turn in enumerate(plan.send_message_turns):
                current_turn_id = None if plan.is_legacy else turn.turn_id
                current_turn_index = None if plan.is_legacy else turn.turn_index
                try:
                    deadline.check_before_turn()
                except AttemptBudgetExhausted:
                    error_message = (
                        error_message or f"timeout after {task.timeout_seconds}s"
                    )
                    conversation_trace.turn_failed(
                        turn,
                        producer_session_id=wb_session_id,
                        error_code=ERROR_BUDGET_EXHAUSTED_BETWEEN_TURNS,
                        error_summary=error_message,
                    )
                    break
                conversation_trace.turn_started(
                    turn,
                    producer_session_id=wb_session_id,
                )
                await _run_turn(turn, is_first=(index == 0))
                turn_status = _classify_outcome(
                    proc.returncode if proc is not None else None,
                    final_result,
                    error_message,
                )
                if turn_status != "completed":
                    if not error_message:
                        error_message = (
                            f"turn {turn.turn_id!r} 未正常完成（status={turn_status}）"
                        )
                    conversation_trace.turn_failed(
                        turn,
                        producer_session_id=wb_session_id,
                        error_code=None,
                        error_summary=error_message,
                    )
                    break
                conversation_trace.turn_completed(
                    turn,
                    producer_session_id=wb_session_id,
                )
            else:
                completed_all_turns = True

            handler = task.iteration_turn_handler
            finalized_from_last_successful = False
            dynamic_decision: Any | None = None
            if completed_all_turns and handler is not None:
                with deadline.suspend():
                    dynamic_decision = await handler.on_turn_completed(
                        producer_session_id=wb_session_id,
                    )
                while dynamic_decision.next_prompt is not None:
                    turn_index = int(dynamic_decision.round_index) + 1
                    dynamic_turn = ConversationTurn(
                        turn_id=f"iteration-{turn_index}",
                        turn_index=turn_index,
                        purpose="task",
                        prompt=dynamic_decision.next_prompt,
                    )
                    current_turn_id = dynamic_turn.turn_id
                    current_turn_index = dynamic_turn.turn_index
                    try:
                        deadline.check_before_turn()
                    except AttemptBudgetExhausted:
                        error_message = (
                            error_message or f"timeout after {task.timeout_seconds}s"
                        )
                        conversation_trace.turn_failed(
                            dynamic_turn,
                            producer_session_id=wb_session_id,
                            error_code=ERROR_BUDGET_EXHAUSTED_BETWEEN_TURNS,
                            error_summary=error_message,
                        )
                        break
                    handler.mark_feedback_sending(dynamic_decision)
                    conversation_trace.turn_started(
                        dynamic_turn,
                        producer_session_id=wb_session_id,
                    )
                    handler.mark_feedback_delivered(dynamic_decision)
                    await _run_turn(dynamic_turn, is_first=False)
                    turn_status = _classify_outcome(
                        proc.returncode if proc is not None else None,
                        final_result,
                        error_message,
                    )
                    if turn_status != "completed":
                        if not error_message:
                            error_message = (
                                f"turn {dynamic_turn.turn_id!r} 未正常完成"
                                f"（status={turn_status}）"
                            )
                        conversation_trace.turn_failed(
                            dynamic_turn,
                            producer_session_id=wb_session_id,
                            error_code=None,
                            error_summary=error_message,
                        )
                        finalized_from_last_successful = (
                            handler.finalize_last_successful_submission()
                        )
                        break
                    conversation_trace.turn_completed(
                        dynamic_turn,
                        producer_session_id=wb_session_id,
                    )
                    with deadline.suspend():
                        dynamic_decision = await handler.on_turn_completed(
                            producer_session_id=wb_session_id,
                        )

            if not error_message:
                conversation_trace.conversation_completed()
            else:
                conversation_trace.conversation_failed(
                    error_code=None,
                    error_summary=error_message,
                )

            iteration_refs: dict[str, Any] = {}
            if handler is not None and dynamic_decision is not None:
                iteration_refs["iteration_completed"] = bool(
                    getattr(dynamic_decision, "completed", False)
                    or finalized_from_last_successful
                )
                if finalized_from_last_successful:
                    iteration_refs["iteration_finalized_from_last_successful"] = True
                iteration_refs["iteration_final_round"] = int(
                    getattr(dynamic_decision, "round_index", 0)
                )

        except FileNotFoundError:
            return AdapterResult(
                attempt_id=task.attempt_id,
                status="cli_not_found",
                error_code="workbuddy_exec_failed",
                error_message="failed to execute workbuddy CLI",
            )
        except Exception as exc:
            failure_status = str(getattr(exc, "status", "cli_error"))
            failure_code = str(getattr(exc, "error_code", "unexpected_error"))
            if failure_status == "scoring_failed":
                conversation_trace.conversation_completed()
            else:
                conversation_trace.conversation_failed(
                    error_code=failure_code,
                    error_summary=str(exc),
                )
            close_quietly(conversation_trace)
            return AdapterResult(
                attempt_id=task.attempt_id,
                status=failure_status,
                external_refs={
                    "session_id": reported_session_id
                    or (wb_session_id if session_required else None),
                    "cli_path": cli_path,
                    "cli_version": cli_version,
                    "model_used": model_used or model_ref.model,
                    "iteration_error_status": failure_status,
                    "iteration_error_code": failure_code,
                },
                error_code=failure_code,
                error_message=str(exc),
                events_count=events_count,
                last_event_at=last_event_at,
                thinking_count=thinking_count,
                tool_call_count=tool_call_count,
                token_usage=compact_usage(total_usage),
                duration_ms=int(
                    (datetime.now(timezone.utc) - started_at).total_seconds() * 1000
                ),
                conversation_summary=summarize_conversation(attempt_dir),
            )
        finally:
            close_quietly(conversation_trace)

        duration_ms = int(
            (datetime.now(timezone.utc) - started_at).total_seconds() * 1000
        )
        status = _classify_outcome(
            proc.returncode if proc is not None else None,
            final_result,
            error_message,
        )
        token_usage_estimated = False
        if not (
            total_usage.get("input_tokens") or total_usage.get("output_tokens")
        ) and (estimated_input_tokens or estimated_output_tokens):
            total_usage["input_tokens"] = estimated_input_tokens
            total_usage["output_tokens"] = estimated_output_tokens
            token_usage_estimated = True

        return AdapterResult(
            attempt_id=task.attempt_id,
            status=status,
            external_refs={
                "session_id": (
                    (final_result.get("session_id") if final_result else None)
                    or reported_session_id
                    or (wb_session_id if session_required else None)
                ),
                "cli_path": cli_path,
                "cli_version": cli_version,
                "token_usage_estimated": token_usage_estimated,
                "model_used": model_used or model_ref.model,
                **iteration_refs,
            },
            conversation_summary=summarize_conversation(attempt_dir),
            error_code=None if status == "completed" else (error_message or "cli_error"),
            error_message=error_message,
            events_count=events_count,
            last_event_at=last_event_at,
            thinking_count=thinking_count,
            tool_call_count=tool_call_count,
            token_usage=compact_usage(total_usage),
            duration_ms=duration_ms,
            security_meta=build_security_meta(
                execution_locus=self.capabilities.execution_locus,
                permission_mode="--dangerously-skip-permissions",
                workspace_root=str(workspace.resolve()),
                extra={
                    **sandbox.security_fields(),
                    "server_side_network": server_side_network,
                },
            ),
        )
