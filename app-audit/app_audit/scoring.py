"""Deterministic 5-dimension deduction scoring, circuit-breaker grading, and Verdict export."""

from __future__ import annotations

from collections import Counter

from octagon_contracts import (
    HardGateResult,
    ProvenanceSnapshot,
    RequestedChangeItem,
    SoftFinding,
    Verdict,
    VerdictDecision,
)

from .models import (
    DIMENSION_META,
    AuditReport,
    DimensionKey,
    DimensionScore,
    Finding,
    Grade,
    ProbeSummary,
    TokenUsage,
    conclusion_for_grade,
)

DEFAULT_DEDUCTION: dict[str, int] = {
    "P0": 15,
    "P1": 6,
    "P2": 2,
}


def _dimension_coverage(
    key: DimensionKey,
    probes: list[ProbeSummary] | None,
) -> tuple[str, str]:
    """Classify how thoroughly a dimension was actually exercised by executed probes."""
    if not probes:
        return ("full", "")
    ok_names = {p.name for p in probes if p.status == "ok"}
    has_manual = (
        "manual_or_scenario" in ok_names or "layer2_exploratory" in ok_names
    )
    has_browser = "browser_crawl" in ok_names
    has_redteam = "api_redteam" in ok_names
    has_static = "static_source" in ok_names

    if key == "core_flow":
        if has_manual:
            return ("full", "")
        if has_browser:
            return ("partial", "仅覆盖登录、刷新与页面加载，未执行业务写入与对账闭环")
        return ("not_tested", "未执行浏览器或业务闭环验证")

    if key == "zero_basic_errors":
        if has_browser and has_static:
            return ("full", "")
        if has_browser or has_static:
            missing = "源码静态扫描" if not has_static else "浏览器爬点"
            return ("partial", f"已覆盖部分检测，缺少{missing}")
        return ("not_tested", "未执行浏览器与静态扫描")

    if key == "no_critical_bugs":
        if has_redteam:
            return ("full", "")
        if has_browser or has_static:
            return ("partial", "未执行跨角色 API 越权红队探针")
        return ("not_tested", "未执行安全红队或静态扫描")

    if key in ("zero_invented_friction", "no_overbuilding"):
        if has_manual:
            return ("full", "")
        return ("not_tested", "仅 Layer 1 自动巡检，未做需求减法与卡点审查")

    return ("full", "")


def compute_dimensions(
    findings: list[Finding],
    probes: list[ProbeSummary] | None = None,
) -> tuple[list[DimensionScore], int]:
    """Compute per-dimension remaining score (floored at 0) and total score (0..100)."""
    deductions_by_dim: dict[DimensionKey, int] = {k: 0 for k in DIMENSION_META}
    counts_by_dim: dict[DimensionKey, int] = {k: 0 for k in DIMENSION_META}

    for f in findings:
        deductions_by_dim[f.dimension] += f.deduction
        counts_by_dim[f.dimension] += 1

    dims: list[DimensionScore] = []
    total = 0
    for key, (label, max_score) in DIMENSION_META.items():
        ded = deductions_by_dim[key]
        score = max(0, max_score - ded)
        total += score
        cov, cov_note = _dimension_coverage(key, probes)
        dims.append(
            DimensionScore(
                key=key,
                label=label,
                max_score=max_score,
                score=score,
                deductions=ded,
                finding_count=counts_by_dim[key],
                coverage=cov,  # type: ignore[arg-type]
                coverage_note=cov_note,
            )
        )
    return dims, total


def determine_grade(
    findings: list[Finding],
    total_score: int,
    probes: list[ProbeSummary] | None = None,
) -> tuple[Grade, str]:
    """Apply infra-error and circuit-breaker rules on top of the 100-point deduction score."""
    probe_list = probes or []
    errored = [p for p in probe_list if p.status == "error"]
    succeeded = [p for p in probe_list if p.status == "ok"]
    if probe_list and (not succeeded or any(p.name == "browser_crawl" and p.status == "error" for p in probe_list)):
        reasons = "; ".join(f"{p.name}: {p.detail[:80]}" for p in errored) or "所有探针均被跳过，无有效体检证据"
        return ("ERR", f"体检未完成（设施或目标不可达）：{reasons}")

    p0 = [f for f in findings if f.severity == "P0"]
    p1 = [f for f in findings if f.severity == "P1"]
    p2 = [f for f in findings if f.severity == "P2"]

    if p0:
        titles = "；".join(f.title for f in p0[:3])
        return (
            "D",
            f"触发 P0 熔断（{len(p0)} 项恶性缺陷）：{titles}",
        )

    core_p1 = [
        f
        for f in p1
        if f.dimension in ("core_flow", "zero_basic_errors", "no_critical_bugs")
    ]
    if core_p1 or len(p1) > 1 or total_score < 70:
        reasons = []
        if p1:
            reasons.append(f"{len(p1)} 项 P1 缺陷")
        if total_score < 70:
            reasons.append(f"总分 {total_score} < 70")
        return ("C", f"仅可演示/需返工（{'，'.join(reasons)}）")

    if len(p1) == 0 and total_score >= 85:
        return ("A", f"一次生产可用（0 P0 / 0 P1 / {len(p2)} P2，总分 {total_score}）")

    return (
        "B",
        f"准生产/可小范围试用（0 P0 / {len(p1)} 非核心 P1 / {len(p2)} P2，总分 {total_score}）",
    )


def evaluate_findings(
    *,
    audit_id: str,
    target_name: str,
    base_url: str,
    findings: list[Finding],
    probes: list[ProbeSummary] | None = None,
    screenshots: list[str] | None = None,
    agent: str = "unknown",
    model: str = "unknown",
    mode: str = "unknown",
    session_id: str = "",
    token_usage: TokenUsage | None = None,
) -> AuditReport:
    """Build a complete AuditReport from collected findings."""
    dims, total_score = compute_dimensions(findings, probes=probes)
    grade, grade_reason = determine_grade(findings, total_score, probes=probes)
    if grade == "ERR":
        total_score = 0

    sev_counts = Counter(f.severity for f in findings)
    rc_counts = Counter(f.root_cause for f in findings)
    conclusion, conclusion_label = conclusion_for_grade(grade)

    return AuditReport(
        audit_id=audit_id,
        target_name=target_name,
        base_url=base_url,
        agent=agent,
        model=model,
        mode=mode,
        session_id=session_id,
        grade=grade,
        grade_reason=grade_reason,
        total_score=total_score,
        dimensions=dims,
        counts={
            "P0": sev_counts.get("P0", 0),
            "P1": sev_counts.get("P1", 0),
            "P2": sev_counts.get("P2", 0),
            "total": len(findings),
        },
        root_cause_counts=dict(rc_counts),
        findings=findings,
        probes=probes or [],
        screenshots=screenshots or [],
        conclusion=conclusion,
        conclusion_label=conclusion_label,
        token_usage=token_usage,
    )


def report_to_verdict(report: AuditReport, replay_cmd: str = "") -> Verdict:
    """Convert an AuditReport into a canonical octagon-verdict-v1 Verdict."""
    decision_map: dict[Grade, VerdictDecision] = {
        "A": "pass",
        "B": "warn",
        "C": "block",
        "D": "block",
        "ERR": "infra_error",
    }
    decision = decision_map[report.grade]

    hard_gates: list[HardGateResult] = []
    soft_findings: list[SoftFinding] = []
    requested_changes: list[RequestedChangeItem] = []

    p0_list = [f for f in report.findings if f.severity == "P0"]
    p1_list = [f for f in report.findings if f.severity == "P1"]

    hard_gates.append(
        HardGateResult(
            id="app_audit.zero_p0",
            layer="L1",
            status="pass" if not p0_list else "fail",
            probe_certified=True,
            detail="0 项 P0 恶性缺陷"
            if not p0_list
            else f"存在 {len(p0_list)} 项 P0：{'; '.join(f.title for f in p0_list[:3])}",
        )
    )
    hard_gates.append(
        HardGateResult(
            id="app_audit.zero_blocking_p1",
            layer="L2",
            status="pass" if report.grade in ("A", "B") else "fail",
            probe_certified=True,
            detail=f"Grade {report.grade} / 总分 {report.total_score} / P1={len(p1_list)}",
        )
    )

    prio_map = {"P0": "high", "P1": "high", "P2": "medium"}
    for f in report.findings:
        soft_findings.append(
            SoftFinding(
                id=f.id,
                layer="L3",
                severity=f.severity,
                detail=f"[{f.dimension}] {f.title}: {f.detail}",
                score_hint=float(-f.deduction),
            )
        )
        requested_changes.append(
            RequestedChangeItem(
                priority=prio_map[f.severity],  # type: ignore[arg-type]
                area=f"{f.dimension}/{f.root_cause}",
                problem=f"{f.title} — {f.detail}",
                request=f"修复 {f.id}（复现：{f.repro or '见报告证据'}）",
                acceptance_signal=f"重新执行 app-audit 后 {f.probe} 不再触发 {f.id}",
            )
        )

    return Verdict(
        verdict_id=f"verdict-{report.audit_id}",
        attempt_id=report.session_id or report.audit_id,
        decision=decision,
        decision_reason=f"Grade {report.grade} ({report.total_score}/100): {report.grade_reason}",
        provenance=ProvenanceSnapshot(
            agent=report.agent,
            model_declared=report.model,
            task_id=report.target_name,
            scorer_version="octagon-app-audit-0.1.0",
        ),
        hard_gates=hard_gates,
        soft_findings=soft_findings,
        requested_changes=requested_changes,
        replay_cmd=replay_cmd or f"app-audit show {report.audit_id}",
    )
