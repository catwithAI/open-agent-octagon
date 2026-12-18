"""Verdict contract models, loading, policy derivation and override validation.

This module intentionally has no dependency on the Octagon core repository. It
consumes the published ``octagon-verdict-v1`` wire contract only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError

VERDICT_SCHEMA_VERSION = "octagon-verdict-v1"
PROVENANCE_SCHEMA_VERSION = "octagon-attempt-provenance-v1"

VerdictDecision = Literal["pass", "warn", "block", "infra_error"]
DECISIONS: tuple[str, ...] = ("pass", "warn", "block", "infra_error")

EXIT_OK = 0
EXIT_BLOCK = 2
EXIT_INFRA_ERROR = 3
# Invalid CLI usage / rejected override fails closed with the same code as a
# release block, never silently allowing a release.
OVERRIDE_REJECTED_EXIT = 2

EXIT_CODE_BY_DECISION: dict[str, int] = {
    "pass": EXIT_OK,
    "warn": EXIT_OK,
    "block": EXIT_BLOCK,
    "infra_error": EXIT_INFRA_ERROR,
}


class GateSourceError(RuntimeError):
    """Raised when a verdict cannot be fetched, parsed or contract-validated."""


class OverrideError(ValueError):
    """Raised when an audited override request is incomplete or expired."""


class _ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        protected_namespaces=(),
    )


class ProvenanceSnapshot(_ContractModel):
    """Provenance snapshot matching the ``octagon-verdict-v1`` contract."""

    schema_version: Literal["octagon-attempt-provenance-v1"] = PROVENANCE_SCHEMA_VERSION
    env_dir_hash: str | None = None
    task_hash: str | None = Field(
        default=None,
        validation_alias=AliasChoices("task_hash", "task_content_hash"),
    )
    input_snapshot_ref: str | None = None
    agent: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agent", "agent_name"),
    )
    agent_cli_version: str | None = None
    model_declared: str | None = None
    model_verified: str | None = None
    model_integrity: Literal["not_observed", "verified", "violated"] | None = None

    task_id: str | None = None
    model_canonical: str | None = None
    judge_model: str | None = None
    judge_prompt_version: str | None = None
    rubric_hash: str | None = None
    rubric_version: str | None = None
    manifest_ref: str | None = None
    provenance_complete: bool | None = None

    eval_plan_hash: str | None = None
    scorer_version: str | None = None


class HardGateResult(_ContractModel):
    id: str
    layer: Literal["L1", "L2"]
    status: str
    probe_certified: bool
    detail: str | None = None


class SoftFinding(_ContractModel):
    id: str
    layer: Literal["L3"]
    severity: str
    detail: str
    score_hint: float | None = None


class RequestedChangeItem(_ContractModel):
    priority: Literal["high", "medium", "low"]
    area: str
    problem: str
    request: str
    acceptance_signal: str


class BaselineDiff(_ContractModel):
    baseline_verdict_id: str
    gate_regressions: list[str] = Field(default_factory=list)
    first_divergence_step: int | None = None
    cost_delta_usd: float | None = None
    duration_delta_seconds: float | None = None


class Verdict(_ContractModel):
    schema_version: Literal["octagon-verdict-v1"] = VERDICT_SCHEMA_VERSION
    verdict_id: str
    attempt_id: str
    decision: VerdictDecision
    decision_reason: str
    provenance: ProvenanceSnapshot
    hard_gates: list[HardGateResult] = Field(default_factory=list)
    soft_findings: list[SoftFinding] = Field(default_factory=list)
    requested_changes: list[RequestedChangeItem] = Field(default_factory=list)
    diff_vs_baseline: BaselineDiff | None = None
    replay_cmd: str


def parse_verdict(payload: Any) -> Verdict:
    """Validate a decoded verdict payload against ``octagon-verdict-v1``."""

    if not isinstance(payload, dict):
        raise GateSourceError("verdict payload must be a JSON object")
    schema_version = payload.get("schema_version")
    if schema_version != VERDICT_SCHEMA_VERSION:
        raise GateSourceError(
            f"unsupported or missing schema_version {schema_version!r}; "
            f"expected {VERDICT_SCHEMA_VERSION!r}"
        )
    try:
        return Verdict.model_validate(payload)
    except ValidationError as exc:
        raise GateSourceError(
            f"verdict payload failed {VERDICT_SCHEMA_VERSION} validation: {exc}"
        ) from exc


def load_verdict_file(path: str | Path) -> Verdict:
    """Load and validate a local ``verdict.json`` file."""

    verdict_path = Path(path)
    try:
        raw = verdict_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateSourceError(f"unable to read verdict file {verdict_path}: {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GateSourceError(f"verdict file {verdict_path} is not valid JSON: {exc}") from exc
    return parse_verdict(payload)


def fetch_verdict(
    base_url: str,
    attempt_id: str,
    baseline_attempt_id: str | None = None,
    *,
    timeout: float = 15.0,
    client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Verdict:
    """Fetch a verdict from ``GET /api/v1/attempts/{id}/verdict``."""

    url = f"{base_url.rstrip('/')}/api/v1/attempts/{attempt_id}/verdict"
    params = (
        {"baseline_attempt_id": baseline_attempt_id}
        if baseline_attempt_id
        else None
    )
    owns_client = client is None
    if client is None:
        client = httpx.Client(timeout=timeout, transport=transport)
    try:
        try:
            response = client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise GateSourceError(f"failed to fetch verdict from {url}: {exc}") from exc
        if response.status_code != 200:
            snippet = response.text[:500].strip()
            raise GateSourceError(
                f"verdict API returned HTTP {response.status_code} for {url}"
                + (f": {snippet}" if snippet else "")
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise GateSourceError(f"verdict API returned invalid JSON for {url}: {exc}") from exc
        return parse_verdict(payload)
    finally:
        if owns_client:
            client.close()


def derive_decision(verdict: Verdict) -> str:
    """Resolve the effective gate decision, defensively enforcing hard gates.

    The kernel decision is authoritative for ``infra_error`` and ``block``.
    As defense in depth, a certified failed hard gate or an L3 soft finding can
    never be downgraded to ``pass`` even if the wire payload claims so.
    """

    declared = verdict.decision
    if declared == "infra_error":
        return "infra_error"
    has_certified_failure = any(
        gate.status == "failed" and gate.probe_certified for gate in verdict.hard_gates
    )
    if declared == "block" or has_certified_failure:
        return "block"
    has_uncertified_failure = any(gate.status == "failed" for gate in verdict.hard_gates)
    if declared == "warn" or verdict.soft_findings or has_uncertified_failure:
        return "warn"
    return "pass"


@dataclass(frozen=True)
class OverrideDecision:
    """Validated, audited override grant."""

    by: str
    reason: str
    expires: str
    expires_at: datetime


def _parse_expiry(value: str) -> datetime:
    text = value.strip()
    if not text:
        raise OverrideError(
            "--override-expires is required (ISO-8601 timestamp in the future)"
        )
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise OverrideError(
                f"invalid --override-expires {value!r}; expected ISO-8601 date or timestamp"
            ) from exc
        return day.replace(hour=23, minute=59, second=59, microsecond=999999)
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise OverrideError(
            f"invalid --override-expires {value!r}; expected ISO-8601 date or timestamp"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_override(
    by: str | None,
    reason: str | None,
    expires: str | None,
    *,
    now: datetime | None = None,
) -> OverrideDecision:
    """Validate an audited override: actor, non-empty reason, future expiry."""

    actor = (by or "").strip()
    if not actor:
        raise OverrideError("--override-by is required for an audited override")
    justification = (reason or "").strip()
    if not justification:
        raise OverrideError(
            "--override-reason is required and must be a non-empty audit reason"
        )
    if expires is None or not str(expires).strip():
        raise OverrideError(
            "--override-expires is required (ISO-8601 timestamp in the future)"
        )
    expires_text = str(expires).strip()
    expires_at = _parse_expiry(expires_text)

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    if expires_at <= current:
        raise OverrideError(
            f"--override-expires {expires_text!r} has expired "
            f"(now={current.isoformat()}, expires={expires_at.isoformat()})"
        )
    return OverrideDecision(
        by=actor,
        reason=justification,
        expires=expires_text,
        expires_at=expires_at,
    )


__all__ = [
    "BaselineDiff",
    "DECISIONS",
    "EXIT_BLOCK",
    "EXIT_CODE_BY_DECISION",
    "EXIT_INFRA_ERROR",
    "EXIT_OK",
    "GateSourceError",
    "HardGateResult",
    "OVERRIDE_REJECTED_EXIT",
    "OverrideDecision",
    "OverrideError",
    "PROVENANCE_SCHEMA_VERSION",
    "ProvenanceSnapshot",
    "RequestedChangeItem",
    "SoftFinding",
    "VERDICT_SCHEMA_VERSION",
    "Verdict",
    "VerdictDecision",
    "derive_decision",
    "fetch_verdict",
    "load_verdict_file",
    "parse_verdict",
    "validate_override",
]
