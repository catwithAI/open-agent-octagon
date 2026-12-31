"""Pre-dispatch read-only preflight checks for runs.

Validates environment availability, task existence, agent/sandbox readiness,
disk headroom, caller upload path allowlist, required modalities, and cost
budget cap without writing to the database, creating runs, or starting
containers.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .disk_guard import DISK_EXHAUSTED_CODE, check_free_disk
from .process.sandbox_preflight import (
    ERROR_SANDBOX_AGENT_MISSING,
    ERROR_SANDBOX_UNAVAILABLE,
    SANDBOX_AGENTS,
)
from .run_dispatch import KNOWN_AGENTS

_SANDBOX_AGENT_SET = frozenset(SANDBOX_AGENTS)
_KNOWN_AGENT_SET = frozenset(KNOWN_AGENTS)
_LOCAL_CLI_EXECUTABLES: dict[str, str] = {
    "claude-code": "claude",
    "codex": "codex",
    "kimi-code": "kimi",
    "opencode": "opencode",
    "mimo-code": "mimo",
}


class PreflightRequest(BaseModel):
    env_name: str
    task_id: str | None = None
    agents: list[str] = Field(default_factory=list)
    model: str | None = None
    agent_models: dict[str, str] | None = None
    compare_mode: str = "multi-agent"
    context: dict[str, Any] | None = None
    budget_limit_usd: float | None = Field(default=None, gt=0)


def _make_check(
    name: str,
    status: str,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "code": code,
        "message": message,
        "details": details or {},
    }


def _check_env_available(req: PreflightRequest, envs: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    env = envs.get(req.env_name)
    if env is None:
        return (
            _make_check(
                "env_available",
                "blocking",
                "env_not_found",
                f"Environment not found: {req.env_name}",
                {"env_name": req.env_name},
            ),
            None,
        )
    load_error = getattr(env, "load_error", None)
    if load_error is not None:
        return (
            _make_check(
                "env_available",
                "blocking",
                "env_load_error",
                f"Environment unavailable ({req.env_name}): {load_error}",
                {"env_name": req.env_name, "load_error": str(load_error)},
            ),
            env,
        )
    prereq_warnings = list(getattr(env, "prerequisite_warnings", None) or [])
    if prereq_warnings:
        return (
            _make_check(
                "env_available",
                "warning",
                "env_prerequisite_warnings",
                "; ".join(prereq_warnings),
                {"env_name": req.env_name, "warnings": prereq_warnings},
            ),
            env,
        )
    return (
        _make_check(
            "env_available",
            "ok",
            "ok",
            f"Environment {req.env_name!r} is available",
            {"env_name": req.env_name},
        ),
        env,
    )


def _check_task_valid(req: PreflightRequest, env: Any) -> dict[str, Any]:
    if not req.task_id:
        return _make_check(
            "task_valid",
            "ok",
            "adhoc_or_unspecified",
            "No preset task_id specified",
            {"task_id": req.task_id},
        )
    if env is None:
        return _make_check(
            "task_valid",
            "ok",
            "skipped_missing_env",
            "Skipped task check because environment is missing",
            {"env_name": req.env_name, "task_id": req.task_id},
        )
    tasks_by_id = getattr(env, "tasks_by_id", {}) or {}
    if req.task_id not in tasks_by_id:
        return _make_check(
            "task_valid",
            "blocking",
            "task_not_found",
            f"Task {req.task_id!r} not found in environment {req.env_name!r}",
            {"env_name": req.env_name, "task_id": req.task_id},
        )
    return _make_check(
        "task_valid",
        "ok",
        "ok",
        f"Task {req.task_id!r} exists in environment {req.env_name!r}",
        {"env_name": req.env_name, "task_id": req.task_id},
    )


def _check_agents_and_sandbox(
    req: PreflightRequest,
    *,
    settings: Any,
    sandbox_status: Any,
) -> dict[str, Any]:
    if not req.agents:
        return _make_check(
            "agents_and_sandbox",
            "blocking",
            "agents_empty",
            "At least one agent must be specified",
            {"agents": []},
        )

    sandbox_cfg = getattr(settings, "sandbox", None)
    sandbox_enabled = bool(getattr(sandbox_cfg, "enabled", False))
    blade_cfg = getattr(settings, "blade", None)

    blocking_issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    agent_details: dict[str, dict[str, Any]] = {}

    for agent in req.agents:
        if agent not in _KNOWN_AGENT_SET:
            issue = {
                "agent": agent,
                "code": "unknown_agent",
                "message": f"Unknown agent: {agent!r}",
            }
            blocking_issues.append(issue)
            agent_details[agent] = {"status": "blocking", "code": "unknown_agent"}
            continue

        if agent == "fake":
            agent_details[agent] = {"status": "ok", "locus": "host"}
            continue

        if agent == "blade-agent":
            api_key = getattr(blade_cfg, "api_key", None)
            transport = getattr(blade_cfg, "transport", "cli")
            cli_path = getattr(blade_cfg, "cli_path", None) or shutil.which("blade")
            if not api_key:
                issue = {
                    "agent": agent,
                    "code": "blade_api_key_missing",
                    "message": "blade.api_key not set (BLADE_API_KEY)",
                }
                blocking_issues.append(issue)
                agent_details[agent] = {
                    "status": "blocking",
                    "code": "blade_api_key_missing",
                    "locus": "host",
                }
            elif transport == "cli" and not cli_path:
                warn = {
                    "agent": agent,
                    "code": "blade_cli_not_found",
                    "message": "blade CLI not found in PATH (blade.transport=cli)",
                }
                warnings.append(warn)
                agent_details[agent] = {
                    "status": "warning",
                    "code": "blade_cli_not_found",
                    "locus": "host",
                }
            else:
                agent_details[agent] = {
                    "status": "ok",
                    "locus": "host",
                    "cli_path": cli_path,
                }
            continue

        if agent in _SANDBOX_AGENT_SET or agent == "workbuddy":
            if sandbox_enabled:
                image = getattr(sandbox_status, "image", None) if sandbox_status is not None else None
                image_agents = tuple(getattr(image, "agents", ()) or ()) if image is not None else ()
                if sandbox_status is None:
                    issue = {
                        "agent": agent,
                        "code": ERROR_SANDBOX_UNAVAILABLE,
                        "message": f"Sandbox is enabled but sandbox_status is unavailable for {agent!r}",
                    }
                    blocking_issues.append(issue)
                    agent_details[agent] = {
                        "status": "blocking",
                        "code": ERROR_SANDBOX_UNAVAILABLE,
                        "locus": "docker-sandbox",
                    }
                elif not getattr(sandbox_status, "ok", False) or image is None:
                    code = getattr(sandbox_status, "error_code", None) or ERROR_SANDBOX_UNAVAILABLE
                    msg = getattr(sandbox_status, "error_message", None) or "Docker sandbox is unavailable"
                    issue = {
                        "agent": agent,
                        "code": code,
                        "message": f"{agent}: {msg}",
                    }
                    blocking_issues.append(issue)
                    agent_details[agent] = {
                        "status": "blocking",
                        "code": code,
                        "locus": "docker-sandbox",
                    }
                elif agent not in image_agents:
                    issue = {
                        "agent": agent,
                        "code": ERROR_SANDBOX_AGENT_MISSING,
                        "message": f"Sandbox image {getattr(image, 'reference', '')!r} does not include agent {agent!r}",
                    }
                    blocking_issues.append(issue)
                    agent_details[agent] = {
                        "status": "blocking",
                        "code": ERROR_SANDBOX_AGENT_MISSING,
                        "locus": "docker-sandbox",
                    }
                else:
                    agent_details[agent] = {
                        "status": "ok",
                        "locus": "docker-sandbox",
                    }
            else:
                if agent == "dsh":
                    from .adapters.dsh_events import module_available

                    available = module_available("deepseek_harness")
                    if not available:
                        warn = {
                            "agent": agent,
                            "code": "agent_cli_not_found",
                            "message": "deepseek-harness-sdk is not installed on host",
                        }
                        warnings.append(warn)
                        agent_details[agent] = {
                            "status": "warning",
                            "code": "agent_cli_not_found",
                            "locus": "host",
                        }
                    else:
                        agent_details[agent] = {"status": "ok", "locus": "host"}
                elif agent == "workbuddy":
                    from .adapters.workbuddy import resolve_host_workbuddy_cli

                    found = resolve_host_workbuddy_cli(which=shutil.which)
                    if not found:
                        warn = {
                            "agent": agent,
                            "code": "agent_cli_not_found",
                            "message": "workbuddy / codebuddy CLI not found in PATH or WorkBuddy.app",
                        }
                        warnings.append(warn)
                        agent_details[agent] = {
                            "status": "warning",
                            "code": "agent_cli_not_found",
                            "locus": "host",
                        }
                    else:
                        agent_details[agent] = {
                            "status": "ok",
                            "locus": "host",
                            "cli_path": found,
                        }
                else:
                    executable = _LOCAL_CLI_EXECUTABLES[agent]
                    found = shutil.which(executable)
                    if not found:
                        warn = {
                            "agent": agent,
                            "code": "agent_cli_not_found",
                            "message": f"{executable} CLI not found in PATH",
                        }
                        warnings.append(warn)
                        agent_details[agent] = {
                            "status": "warning",
                            "code": "agent_cli_not_found",
                            "locus": "host",
                        }
                    else:
                        agent_details[agent] = {
                            "status": "ok",
                            "locus": "host",
                            "cli_path": found,
                        }

    details = {
        "sandbox_enabled": sandbox_enabled,
        "agents": agent_details,
        "blocking": blocking_issues,
        "warnings": warnings,
    }
    if blocking_issues:
        first = blocking_issues[0]
        return _make_check(
            "agents_and_sandbox",
            "blocking",
            str(first["code"]),
            "; ".join(str(item["message"]) for item in blocking_issues),
            details,
        )
    if warnings:
        first = warnings[0]
        return _make_check(
            "agents_and_sandbox",
            "warning",
            str(first["code"]),
            "; ".join(str(item["message"]) for item in warnings),
            details,
        )
    return _make_check(
        "agents_and_sandbox",
        "ok",
        "ok",
        f"All {len(req.agents)} agent(s) are ready",
        details,
    )


def _check_disk_guard(state: Any, settings: Any) -> dict[str, Any]:
    data_path = Path(getattr(state, "data_path", "."))
    octagon_cfg = getattr(settings, "octagon", None)
    min_free_gb = float(getattr(octagon_cfg, "min_free_disk_gb", 15.0))
    status = check_free_disk(data_path, min_free_gb=min_free_gb)
    details = {
        "path": str(data_path),
        "free_gb": round(status.free_gb, 3),
        "threshold_gb": round(status.threshold_gb, 3),
        "free_bytes": status.free_bytes,
        "threshold_bytes": status.threshold_bytes,
    }
    if not status.ok:
        return _make_check(
            "disk_guard",
            "blocking",
            DISK_EXHAUSTED_CODE,
            status.message(),
            details,
        )
    return _make_check(
        "disk_guard",
        "ok",
        "ok",
        f"Free disk space {status.free_gb:.1f}G meets threshold {status.threshold_gb:.1f}G",
        details,
    )


def _check_uploads_allowlist(req: PreflightRequest, state: Any) -> dict[str, Any]:
    context = req.context
    if not isinstance(context, dict) or "uploaded_files" not in context:
        return _make_check(
            "uploads_allowlist",
            "ok",
            "ok",
            "No uploaded_files provided",
            {"count": 0},
        )
    raw_uploaded = context.get("uploaded_files")
    if raw_uploaded is None or raw_uploaded == []:
        return _make_check(
            "uploads_allowlist",
            "ok",
            "ok",
            "No uploaded_files provided",
            {"count": 0},
        )
    if not isinstance(raw_uploaded, list):
        return _make_check(
            "uploads_allowlist",
            "blocking",
            "upload_path_forbidden",
            "context.uploaded_files must be a list",
            {"violations": [{"code": "upload_path_forbidden", "reason": "not_a_list"}]},
        )

    uploads_root = (Path(getattr(state, "data_path", ".")) / "uploads").resolve()
    violations: list[dict[str, Any]] = []

    for idx, entry in enumerate(raw_uploaded):
        if isinstance(entry, dict):
            raw_path = entry.get("path")
        elif isinstance(entry, str):
            raw_path = entry
        else:
            violations.append({
                "index": idx,
                "code": "upload_path_forbidden",
                "message": f"uploaded_files[{idx}] must be an object with 'path'",
            })
            continue

        if not isinstance(raw_path, str) or not raw_path.strip():
            violations.append({
                "index": idx,
                "code": "upload_path_forbidden",
                "message": f"uploaded_files[{idx}].path must be a non-empty string",
            })
            continue

        try:
            resolved = Path(raw_path).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            violations.append({
                "index": idx,
                "path": raw_path,
                "code": "upload_path_forbidden",
                "message": f"uploaded_files[{idx}].path cannot be resolved: {exc}",
            })
            continue

        if resolved == uploads_root or not resolved.is_relative_to(uploads_root):
            violations.append({
                "index": idx,
                "path": raw_path,
                "code": "upload_path_forbidden",
                "message": f"Upload path {raw_path!r} escapes uploads directory",
            })
            continue

        if not resolved.is_file():
            violations.append({
                "index": idx,
                "path": raw_path,
                "code": "upload_file_missing",
                "message": f"Upload file does not exist or is not a regular file: {raw_path!r}",
            })

    if violations:
        has_forbidden = any(v["code"] == "upload_path_forbidden" for v in violations)
        code = "upload_path_forbidden" if has_forbidden else "upload_file_missing"
        return _make_check(
            "uploads_allowlist",
            "blocking",
            code,
            "; ".join(v["message"] for v in violations),
            {"uploads_root": str(uploads_root), "violations": violations},
        )

    return _make_check(
        "uploads_allowlist",
        "ok",
        "ok",
        f"Validated {len(raw_uploaded)} uploaded file(s) inside uploads directory",
        {"uploads_root": str(uploads_root), "count": len(raw_uploaded)},
    )


def _check_modality_and_budget(
    req: PreflightRequest,
    *,
    env: Any,
    settings: Any,
) -> tuple[dict[str, Any], float | None]:
    meta = getattr(env, "meta", None) if env is not None else None
    prereqs = meta.get("prerequisites") if isinstance(meta, dict) else None
    raw_modalities = prereqs.get("agent_modalities", []) if isinstance(prereqs, dict) else []
    required_modalities = [
        m.strip() for m in raw_modalities if isinstance(m, str) and m.strip()
    ]
    non_text_modalities = [
        m for m in required_modalities if m.lower() != "text"
    ]

    estimated_budget_cap_usd: float | None = None
    cost_cfg = getattr(settings, "cost", None)
    if cost_cfg is not None and getattr(cost_cfg, "enabled", False):
        if getattr(cost_cfg, "legacy_run_key_enabled", False):
            limit = getattr(cost_cfg, "run_key_limit_usd", None)
            estimated_budget_cap_usd = float(limit) if limit is not None else None
        else:
            attempt_limit = float(getattr(cost_cfg, "attempt_key_limit_usd", None) or 0.0)
            judge_limit = float(getattr(cost_cfg, "judge_key_limit_usd", None) or 0.0)
            estimated_budget_cap_usd = round(
                len(req.agents) * attempt_limit + judge_limit, 6
            )

    warnings: list[str] = []
    codes: list[str] = []

    if non_text_modalities:
        codes.append("modality_verification_required")
        warnings.append(
            f"Environment requires non-text input modalities ({', '.join(non_text_modalities)}); "
            "verify that selected model(s) support these modalities."
        )

    budget_exceeded = (
        req.budget_limit_usd is not None
        and estimated_budget_cap_usd is not None
        and estimated_budget_cap_usd > req.budget_limit_usd
    )
    if budget_exceeded:
        codes.append("budget_cap_exceeded")
        warnings.append(
            f"Estimated budget cap (${estimated_budget_cap_usd:.4f}) exceeds "
            f"requested budget_limit_usd (${req.budget_limit_usd:.4f})."
        )

    details = {
        "required_modalities": required_modalities,
        "non_text_modalities": non_text_modalities,
        "estimated_budget_cap_usd": estimated_budget_cap_usd,
        "budget_limit_usd": req.budget_limit_usd,
        "codes": codes,
    }

    if warnings:
        primary_code = "budget_cap_exceeded" if budget_exceeded else codes[0]
        return (
            _make_check(
                "modality_and_budget",
                "warning",
                primary_code,
                " ".join(warnings),
                details,
            ),
            estimated_budget_cap_usd,
        )

    return (
        _make_check(
            "modality_and_budget",
            "ok",
            "ok",
            "Modality and budget checks passed",
            details,
        ),
        estimated_budget_cap_usd,
    )


def run_preflight(
    req: PreflightRequest,
    *,
    state: Any,
    settings: Any = None,
) -> dict[str, Any]:
    """Run all read-only pre-dispatch checks and return a structured report."""
    effective_settings = settings if settings is not None else getattr(state, "settings", None)
    envs = getattr(state, "envs", None) or {}
    sandbox_status = getattr(state, "sandbox_status", None)

    env_check, env = _check_env_available(req, envs)
    task_check = _check_task_valid(req, env)
    agents_check = _check_agents_and_sandbox(
        req,
        settings=effective_settings,
        sandbox_status=sandbox_status,
    )
    disk_check = _check_disk_guard(state, effective_settings)
    uploads_check = _check_uploads_allowlist(req, state)
    modality_budget_check, estimated_budget_cap_usd = _check_modality_and_budget(
        req,
        env=env,
        settings=effective_settings,
    )

    checks = [
        env_check,
        task_check,
        agents_check,
        disk_check,
        uploads_check,
        modality_budget_check,
    ]
    blocking_count = sum(1 for item in checks if item["status"] == "blocking")
    warning_count = sum(1 for item in checks if item["status"] == "warning")

    return {
        "ok": blocking_count == 0,
        "blocking_count": blocking_count,
        "warning_count": warning_count,
        "estimated_budget_cap_usd": estimated_budget_cap_usd,
        "checks": checks,
    }
