"""Towery-style installer script renderer and portable runner bundle builder."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

_RUNNER_CLI_SOURCE = '''#!/usr/bin/env python3
"""Standalone entrypoint for the portable Octagon App Audit Layer 2 runner."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from local_runner import adapters  # noqa: E402
from local_runner import daemon  # noqa: E402


def _mask(token: str) -> str:
    raw = (token or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}...{raw[-4:]}"


def _print_local_env() -> None:
    agents = adapters.detect_local_agents()
    if agents:
        print("已检测到本机 Agent CLI：")
        for a in agents:
            ver = f" ({a.get('version')})" if a.get("version") else ""
            print(f"  - {a.get('name')}: {a.get('path')}{ver}")
    else:
        print("未检测到 claude / codex / agy / opencode，请先安装并登录至少一个 Agent CLI。")
    pw = adapters.detect_playwright()
    print(f"Playwright：{'已安装' if pw else '未安装（请 pip install playwright && playwright install chromium）'}")
    print("请确保本机网络可访问 Hub 与被测制品地址")


def cmd_enroll(args: argparse.Namespace) -> int:
    code = args.code or os.environ.get("AUDIT_ENROLL_CODE", "")
    if not code:
        print("缺少配对码（--code 或 AUDIT_ENROLL_CODE）", file=sys.stderr)
        return 2
    try:
        cfg = daemon.enroll_machine(
            args.hub_url,
            code,
            args.home_dir,
            name=args.name,
        )
    except Exception as exc:
        print(f"接入失败：{exc}", file=sys.stderr)
        return 1
    print(f"节点接入成功：{cfg.get('name')} ({cfg.get('runner_id')})")
    print(f"配置已写入：{daemon.machine_config_path(args.home_dir)}")
    _print_local_env()
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    try:
        return daemon.run_daemon_loop(
            home_dir=args.home_dir,
            poll_interval=args.poll_interval,
            heartbeat_interval=args.heartbeat_interval,
        )
    except Exception as exc:
        print(f"Runner 启动失败：{exc}", file=sys.stderr)
        return 1


def cmd_status(args: argparse.Namespace) -> int:
    cfg = daemon.load_machine_config(args.home_dir)
    if not cfg:
        print("本机尚未接入 Hub，请先执行 enroll。")
        return 1
    print(f"Hub：{cfg.get('hub_url')}")
    print(f"Runner：{cfg.get('name')} ({cfg.get('runner_id')})")
    print(f"Token：{_mask(str(cfg.get('machine_token') or ''))}")
    print(f"配置文件：{daemon.machine_config_path(args.home_dir)}")
    _print_local_env()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runner_cli.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_enroll = sub.add_parser("enroll")
    p_enroll.add_argument("--hub-url", required=True)
    p_enroll.add_argument("--code", default="")
    p_enroll.add_argument("--name", default="")
    p_enroll.add_argument("--home-dir", default=None)
    p_enroll.set_defaults(func=cmd_enroll)

    p_start = sub.add_parser("start")
    p_start.add_argument("--home-dir", default=None)
    p_start.add_argument("--poll-interval", type=float, default=3.0)
    p_start.add_argument("--heartbeat-interval", type=float, default=15.0)
    p_start.set_defaults(func=cmd_start)

    p_status = sub.add_parser("status")
    p_status.add_argument("--home-dir", default=None)
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _sh_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def render_install_runner_script(hub_url: str) -> str:
    """Render a POSIX sh one-liner installer fully wrapped in a single function."""
    hub = (hub_url or "").strip().rstrip("/")
    hub_q = _sh_quote(hub)
    return f"""#!/bin/sh
# Octagon App Audit Layer 2 runner installer.
# The entire script is a single function so a truncated curl download never executes partial code.

app_audit_runner_install() {{
  set -eu

  HUB_URL={hub_q}
  INSTALL_DIR="$HOME/.octagon-app-audit"
  TMP_DIR=""

  cleanup() {{
    if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
      rm -rf "$TMP_DIR"
    fi
  }}
  trap 'cleanup' 0 1 2 15

  log() {{
    printf '%s\\n' "$*"
  }}

  fail() {{
    printf '错误：%s\\n' "$*" >&2
    return 1
  }}

  # 1. OS / arch validation
  OS_NAME="$(uname -s 2>/dev/null || true)"
  ARCH_NAME="$(uname -m 2>/dev/null || true)"
  case "$OS_NAME:$ARCH_NAME" in
    Darwin:arm64|Darwin:x86_64) ;;
    Linux:x86_64|Linux:aarch64) ;;
    *)
      fail "不支持的系统/架构：${{OS_NAME}} / ${{ARCH_NAME}}（仅支持 macOS arm64/x86_64 与 Linux x86_64/aarch64）"
      return 1
      ;;
  esac

  # 2. Refuse root unless explicitly allowed (claude CLI refuses to run as root)
  if [ "$(id -u 2>/dev/null || echo 1)" = "0" ]; then
    if [ "${{AUDIT_ALLOW_ROOT:-0}}" != "1" ]; then
      fail "检测到正在使用 root 运行。claude 拒绝在 root 下运行，请切换到普通用户，或在确认后设置 AUDIT_ALLOW_ROOT=1 重试。"
      return 1
    fi
    log "警告：正在以 root 运行（AUDIT_ALLOW_ROOT=1），部分 Agent CLI 可能无法工作。"
  fi

  # 3. Required tools
  if ! command -v curl >/dev/null 2>&1; then
    fail "缺少 curl，请先安装 curl"
    return 1
  fi
  if ! command -v tar >/dev/null 2>&1; then
    fail "缺少 tar，请先安装 tar"
    return 1
  fi
  if ! command -v python3 >/dev/null 2>&1 && ! command -v uv >/dev/null 2>&1; then
    fail "缺少 python3 或 uv，请先安装 Python 3.11+ 或 uv"
    return 1
  fi

  # 4. Enroll code is required on a fresh machine (never echo the code value)
  if [ ! -f "$INSTALL_DIR/machine.json" ]; then
    if [ -z "${{AUDIT_ENROLL_CODE:-}}" ]; then
      fail "缺少 AUDIT_ENROLL_CODE：请从 app-audit 控制台「执行节点」页复制完整接入命令"
      return 1
    fi
  fi

  # 5. Download and safely unpack the portable runner bundle
  TMP_DIR="$(mktemp -d "${{TMPDIR:-/tmp}}/app-audit-runner.XXXXXX")"
  BUNDLE="$TMP_DIR/bundle.tar.gz"
  log "正在从 Hub 下载 Runner 运行包：$HUB_URL"
  if ! curl -fsSL "$HUB_URL/api/runners/bundle.tar.gz" -o "$BUNDLE"; then
    fail "下载 Runner 运行包失败，请检查 Hub 地址与网络连通性"
    return 1
  fi

  if tar -tzf "$BUNDLE" | grep -Eq '(^/|\\.\\.)'; then
    fail "运行包校验失败：包含不安全的绝对路径或父目录引用"
    return 1
  fi
  if tar -tvzf "$BUNDLE" | grep -q '^l'; then
    fail "运行包校验失败：包含符号链接"
    return 1
  fi

  mkdir -p "$INSTALL_DIR"
  if ! tar -xzf "$BUNDLE" -C "$INSTALL_DIR"; then
    fail "解压 Runner 运行包失败"
    return 1
  fi
  chmod 700 "$INSTALL_DIR" 2>/dev/null || true

  run_py() {{
    if command -v python3 >/dev/null 2>&1; then
      (cd "$INSTALL_DIR" && python3 "$@")
    else
      (cd "$INSTALL_DIR" && uv run python "$@")
    fi
  }}

  # 6. Enroll this machine (machine.json written with 0600 permissions)
  if [ -f "$INSTALL_DIR/machine.json" ]; then
    log "检测到已接入配置，跳过配对（保留现有 machine.json）。"
  else
    log "正在配对并注册本机执行节点..."
    if ! run_py runner_cli.py enroll --hub-url "$HUB_URL" --home-dir "$INSTALL_DIR"; then
      fail "节点配对失败，请确认配对码未过期且未被使用"
      return 1
    fi
  fi

  # 7. Print detected local agents / Playwright status / network reminder
  log "本机 Agent CLI 探测结果："
  for AGENT_BIN in claude codex agy opencode; do
    if command -v "$AGENT_BIN" >/dev/null 2>&1; then
      log "  - $AGENT_BIN: $(command -v "$AGENT_BIN")"
    else
      log "  - $AGENT_BIN: 未安装"
    fi
  done
  run_py runner_cli.py status --home-dir "$INSTALL_DIR" || true
  log "请确保本机网络可访问 Hub 与被测制品地址"

  # 8. Write start-runner.sh & stop-runner.sh
  cat > "$INSTALL_DIR/start-runner.sh" <<'START_RUNNER_EOF'
#!/bin/sh
set -eu
cd "$HOME/.octagon-app-audit"
if command -v python3 >/dev/null 2>&1 && python3 -c "import httpx" >/dev/null 2>&1; then
  exec python3 -u runner_cli.py start --home-dir "$HOME/.octagon-app-audit"
elif command -v uv >/dev/null 2>&1; then
  exec uv run --with httpx --with playwright python -u runner_cli.py start --home-dir "$HOME/.octagon-app-audit"
else
  exec python3 -u runner_cli.py start --home-dir "$HOME/.octagon-app-audit"
fi
START_RUNNER_EOF
  chmod 700 "$INSTALL_DIR/start-runner.sh" 2>/dev/null || true

  cat > "$INSTALL_DIR/stop-runner.sh" <<'STOP_RUNNER_EOF'
#!/bin/sh
set -eu
PID_FILE="$HOME/.octagon-app-audit/runner.pid"
if [ -f "$PID_FILE" ]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    kill "$OLD_PID" 2>/dev/null || true
    printf '已停止 Runner 进程 (PID=%s)\n' "$OLD_PID"
  fi
  rm -f "$PID_FILE"
fi
STOP_RUNNER_EOF
  chmod 700 "$INSTALL_DIR/stop-runner.sh" 2>/dev/null || true

  # 9. Automatically start the background daemon (like Towery) unless AUDIT_NO_START=1
  if [ "${{AUDIT_NO_START:-0}}" != "1" ]; then
    sh "$INSTALL_DIR/stop-runner.sh" >/dev/null 2>&1 || true
    nohup sh "$INSTALL_DIR/start-runner.sh" > "$INSTALL_DIR/runner.log" 2>&1 < /dev/null &
    NEW_PID=$!
    printf '%s\n' "$NEW_PID" > "$INSTALL_DIR/runner.pid"
    log "安装完成，Runner 守护进程已在后台启动（PID=$NEW_PID）！"
    log "  查看日志：tail -f $INSTALL_DIR/runner.log"
    log "  停止节点：sh $INSTALL_DIR/stop-runner.sh"
  else
    log "安装完成（AUDIT_NO_START=1 未自动启动）。手动启动："
    log "  sh $INSTALL_DIR/start-runner.sh"
  fi
  return 0
}}

app_audit_runner_install
"""


def build_runner_bundle_tar_gz() -> bytes:
    """Pack app_audit/local_runner/*.py + top-level runner_cli.py into a .tar.gz archive."""
    base_dir = Path(__file__).resolve().parent
    runner_dir = base_dir / "local_runner"
    if not runner_dir.is_dir():
        raise ValueError("local_runner package directory is missing")

    members: list[tuple[str, bytes]] = []
    for py_file in sorted(runner_dir.glob("*.py")):
        if py_file.is_symlink():
            raise ValueError(f"refusing symlink in runner bundle: {py_file.name}")
        if "__pycache__" in py_file.parts:
            continue
        resolved = py_file.resolve()
        try:
            resolved.relative_to(runner_dir.resolve())
        except ValueError as exc:
            raise ValueError(f"runner file escapes package dir: {py_file.name}") from exc
        if not py_file.is_file():
            continue
        members.append((f"local_runner/{py_file.name}", py_file.read_bytes()))
    members.append(("runner_cli.py", _RUNNER_CLI_SOURCE.encode("utf-8")))

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for arcname, content in members:
            if arcname.startswith("/") or ".." in Path(arcname).parts or "__pycache__" in arcname:
                raise ValueError(f"unsafe bundle member: {arcname}")
            info = tarfile.TarInfo(name=arcname)
            info.size = len(content)
            info.mode = 0o755 if arcname == "runner_cli.py" else 0o644
            info.type = tarfile.REGTYPE
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()
