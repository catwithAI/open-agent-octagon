"""Octagon 三契约 HTTP 客户端（RunSpec / EvidenceBundle / Verdict）。

本模块只依赖 ``pydantic`` / ``httpx`` / 标准库，不 import ``open-agent-octagon``
任何源码；数据模型是 ``backend/contracts.py`` v1 契约的独立镜像。

调用面（任意兼容 Octagon 内核，Go / Python 均可）：
- ``POST {base}/api/v1/runs``
- ``GET  {base}/api/v1/attempts/{attempt_id}/evidence``
- ``GET  {base}/api/v1/attempts/{attempt_id}/verdict``（可选 ``baseline_attempt_id``）
"""

from __future__ import annotations

import time
from typing import Any, Literal, Mapping
from urllib.parse import quote

import httpx
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError

RUN_SPEC_SCHEMA_VERSION = "octagon-run-spec-v1"
EVIDENCE_BUNDLE_SCHEMA_VERSION = "octagon-evidence-bundle-v1"
VERDICT_SCHEMA_VERSION = "octagon-verdict-v1"
PROVENANCE_SCHEMA_VERSION = "octagon-attempt-provenance-v1"

AssetKind = Literal["skill", "solution", "plugin", "miniapp"]
PolicyMode = Literal["eval_unrestricted", "prod_sandbox"]
WireCoverage = Literal["full", "partial", "none"]
FailureKind = Literal["infra", "agent", "timeout", "model_integrity"]
VerdictDecision = Literal["pass", "warn", "block", "infra_error"]
HardGateLayer = Literal["L1", "L2"]
SoftFindingLayer = Literal["L3"]
FeedbackPriority = Literal["high", "medium", "low"]
ModelIntegrityStatus = Literal["not_observed", "verified", "violated"]

#: Octagon 执行内核支持的 7 家 Agent。
SUPPORTED_AGENTS: tuple[str, ...] = (
    "blade-agent",
    "claude-code",
    "codex",
    "dsh",
    "kimi-code",
    "opencode",
    "mimo-code",
)

#: ``EvidenceBundle.execution_status`` 终态集合：进入终态后才允许拉取最终 Verdict。
TERMINAL_EXECUTION_STATUSES: set[str] = {
    "completed",
    "succeeded",
    "failed",
    "error",
    "cancelled",
    "canceled",
    "timeout",
    "timed_out",
    "scored",
}

#: 非终态集合：仍需继续轮询 evidence（不拉取 verdict，避免半成品裁决）。
NON_TERMINAL_EXECUTION_STATUSES: set[str] = {
    "queued",
    "pending",
    "running",
    "preparing",
    "active",
    "scoring",
    "in_progress",
}

#: 目录发现类接口可能使用的集合字段名。
_COLLECTION_KEYS: tuple[str, ...] = (
    "items",
    "envs",
    "environments",
    "models",
    "data",
    "results",
    "list",
)


class _ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        protected_namespaces=(),
    )


# ---------- 契约一：RunSpec -------------------------------------------------


class AssetRef(_ContractModel):
    kind: AssetKind
    source: str
    asset_id: str
    snapshot_hash: str


class TargetSpec(_ContractModel):
    agent: str = Field(min_length=1)
    model: str = Field(min_length=1)
    policy_mode: PolicyMode


class EnvRef(_ContractModel):
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    task_ids: list[str] = Field(default_factory=list)


class BudgetSpec(_ContractModel):
    timeout_seconds: int = Field(gt=0)
    max_cost_usd: float = Field(ge=0)
    repeats: int = Field(default=1, ge=1)


class RunSpec(_ContractModel):
    schema_version: Literal["octagon-run-spec-v1"] = RUN_SPEC_SCHEMA_VERSION
    run_id: str = Field(min_length=1)
    target: TargetSpec
    env_ref: EnvRef
    assets: list[AssetRef]
    budget: BudgetSpec
    baseline_verdict_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------- 契约二：EvidenceBundle ------------------------------------------


class ProvenanceSnapshot(_ContractModel):
    schema_version: Literal["octagon-attempt-provenance-v1"] = (
        PROVENANCE_SCHEMA_VERSION
    )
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
    model_integrity: ModelIntegrityStatus | None = None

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


class WireSummary(_ContractModel):
    coverage: WireCoverage
    claims_checked: int = Field(default=0, ge=0)
    unverified_claims: int = Field(default=0, ge=0)
    security_events: list[dict[str, Any]] = Field(default_factory=list)


class EvidencePayload(_ContractModel):
    atif_uri: str | None = None
    artifacts_dir: str | None = None
    artifacts_manifest_hash: str | None = None
    wire_summary: WireSummary = Field(
        default_factory=lambda: WireSummary(coverage="none")
    )


class CostSummary(_ContractModel):
    source: str = "unknown"
    status: str = "settling"
    total_usd: float | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(default=None, ge=0)


class EvidenceBundle(_ContractModel):
    schema_version: Literal["octagon-evidence-bundle-v1"] = (
        EVIDENCE_BUNDLE_SCHEMA_VERSION
    )
    attempt_id: str
    run_id: str
    execution_status: str
    failure_kind: FailureKind | None = None
    provenance: ProvenanceSnapshot
    evidence: EvidencePayload
    cost: CostSummary


# ---------- 契约三：Verdict -------------------------------------------------


class HardGateResult(_ContractModel):
    id: str
    layer: HardGateLayer
    status: str
    probe_certified: bool
    detail: str | None = None


class SoftFinding(_ContractModel):
    id: str
    layer: SoftFindingLayer
    severity: str
    detail: str
    score_hint: float | None = None


class RequestedChangeItem(_ContractModel):
    priority: FeedbackPriority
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


class RunCreateResponse(BaseModel):
    """``POST /api/v1/runs`` 响应（忽略内核可能附带的额外字段）。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    run_id: str
    attempt_ids: list[str] = Field(default_factory=list)
    status: str = "unknown"


def _extract_items(payload: Any) -> list[dict[str, Any]]:
    """把内核目录响应归一为 ``list[dict]``（兼容 list / items / envs / models ...）。"""
    if isinstance(payload, list):
        return [dict(item) for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        for key in _COLLECTION_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return [dict(item) for item in value if isinstance(item, Mapping)]
            if isinstance(value, Mapping):
                nested = _extract_items(value)
                if nested:
                    return nested
    return []


class OctagonError(Exception):
    """Octagon HTTP 内核调用错误。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.body = body


def _extract_error(response: httpx.Response) -> tuple[str | None, str]:
    try:
        body = response.json()
    except ValueError:
        body = None
    code: str | None = None
    message = response.text[:500] or f"HTTP {response.status_code}"
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            if isinstance(err.get("code"), str):
                code = err["code"]
            if isinstance(err.get("message"), str):
                message = err["message"]
        if code is None and isinstance(body.get("error_code"), str):
            code = body["error_code"]
        if isinstance(body.get("message"), str) and body.get("message"):
            message = body["message"]
        if (
            code is None
            and "detail" in body
            and isinstance(body["detail"], str)
            and body["detail"]
        ):
            message = body["detail"]
    return code, message


class OctagonClient:
    """通过三契约 HTTP 调用任意兼容 Octagon 内核（支持 7 家 Agent 的多模型矩阵）。"""

    _RETRYABLE_STATUS = frozenset({404, 409, 425, 429, 502, 503, 504})

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        timeout: float = 30.0,
        wait_timeout: float = 30.0,
        poll_interval: float = 0.1,
        transport: httpx.BaseTransport | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        base = base_url.rstrip("/")
        if not base:
            raise ValueError("base_url 不能为空")
        # 兼容 base_url 不带路径或直接带 ``/api`` 前缀两种写法。
        self._base_url = base
        self._api_prefix = "" if base.endswith("/api") else "/api"
        self.wait_timeout = wait_timeout
        self.poll_interval = poll_interval
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if extra_headers:
            headers.update(extra_headers)
        self._client = httpx.Client(
            timeout=timeout,
            headers=headers,
            transport=transport,
            follow_redirects=True,
        )

    # ---------- lifecycle ----------

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OctagonClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def run_url(self) -> str:
        return f"{self._base_url}{self._api_prefix}/v1/runs"

    def evidence_url(self, attempt_id: str) -> str:
        return (
            f"{self._base_url}{self._api_prefix}/v1/attempts/"
            f"{quote(attempt_id, safe='')}/evidence"
        )

    def verdict_url(self, attempt_id: str) -> str:
        return (
            f"{self._base_url}{self._api_prefix}/v1/attempts/"
            f"{quote(attempt_id, safe='')}/verdict"
        )

    @property
    def envs_url(self) -> str:
        return f"{self._base_url}{self._api_prefix}/envs"

    @property
    def models_url(self) -> str:
        return f"{self._base_url}{self._api_prefix}/models"

    # ---------- attempt artifacts（只读薄代理，直接打 Kernel） ----------

    def attempt_artifacts_url(self, run_id: str, attempt_id: str) -> str:
        return (
            f"{self._base_url}{self._api_prefix}/runs/"
            f"{quote(run_id, safe='')}/attempts/{quote(attempt_id, safe='')}"
            "/artifacts"
        )

    @staticmethod
    def _quote_artifact_path(path: str) -> str:
        # 保留目录斜杠，逐段 quote（空格 / # / ? 等不会破坏 URL 结构）。
        return quote(str(path or "").lstrip("/"), safe="/")

    def attempt_artifact_preview_url(
        self, run_id: str, attempt_id: str, path: str
    ) -> str:
        return (
            f"{self._base_url}{self._api_prefix}/runs/"
            f"{quote(run_id, safe='')}/attempts/{quote(attempt_id, safe='')}"
            f"/artifact-previews/{self._quote_artifact_path(path)}"
        )

    def attempt_artifact_url(
        self, run_id: str, attempt_id: str, path: str
    ) -> str:
        return (
            f"{self._base_url}{self._api_prefix}/runs/"
            f"{quote(run_id, safe='')}/attempts/{quote(attempt_id, safe='')}"
            f"/artifacts/{self._quote_artifact_path(path)}"
        )

    # ---------- low-level request ----------

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._client.request(
                method,
                url,
                json=json_body,
                params=params,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise OctagonError(
                f"Octagon 请求失败（{method} {url}）：{exc}",
                code="transport_error",
            ) from exc

        if response.status_code >= 400:
            code, message = _extract_error(response)
            raise OctagonError(
                f"Octagon 返回 HTTP {response.status_code}：{message}",
                status_code=response.status_code,
                code=code,
                body=response.text[:2000],
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise OctagonError(
                f"Octagon 返回非 JSON 响应（{method} {url}）",
                status_code=response.status_code,
                code="invalid_response",
                body=response.text[:2000],
            ) from exc
        if not isinstance(payload, dict):
            raise OctagonError(
                "Octagon 响应必须是 JSON 对象",
                status_code=response.status_code,
                code="invalid_response",
                body=payload,
            )
        return payload

    # ---------- contract calls ----------

    def _get_collection(self, url: str) -> list[dict[str, Any]]:
        """读取内核目录类 GET 接口（允许返回 JSON 数组）。"""
        try:
            response = self._client.request("GET", url)
        except httpx.HTTPError as exc:
            raise OctagonError(
                f"Octagon 请求失败（GET {url}）：{exc}",
                code="transport_error",
            ) from exc
        if response.status_code >= 400:
            code, message = _extract_error(response)
            raise OctagonError(
                f"Octagon 返回 HTTP {response.status_code}：{message}",
                status_code=response.status_code,
                code=code,
                body=response.text[:2000],
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise OctagonError(
                f"Octagon 返回非 JSON 响应（GET {url}）",
                status_code=response.status_code,
                code="invalid_response",
                body=response.text[:2000],
            ) from exc
        return _extract_items(payload)

    def _get_any(self, url: str) -> Any:
        """GET 任意 JSON 响应（允许内核返回数组等非对象结构）。"""
        try:
            response = self._client.request("GET", url)
        except httpx.HTTPError as exc:
            raise OctagonError(
                f"Octagon 请求失败（GET {url}）：{exc}",
                code="transport_error",
            ) from exc
        if response.status_code >= 400:
            code, message = _extract_error(response)
            raise OctagonError(
                f"Octagon 返回 HTTP {response.status_code}：{message}",
                status_code=response.status_code,
                code=code,
                body=response.text[:2000],
            )
        try:
            return response.json()
        except ValueError as exc:
            raise OctagonError(
                f"Octagon 返回非 JSON 响应（GET {url}）",
                status_code=response.status_code,
                code="invalid_response",
                body=response.text[:2000],
            ) from exc

    def list_envs(self) -> list[dict[str, Any]]:
        """``GET {base}{api_prefix}/envs``：内核可用场景 / 任务目录。"""
        return self._get_collection(self.envs_url)

    @property
    def blade_models_url(self) -> str:
        return f"{self._base_url}{self._api_prefix}/blade/models"

    def list_models(self) -> list[dict[str, Any]]:
        """``GET {base}{api_prefix}/models``（404 时自动回退 ``/blade/models``）。"""
        try:
            return self._get_collection(self.models_url)
        except OctagonError as exc:
            if exc.status_code == 404:
                return self._get_collection(self.blade_models_url)
            raise

    def list_attempt_artifacts(
        self, run_id: str, attempt_id: str
    ) -> dict[str, Any]:
        """``GET /runs/{run_id}/attempts/{attempt_id}/artifacts``（内核产物目录）。"""
        payload = self._get_any(self.attempt_artifacts_url(run_id, attempt_id))
        if isinstance(payload, Mapping):
            return dict(payload)
        # 内核可能直接返回文件列表：统一包成 ``{"files": [...]}`` 便于上层提取。
        if isinstance(payload, list):
            return {"files": list(payload)}
        raise OctagonError(
            "Octagon 产物目录响应格式非法",
            code="invalid_response",
            body=payload,
        )

    def get_attempt_artifact_preview(
        self, run_id: str, attempt_id: str, path: str
    ) -> dict[str, Any]:
        """``GET .../artifact-previews/{path}``：只读预览描述符（JSON）。"""
        return self._request(
            "GET", self.attempt_artifact_preview_url(run_id, attempt_id, path)
        )

    def fetch_attempt_artifact(
        self, run_id: str, attempt_id: str, path: str
    ) -> tuple[bytes, str, dict[str, str]]:
        """``GET .../artifacts/{path}``：返回 ``(bytes, media_type, headers)``。"""
        url = self.attempt_artifact_url(run_id, attempt_id, path)
        try:
            response = self._client.request(
                "GET", url, headers={"Accept": "*/*"}
            )
        except httpx.HTTPError as exc:
            raise OctagonError(
                f"Octagon 请求失败（GET {url}）：{exc}",
                code="transport_error",
            ) from exc
        if response.status_code >= 400:
            code, message = _extract_error(response)
            raise OctagonError(
                f"Octagon 返回 HTTP {response.status_code}：{message}",
                status_code=response.status_code,
                code=code,
                body=response.text[:2000],
            )
        media_type = (
            response.headers.get("content-type")
            or "application/octet-stream"
        )
        skipped = {
            "content-type",
            "content-length",
            "transfer-encoding",
            "connection",
        }
        extra_headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in skipped
        }
        return response.content, media_type, extra_headers

    def create_run(
        self,
        spec: RunSpec | dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> RunCreateResponse:
        if isinstance(spec, RunSpec):
            body = spec.model_dump(mode="json", exclude_none=True)
        else:
            body = RunSpec.model_validate(spec).model_dump(
                mode="json", exclude_none=True
            )
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        payload = self._request(
            "POST", self.run_url, json_body=body, headers=headers or None
        )
        try:
            return RunCreateResponse.model_validate(payload)
        except ValidationError as exc:
            raise OctagonError(
                f"POST /api/v1/runs 响应不符合契约：{exc}",
                code="invalid_response",
                body=payload,
            ) from exc

    def get_evidence(self, attempt_id: str) -> EvidenceBundle:
        payload = self._request("GET", self.evidence_url(attempt_id))
        try:
            return EvidenceBundle.model_validate(payload)
        except ValidationError as exc:
            raise OctagonError(
                f"attempt {attempt_id} 的 EvidenceBundle 不符合契约：{exc}",
                code="invalid_evidence_bundle",
                body=payload,
            ) from exc

    def get_verdict(
        self,
        attempt_id: str,
        *,
        baseline_attempt_id: str | None = None,
    ) -> Verdict:
        params = (
            {"baseline_attempt_id": baseline_attempt_id}
            if baseline_attempt_id
            else None
        )
        payload = self._request(
            "GET", self.verdict_url(attempt_id), params=params
        )
        try:
            return Verdict.model_validate(payload)
        except ValidationError as exc:
            raise OctagonError(
                f"attempt {attempt_id} 的 Verdict 不符合契约：{exc}",
                code="invalid_verdict",
                body=payload,
            ) from exc

    def collect_attempt(
        self,
        attempt_id: str,
        *,
        baseline_attempt_id: str | None = None,
        timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> tuple[EvidenceBundle, Verdict]:
        """轮询直到终态后读取 EvidenceBundle + Verdict。

        语义：
        1. evidence 未就绪（可重试 HTTP 错误）时按 ``poll_interval`` 重试；
        2. ``execution_status`` 仍处于 ``queued / running / scoring`` 等非终态时
           **不**拉取 verdict，继续轮询 evidence，避免拿到半成品裁决；
        3. 进入终态（``completed / failed / error / cancelled / timeout / scored``）
           后再拉取最终 Verdict 并返回。
        """
        wait_timeout = self.wait_timeout if timeout is None else timeout
        interval = self.poll_interval if poll_interval is None else poll_interval
        deadline = time.monotonic() + max(0.0, wait_timeout)
        while True:
            try:
                evidence = self.get_evidence(attempt_id)
            except OctagonError as exc:
                if (
                    exc.status_code not in self._RETRYABLE_STATUS
                    or time.monotonic() >= deadline
                ):
                    raise
                time.sleep(interval)
                continue

            status = (evidence.execution_status or "").strip().lower()
            if status in NON_TERMINAL_EXECUTION_STATUSES and time.monotonic() < deadline:
                time.sleep(interval)
                continue

            try:
                verdict = self.get_verdict(
                    attempt_id, baseline_attempt_id=baseline_attempt_id
                )
            except OctagonError as exc:
                if (
                    exc.status_code not in self._RETRYABLE_STATUS
                    or time.monotonic() >= deadline
                ):
                    raise
                time.sleep(interval)
                continue
            return evidence, verdict


__all__ = [
    "AssetKind",
    "AssetRef",
    "BaselineDiff",
    "BudgetSpec",
    "CostSummary",
    "EVIDENCE_BUNDLE_SCHEMA_VERSION",
    "EnvRef",
    "EvidenceBundle",
    "EvidencePayload",
    "FailureKind",
    "FeedbackPriority",
    "HardGateLayer",
    "HardGateResult",
    "ModelIntegrityStatus",
    "NON_TERMINAL_EXECUTION_STATUSES",
    "OctagonClient",
    "OctagonError",
    "PROVENANCE_SCHEMA_VERSION",
    "PolicyMode",
    "ProvenanceSnapshot",
    "RUN_SPEC_SCHEMA_VERSION",
    "RequestedChangeItem",
    "RunCreateResponse",
    "RunSpec",
    "SUPPORTED_AGENTS",
    "SoftFinding",
    "SoftFindingLayer",
    "TERMINAL_EXECUTION_STATUSES",
    "TargetSpec",
    "VERDICT_SCHEMA_VERSION",
    "Verdict",
    "VerdictDecision",
    "WireCoverage",
    "WireSummary",
]
