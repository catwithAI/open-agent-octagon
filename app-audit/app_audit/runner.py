"""End-to-end audit orchestrator combining probes, manual findings, scoring, and reporting."""

from __future__ import annotations

import uuid
from pathlib import Path

from .models import AuditReport, AuditTarget, Finding, ProbeSummary
from .probes.api_redteam import run_api_redteam_probe
from .probes.browser_crawl import run_browser_crawl_probe
from .probes.static_source import run_static_probe
from .report import write_report_bundle
from .scoring import DEFAULT_DEDUCTION, evaluate_findings


def run_audit(
    target: AuditTarget,
    *,
    out_dir: Path | None = None,
    audit_id: str | None = None,
) -> AuditReport:
    """Execute enabled probes against target, merge manual findings, score, and optionally write report files."""
    aid = audit_id or f"audit-{uuid.uuid4().hex[:10]}"
    work_dir = out_dir or Path.cwd() / "audit-out" / aid
    work_dir.mkdir(parents=True, exist_ok=True)

    findings: list[Finding] = []
    probes: list[ProbeSummary] = []
    screenshots: list[str] = []

    # 1. Layer 1a: Live browser multi-role crawl
    b_findings, b_shots, b_summary = run_browser_crawl_probe(target, work_dir, start_idx=1)
    findings.extend(b_findings)
    screenshots.extend(b_shots)
    probes.append(b_summary)

    # 2. Layer 1b: Black-box cross-role API red-team
    a_findings, a_summary = run_api_redteam_probe(target, start_idx=1)
    findings.extend(a_findings)
    probes.append(a_summary)

    # 3. Layer 1c: Optional static source smell scan
    s_findings, s_summary = run_static_probe(target, start_idx=1)
    findings.extend(s_findings)
    probes.append(s_summary)

    # 4. Layer 2/3: Optional scenario / human review findings
    if target.manual_findings:
        for i, mf in enumerate(target.manual_findings, 1):
            findings.append(
                Finding(
                    id=f"BIZ-{i:02d}",
                    probe="manual_or_scenario",
                    severity=mf.severity,
                    dimension=mf.dimension,
                    title=mf.title,
                    detail=mf.detail,
                    deduction=mf.deduction if mf.deduction is not None else DEFAULT_DEDUCTION[mf.severity],
                    repro=mf.repro,
                    repro_steps=mf.repro_steps,
                    evidence=mf.evidence,
                    missed_by_self_test=mf.missed_by_self_test,
                    root_cause=mf.root_cause,
                )
            )
        probes.append(
            ProbeSummary(
                name="manual_or_scenario",
                status="ok",
                detail=f"合并 {len(target.manual_findings)} 条业务/人工复核发现",
                stats={"count": len(target.manual_findings)},
            )
        )

    # Sort findings by severity (P0 -> P1 -> P2) then ID
    sev_order = {"P0": 0, "P1": 1, "P2": 2}
    findings.sort(key=lambda f: (sev_order[f.severity], f.id))

    report = evaluate_findings(
        audit_id=aid,
        target_name=target.name,
        base_url=target.base_url,
        findings=findings,
        probes=probes,
        screenshots=screenshots,
        agent=target.agent,
        model=target.model,
        mode=target.mode,
        session_id=target.session_id,
    )

    write_report_bundle(report, work_dir)
    return report
