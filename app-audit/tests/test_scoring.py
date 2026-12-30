"""Tests for 5-dimension scoring, circuit-breaker grading, and Verdict v1 export."""

from octagon_contracts import Verdict

from app_audit.models import Finding, ProbeSummary
from app_audit.scoring import evaluate_findings, report_to_verdict


def _f(id_: str, severity: str, dimension: str, deduction: int, title: str = "issue") -> Finding:
    return Finding(
        id=id_,
        probe="test",
        severity=severity,  # type: ignore[arg-type]
        dimension=dimension,  # type: ignore[arg-type]
        title=title,
        detail="detail",
        deduction=deduction,
        root_cause="model_impl",
    )


def test_clean_app_gets_grade_a_and_pass_verdict() -> None:
    report = evaluate_findings(
        audit_id="a1",
        target_name="干净小应用",
        base_url="http://127.0.0.1:21000",
        findings=[_f("UI-01", "P2", "no_overbuilding", 2, "minor")],
        agent="blade-agent",
        model="qwen4",
    )
    assert report.total_score == 98
    assert report.grade == "A"
    verdict = report_to_verdict(report)
    assert isinstance(verdict, Verdict)
    assert verdict.decision == "pass"
    assert all(g.status == "pass" for g in verdict.hard_gates)


def test_p0_circuit_breaker_forces_grade_d_even_with_high_score() -> None:
    report = evaluate_findings(
        audit_id="a2",
        target_name="越权应用",
        base_url="http://127.0.0.1:21000",
        findings=[_f("SEC-01", "P0", "no_critical_bugs", 10, "普通账号可改店长账号")],
    )
    assert report.total_score == 90
    assert report.grade == "D"
    verdict = report_to_verdict(report)
    assert verdict.decision == "block"
    assert verdict.hard_gates[0].status == "fail"


def test_core_p1_caps_grade_at_c_and_blocks_verdict() -> None:
    report = evaluate_findings(
        audit_id="a3",
        target_name="按钮报错应用",
        base_url="http://127.0.0.1:21000",
        findings=[_f("UI-01", "P1", "zero_basic_errors", 5, "点击按钮报 400")],
    )
    assert report.total_score == 95
    assert report.grade == "C"
    verdict = report_to_verdict(report)
    assert verdict.decision == "block"


def test_dimension_score_floors_at_zero() -> None:
    report = evaluate_findings(
        audit_id="a4",
        target_name="多错应用",
        base_url="http://127.0.0.1:21000",
        findings=[
            _f("UI-01", "P1", "zero_basic_errors", 20),
            _f("UI-02", "P1", "zero_basic_errors", 20),
        ],
    )
    zbe = next(d for d in report.dimensions if d.key == "zero_basic_errors")
    assert zbe.score == 0
    assert report.total_score == 75
    assert report.grade == "C"


def test_probe_error_yields_grade_err_and_infra_error_verdict() -> None:
    report = evaluate_findings(
        audit_id="a5",
        target_name="休眠应用",
        base_url="http://127.0.0.1:21000",
        findings=[],
        probes=[
            ProbeSummary(name="browser_crawl", status="error", detail="HTTP 503"),
            ProbeSummary(name="api_redteam", status="skipped", detail="skipped"),
        ],
    )
    assert report.grade == "ERR"
    assert report.total_score == 0
    verdict = report_to_verdict(report)
    assert verdict.decision == "infra_error"


def test_dimension_coverage_distinguishes_layer1_only_from_full_audit() -> None:
    layer1_report = evaluate_findings(
        audit_id="t-cov-1",
        target_name="Wash",
        base_url="http://localhost:5173",
        findings=[],
        probes=[
            ProbeSummary(name="browser_crawl", status="ok", detail="ok"),
            ProbeSummary(name="api_redteam", status="ok", detail="ok"),
            ProbeSummary(name="static_source", status="skipped", detail="no source"),
        ],
    )
    by_key = {d.key: d for d in layer1_report.dimensions}
    assert by_key["core_flow"].coverage == "partial"
    assert "写入" in by_key["core_flow"].coverage_note
    assert by_key["zero_basic_errors"].coverage == "partial"
    assert by_key["no_critical_bugs"].coverage == "full"
    assert by_key["zero_invented_friction"].coverage == "not_tested"
    assert by_key["no_overbuilding"].coverage == "not_tested"

    full_report = evaluate_findings(
        audit_id="t-cov-2",
        target_name="Wash",
        base_url="http://localhost:5173",
        findings=[],
        probes=[
            ProbeSummary(name="browser_crawl", status="ok", detail="ok"),
            ProbeSummary(name="api_redteam", status="ok", detail="ok"),
            ProbeSummary(name="static_source", status="ok", detail="ok"),
            ProbeSummary(name="manual_or_scenario", status="ok", detail="ok"),
        ],
    )
    assert all(d.coverage == "full" for d in full_report.dimensions)
