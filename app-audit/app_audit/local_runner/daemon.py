"""Portable outbound-only Layer 2 runner daemon (enroll, heartbeat, poll, execute, upload)."""

from __future__ import annotations

import base64
import json
import os
import platform
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .adapters import detect_local_agents, detect_playwright
from .worker import execute_layer2_job_locally

_STATE_DIR_NAME = ".octagon-app-audit"


def state_dir(home_dir: str | Path | None = None) -> Path:
    base = Path(home_dir) if home_dir is not None else Path.home()
    if base.name == _STATE_DIR_NAME:
        return base
    return base / _STATE_DIR_NAME


def machine_config_path(home_dir: str | Path | None = None) -> Path:
    return state_dir(home_dir) / "machine.json"


def load_machine_config(home_dir: str | Path | None = None) -> dict[str, Any] | None:
    path = machine_config_path(home_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def save_machine_config(
    home_dir: str | Path | None, config: dict[str, Any]
) -> Path:
    directory = state_dir(home_dir)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = directory / "machine.json"
    path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _request(
    method: str,
    base_url: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    client: Any = None,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    req_headers = dict(headers or {})
    if body is not None:
        req_headers.setdefault("Content-Type", "application/json")
    if client is not None:
        if method.upper() == "GET":
            resp = client.get(url, headers=req_headers)
        else:
            resp = client.post(url, headers=req_headers, json=body)
        status = int(getattr(resp, "status_code", 200))
        try:
            data = resp.json()
        except Exception:
            data = None
        return status, data

    data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    try:
        with urlopen(request, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(getattr(resp, "status", 200))
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw
        return int(exc.code), payload
    except URLError as exc:
        raise RuntimeError(f"无法连接 Hub：{exc}") from exc
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw
    return status, payload


def enroll_machine(
    hub_url: str,
    enroll_code: str,
    home_dir: str | Path,
    name: str = "",
) -> dict[str, Any]:
    """Enroll this machine with the Hub using a one-time code and persist machine.json."""
    base = (hub_url or "").strip().rstrip("/")
    code = (enroll_code or "").strip()
    if not base:
        raise ValueError("hub_url is required")
    if not code:
        raise ValueError("enroll_code is required")
    agents = detect_local_agents()
    payload = {
        "enroll_code": code,
        "name": (name or "").strip() or socket.gethostname(),
        "hostname": socket.gethostname(),
        "os": platform.system(),
        "arch": platform.machine(),
        "agents": agents,
        "has_playwright": detect_playwright(),
        "max_concurrency": 3,
    }
    status, data = _request("POST", base, "/api/runners/enroll", body=payload)
    if status >= 400 or not isinstance(data, dict):
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("detail") or data.get("error") or "")
        elif data:
            detail = str(data)
        raise ValueError(f"节点接入失败（HTTP {status}）：{detail or '请检查配对码是否已过期或已使用'}")
    runner = data.get("runner") or {}
    token = str(data.get("machine_token") or "")
    if not token or not runner.get("runner_id"):
        raise ValueError("Hub 响应缺少 runner_id 或 machine_token")
    config = {
        "hub_url": base,
        "runner_id": str(runner["runner_id"]),
        "machine_token": token,
        "name": str(runner.get("name") or payload["name"]),
    }
    save_machine_config(home_dir, config)
    return config


def run_daemon_once(
    config: dict[str, Any],
    home_dir: str | Path,
    client: Any = None,
) -> bool:
    """Heartbeat, poll for one Layer 2 job, execute it, and upload results. Returns True if a job ran."""
    base = str(config.get("hub_url") or "").strip().rstrip("/")
    token = str(config.get("machine_token") or "").strip()
    if not base or not token:
        return False
    headers = {"Authorization": f"Bearer {token}"}

    # Heartbeat (refresh capabilities and online timestamp)
    try:
        hb_status, _ = _request(
            "POST",
            base,
            "/api/runners/heartbeat",
            headers=headers,
            body={
                "agents": detect_local_agents(),
                "has_playwright": detect_playwright(),
            },
            client=client,
        )
    except Exception:
        return False
    if hb_status >= 400:
        return False

    # Poll & atomically claim
    try:
        poll_status, poll_data = _request(
            "POST",
            base,
            "/api/runners/poll",
            headers=headers,
            body={},
            client=client,
        )
    except Exception:
        return False
    if poll_status >= 400 or not isinstance(poll_data, dict):
        return False
    claimed = poll_data.get("job")
    if not claimed:
        return False
    if isinstance(claimed, dict) and isinstance(claimed.get("job"), dict):
        payload = claimed
    elif isinstance(claimed, dict):
        payload = {"job": claimed, "target": {}, "layer1_summary": {}}
    else:
        return False
    job_dict = payload.get("job") or {}
    job_id = str(job_dict.get("job_id") or "")
    audit_id = str(job_dict.get("audit_id") or "")
    if not job_id:
        return False

    screens_dir = state_dir(home_dir) / "work" / job_id / "screens"
    screens_dir.mkdir(parents=True, exist_ok=True)

    def progress_cb(event: dict[str, Any]) -> None:
        body: dict[str, Any] = {}
        if event.get("phase"):
            body["phase"] = event["phase"]
        if event.get("missions") is not None:
            body["missions"] = event["missions"]
        if event.get("log_entry") is not None:
            body["log_entry"] = event["log_entry"]
        if event.get("error") is not None:
            body["error"] = event["error"]
        if not body:
            return
        try:
            _request(
                "POST",
                base,
                f"/api/layer2/jobs/{job_id}/progress",
                headers=headers,
                body=body,
                client=client,
            )
        except Exception:
            pass

    stop_hb = threading.Event()
    hb_thread: threading.Thread | None = None
    if client is None:
        def _keep_heartbeat_alive() -> None:
            while not stop_hb.wait(20.0):
                try:
                    _request(
                        "POST",
                        base,
                        "/api/runners/heartbeat",
                        headers=headers,
                        body={"active_jobs": 1},
                        timeout=10.0,
                    )
                except Exception:
                    pass

        hb_thread = threading.Thread(target=_keep_heartbeat_alive, daemon=True)
        hb_thread.start()

    try:
        result = execute_layer2_job_locally(
            payload,
            screens_dir,
            progress_cb=progress_cb,
        )
    finally:
        stop_hb.set()
        if hb_thread is not None:
            hb_thread.join(timeout=1.0)

    # Upload generated screenshots
    uploaded: set[str] = set()
    for png in sorted(screens_dir.glob("*.png")):
        if not png.is_file() or png.name in uploaded:
            continue
        try:
            content = base64.b64encode(png.read_bytes()).decode("ascii")
            upload_status, _ = _request(
                "POST",
                base,
                f"/api/layer2/jobs/{job_id}/screens",
                headers=headers,
                body={"filename": png.name, "content_base64": content},
                client=client,
            )
            if upload_status < 400:
                uploaded.add(png.name)
        except Exception:
            continue

    if result.get("status") != "ok":
        error_msg = str(result.get("error") or "Layer 2 执行失败")
        try:
            _request(
                "POST",
                base,
                f"/api/layer2/jobs/{job_id}/progress",
                headers=headers,
                body={
                    "phase": "failed",
                    "missions": result.get("missions") or [],
                    "error": error_msg,
                    "log_entry": {"phase": "failed", "level": "error", "message": error_msg},
                },
                client=client,
            )
        except Exception:
            pass
        return True

    summary_detail = (
        f"Layer 2 深度试跑完成：{len(result.get('mission_results') or [])} 张任务卡，"
        f"确认 {len(result.get('findings') or [])} 项缺陷"
    )
    try:
        complete_status, _ = _request(
            "POST",
            base,
            f"/api/layer2/jobs/{job_id}/complete",
            headers=headers,
            body={
                "findings": result.get("findings") or [],
                "missions": result.get("missions") or [],
                "summary_detail": summary_detail,
            },
            client=client,
        )
        if complete_status >= 400:
            progress_cb(
                {
                    "phase": "failed",
                    "error": f"提交终审结果失败（HTTP {complete_status}）",
                }
            )
    except Exception:
        try:
            progress_cb({"phase": "failed", "error": "提交终审结果失败：网络错误"})
        except Exception:
            pass
    return True


def run_daemon_loop(
    home_dir: str | Path | None = None,
    poll_interval: float = 3.0,
    heartbeat_interval: float = 15.0,
) -> int:
    """Run the outbound-only daemon loop until interrupted."""
    config = load_machine_config(home_dir)
    if not config:
        raise RuntimeError(
            "本机尚未接入 Hub：请先运行 app-audit runner enroll --hub-url ... --code ..."
        )
    poll_sleep = max(0.2, float(poll_interval))
    heartbeat_note = max(1.0, float(heartbeat_interval))
    last_heartbeat = 0.0
    try:
        while True:
            now = time.monotonic()
            try:
                # run_daemon_once always sends a heartbeat; keep the interval hint meaningful
                # for callers that configure a very low poll interval.
                ran = run_daemon_once(config, home_dir)
                last_heartbeat = now
                if ran:
                    continue
            except Exception as exc:  # pragma: no cover - defensive runtime logging
                print(f"[app-audit runner] {exc}", file=sys.stderr)
            if now - last_heartbeat >= heartbeat_note:
                last_heartbeat = now
            time.sleep(poll_sleep)
    except KeyboardInterrupt:
        return 0
