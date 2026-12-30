"""Pydantic models for app-audit targets, findings, scores, and reports."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

Severity = Literal["P0", "P1", "P2"]
Grade = Literal["A", "B", "C", "D", "ERR"]
DimensionKey = Literal[
    "core_flow",
    "zero_basic_errors",
    "no_critical_bugs",
    "zero_invented_friction",
    "no_overbuilding",
]
RootCause = Literal[
    "model_impl",
    "blueprint_compiler",
    "scaffold_runtime",
    "self_test_gap",
    "unknown",
]

DIMENSION_META: dict[DimensionKey, tuple[str, int]] = {
    "core_flow": ("主流程可用性", 30),
    "zero_basic_errors": ("零低级错误", 25),
    "no_critical_bugs": ("无恶性 Bug", 25),
    "zero_invented_friction": ("零凭空卡点", 10),
    "no_overbuilding": ("不额外建设", 10),
}

# Plain Chinese product-facing conclusions keyed by grade. Kept free of internal
# Verdict jargon so dashboards and reports can display them directly.
_GRADE_CONCLUSIONS: dict[str, tuple[str, str]] = {
    "A": ("pass", "通过 · 可直接上线"),
    "B": ("warn", "准生产 · 建议小范围试用"),
    "C": ("block", "不通过 · 需返工"),
    "D": ("block", "不通过 · 建议拦截"),
    "ERR": ("infra_error", "环境异常 · 体检未完成"),
}


def conclusion_for_grade(grade: str) -> tuple[str, str]:
    """Return (conclusion_key, conclusion_label) for a grade."""
    return _GRADE_CONCLUSIONS.get(str(grade), ("infra_error", "环境异常 · 体检未完成"))


class AccountSpec(BaseModel):
    label: str
    role: str
    identity: str
    password: str
    is_privileged: bool = False


class ReproStep(BaseModel):
    """Single reproducible step with optional screenshot evidence."""

    step: int
    action: str
    expected: str = ""
    actual: str = ""
    screenshot: str | None = None


class ManualFindingInput(BaseModel):
    """Layer 2/3 business or UX finding supplied by scenario checks or human review."""

    severity: Severity
    dimension: DimensionKey
    title: str
    detail: str
    evidence: str = ""
    repro: str = ""
    repro_steps: list[ReproStep] = Field(default_factory=list)
    root_cause: RootCause = "model_impl"
    missed_by_self_test: bool = True
    deduction: int | None = None


class TokenUsage(BaseModel):
    """Session-level generation token accounting for a Blade Agent session."""

    source: str = "blade-agent"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    complete: bool = True
    cache_hit_ratio: float | None = None
    model_requests: int = 0
    subagent_runs: int = 0
    duration_ms: int = 0
    main_total_tokens: int | None = None
    subagent_total_tokens: int | None = None


SupportedAgent = Literal["claude", "codex", "agy", "opencode"]


class AgentCapability(BaseModel):
    name: SupportedAgent
    path: str
    version: str = ""
    available: bool = True


class RunnerNode(BaseModel):
    runner_id: str
    name: str
    hostname: str = ""
    os: str = ""
    arch: str = ""
    status: Literal["online", "paused", "offline"] = "online"
    paused: bool = False
    agents: list[AgentCapability] = Field(default_factory=list)
    has_playwright: bool = False
    max_concurrency: int = 3
    active_jobs: int = 0
    last_seen_at: str = ""
    created_at: str = ""


class Layer2Config(BaseModel):
    enabled: bool = False
    runner_id: str = ""
    leader_agent: SupportedAgent = "claude"
    leader_model: str = ""
    worker_agent: SupportedAgent = "agy"
    worker_model: str = ""
    worker_concurrency: int = 3
    max_steps_per_mission: int = Field(default=25, ge=1, le=100)


class TestMission(BaseModel):
    mission_id: str
    title: str
    role: str = ""
    goal: str = ""
    boundary_checks: list[str] = Field(default_factory=list)
    expected: str = ""
    status: Literal["pending", "running", "done", "failed"] = "pending"
    steps_taken: int = 0
    findings_count: int = 0
    error: str = ""


class Layer2Job(BaseModel):
    job_id: str
    audit_id: str
    phase: Literal[
        "queued",
        "preflight",
        "planning",
        "executing",
        "reviewing",
        "completed",
        "failed",
    ] = "queued"
    config: Layer2Config
    assigned_runner_id: str = ""
    missions: list[TestMission] = Field(default_factory=list)
    logs: list[dict[str, Any]] = Field(default_factory=list)
    error: str = ""
    findings_added: int = 0
    created_at: str = ""
    updated_at: str = ""


class AuditTarget(BaseModel):
    name: str
    base_url: str
    user_prompt: str = ""
    accounts: list[AccountSpec] = Field(default_factory=list)
    # Optional cookie header for reverse-proxy gateways (e.g. BA preview domain)
    gateway_cookie: str = ""
    # Optional local path to generated source tree for static smell probe
    source_dir: str | None = None
    # Optional PocketBase/API base URL if different from base_url
    api_base_url: str | None = None
    # Optional metadata for matrix comparison (agent/model/mode/session)
    agent: str = "unknown"
    model: str = "unknown"
    mode: str = "unknown"
    session_id: str = ""
    # Optional host key for looking up a saved gateway credential on the server
    credential_host: str = ""
    # Optional expected business names to check for hardcoding in frontend source
    known_person_names: list[str] = Field(default_factory=list)
    # Optional manual / scenario-layer findings to merge into the final scorecard
    manual_findings: list[ManualFindingInput] = Field(default_factory=list)
    # Probe toggles
    run_browser: bool = True
    run_api_redteam: bool = True
    run_static: bool = True
    # Optional generation token accounting for the source session
    token_usage: TokenUsage | None = None
    # Optional Layer 2 distributed BYOA exploratory testing configuration
    layer2: Layer2Config | None = None


class Finding(BaseModel):
    id: str
    probe: str
    severity: Severity
    dimension: DimensionKey
    title: str
    detail: str
    deduction: int = Field(ge=0)
    repro: str = ""
    repro_steps: list[ReproStep] = Field(default_factory=list)
    evidence: str = ""
    screenshot: str | None = None
    missed_by_self_test: bool = True
    root_cause: RootCause = "unknown"


class DimensionScore(BaseModel):
    key: DimensionKey
    label: str
    max_score: int
    score: int
    deductions: int
    finding_count: int
    coverage: Literal["full", "partial", "not_tested"] = "full"
    coverage_note: str = ""


class ProbeSummary(BaseModel):
    name: str
    status: Literal["ok", "skipped", "error"]
    duration_ms: int = 0
    detail: str = ""
    stats: dict[str, Any] = Field(default_factory=dict)


class AuditReport(BaseModel):
    schema_version: Literal["octagon-app-audit-v1"] = "octagon-app-audit-v1"
    audit_id: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    target_name: str
    base_url: str
    agent: str = "unknown"
    model: str = "unknown"
    mode: str = "unknown"
    session_id: str = ""
    grade: Grade
    grade_reason: str
    total_score: int
    dimensions: list[DimensionScore]
    counts: dict[str, int]
    root_cause_counts: dict[str, int]
    findings: list[Finding]
    probes: list[ProbeSummary] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    conclusion: str = ""
    conclusion_label: str = ""
    token_usage: TokenUsage | None = None
    layer2_job_id: str = ""
