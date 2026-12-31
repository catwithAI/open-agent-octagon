"""Local CLI agent adapters (claude / codex / agy / opencode)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable

SUPPORTED_AGENTS: tuple[str, ...] = ("claude", "codex", "agy", "opencode")

_FENCE_RE = re.compile(r"^```(?:json|JSON)?\s*\n?(.*?)\n?```$", re.DOTALL)


def _probe_version(binary: str) -> str:
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=4,
        )
    except Exception:
        return ""
    out = (proc.stdout or proc.stderr or "").strip()
    if not out:
        return ""
    first = out.splitlines()[0].strip()
    return first[:120]


def detect_local_agents() -> list[dict[str, Any]]:
    """Detect locally installed supported agent CLIs and their versions."""
    found: list[dict[str, Any]] = []
    for name in SUPPORTED_AGENTS:
        path = shutil.which(name)
        if not path:
            continue
        found.append(
            {
                "name": name,
                "path": path,
                "version": _probe_version(path),
                "available": True,
            }
        )
    return found


def detect_playwright() -> bool:
    """Return True when Python Playwright can be imported."""
    try:
        import playwright  # noqa: F401

        return True
    except Exception:
        return False


def build_agent_command(
    agent_name: str,
    prompt: str,
    *,
    model: str = "",
    images: Iterable[str | Path] | None = None,
    add_dir: str | Path | None = None,
) -> list[str]:
    """Build the non-interactive CLI argv for a supported local agent."""
    name = (agent_name or "").strip().lower()
    imgs = [str(i) for i in (images or [])]
    if name == "claude":
        cmd = ["claude", "-p", prompt, "--output-format", "json"]
        if model:
            cmd += ["--model", model]
        if add_dir:
            cmd += ["--add-dir", str(add_dir)]
        return cmd
    if name == "codex":
        cmd = ["codex", "exec", prompt]
        if model:
            cmd += ["--model", model]
        for img in imgs:
            cmd += ["-i", img]
        return cmd
    if name == "agy":
        cmd = ["agy", "-p", prompt, "--output-format", "json", "--mode", "auto"]
        if model:
            cmd += ["--model", model]
        if add_dir:
            cmd += ["--add-dir", str(add_dir)]
        return cmd
    if name == "opencode":
        cmd = ["opencode", "run", "--auto", "--archived"]
        if model:
            cmd += ["-m", model]
        for img in imgs:
            cmd += ["-f", img]
        cmd.append(prompt)
        return cmd
    raise ValueError(f"unsupported agent: {agent_name}")


def _strip_code_fences(text: str) -> str:
    s = (text or "").strip()
    m = _FENCE_RE.match(s)
    if m:
        return m.group(1).strip()
    # Handle preamble text before a fenced block.
    fenced = re.search(r"```(?:json|JSON)?\s*\n?(.*?)\n?```", s, re.DOTALL)
    if fenced:
        return fenced.group(1).strip()
    return s


def _try_parse_dict(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    s = _strip_code_fences(raw)
    if not s:
        return None
    try:
        parsed = json.loads(s)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed

    # Find the first balanced JSON object embedded in surrounding prose.
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        pos = s.find("{", idx)
        if pos < 0:
            break
        try:
            obj, end = decoder.raw_decode(s, pos)
        except ValueError:
            idx = pos + 1
            continue
        if isinstance(obj, dict):
            return obj
        idx = max(end, pos + 1)
    return None


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw CLI output, unwrapping result envelopes and fences."""
    if isinstance(raw_text, dict):
        obj: dict[str, Any] | None = raw_text
    else:
        obj = _try_parse_dict(str(raw_text or ""))
    if obj is None:
        raise ValueError("CLI output did not contain a valid JSON object")

    # Unwrap common CLI envelopes:
    # - claude: {"type":"result","result":"```json ...```"}
    # - agy:    {"conversation_id":"...","status":"SUCCESS","response":"{...}"}
    # - generic: {"output": "..."} / {"content": "..."}
    depth = 0
    current: dict[str, Any] = obj
    envelope_keys = ("result", "response", "output", "content")
    while depth < 4:
        unwrapped = False
        for key in envelope_keys:
            if key not in current:
                continue
            val = current.get(key)
            if isinstance(val, dict):
                current = val
                depth += 1
                unwrapped = True
                break
            if isinstance(val, str) and val.strip():
                inner = _try_parse_dict(val)
                if inner is not None:
                    current = inner
                    depth += 1
                    unwrapped = True
                    break
                if len(current) <= 6 and key in ("result", "response"):
                    raise ValueError(f"CLI {key} field did not contain a JSON object")
        if not unwrapped:
            break
    return current


def _run_default(cmd: list[str], timeout: int) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        exe = cmd[0] if cmd else "agent"
        raise RuntimeError(f"agent command '{exe}' timed out after {timeout}s") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:500]
        raise RuntimeError(f"agent command failed (exit {proc.returncode}): {err}")
    return proc.stdout or ""


def invoke_agent_json(
    agent_name: str,
    prompt: str,
    *,
    model: str = "",
    images: Iterable[str | Path] | None = None,
    add_dir: str | Path | None = None,
    timeout: int = 180,
    runner_fn: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any]:
    """Invoke a local agent CLI and parse its JSON object response.

    ``runner_fn`` is injectable for tests: it receives the argv list and may return
    a string/bytes, a dict, or an object with ``stdout``/``returncode`` attributes.
    """
    cmd = build_agent_command(
        agent_name,
        prompt,
        model=model,
        images=images,
        add_dir=add_dir,
    )
    if runner_fn is not None:
        result = runner_fn(cmd)
    else:
        result = _run_default(cmd, timeout)

    if isinstance(result, dict):
        return extract_json_object(result)
    if isinstance(result, (bytes, bytearray)):
        return extract_json_object(bytes(result).decode("utf-8", errors="replace"))
    if isinstance(result, str):
        return extract_json_object(result)
    if hasattr(result, "stdout"):
        rc = getattr(result, "returncode", 0)
        if rc not in (0, None):
            err = getattr(result, "stderr", "") or ""
            raise RuntimeError(f"agent command failed (exit {rc}): {str(err)[:500]}")
        out = getattr(result, "stdout", "") or ""
        if isinstance(out, (bytes, bytearray)):
            out = bytes(out).decode("utf-8", errors="replace")
        return extract_json_object(str(out))
    raise TypeError(f"unsupported runner_fn result: {type(result)!r}")
