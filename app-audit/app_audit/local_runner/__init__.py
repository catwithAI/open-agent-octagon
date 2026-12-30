"""Portable BYOA Layer 2 runner package (no dependency on app_audit server models)."""

from .adapters import (
    SUPPORTED_AGENTS,
    build_agent_command,
    detect_local_agents,
    detect_playwright,
    extract_json_object,
    invoke_agent_json,
)

__all__ = [
    "SUPPORTED_AGENTS",
    "build_agent_command",
    "detect_local_agents",
    "detect_playwright",
    "extract_json_object",
    "invoke_agent_json",
]
