"""Tests for the standalone octagon-release-gate CLI (T3.2)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from release_gate import (
    EXIT_BLOCK,
    EXIT_INFRA_ERROR,
    EXIT_OK,
    GateSourceError,
    Ledger,
    OverrideError,
    compute_stats,
    derive_decision,
    fetch_verdict,
    load_verdict_file,
    parse_verdict,
    validate_override,
)
from release_gate.cli import main
from release_gate.ledger import GateRecord


def future_iso(days: int = 1) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def make_verdict(
    decision: str = "pass",
    *,
    attempt_id: str = "att_20261218_001",
    hard_gates: list[dict] | None = None,
    soft_findings: list[dict] | None = None,
    requested_changes: list[dict] | None = None,
    decision_reason: str | None = None,
) -> dict:
    if hard_gates is None:
        if decision == "block":
            hard_gates = [
                {
                    "id": "execution_completed",
                    "layer": "L1",
                    "status": "passed",
                    "probe_certified": True,
                },
                {
                    "id": "excel_reconciliation_balance",
                    "layer": "L2",
                    "status": "failed",
                    "probe_certified": True,
                    "detail": "Sheet 'Summary' row 14 diff = +128.50",
                },
            ]
        else:
            hard_gates = [
                {
                    "id": "execution_completed",
                    "layer": "L1",
                    "status": "passed",
                    "probe_certified": True,
                },
                {
                    "id": "excel_reconciliation_balance",
                    "layer": "L2",
                    "status": "passed",
                    "probe_certified": True,
                },
            ]
    if soft_findings is None:
        if decision == "warn":
            soft_findings = [
                {
                    "id": "iteration_requested_change_1",
                    "layer": "L3",
                    "severity": "warn",
                    "detail": "Summary Sheet 摊销汇总 — 未剔除 Cancelled 合同",
                    "score_hint": None,
                }
            ]
        else:
            soft_findings = []
    if requested_changes is None:
        if decision == "block":
            requested_changes = [
                {
                    "priority": "high",
                    "area": "Summary Sheet 摊销汇总",
                    "problem": "未剔除状态为 Cancelled 的合同导致总额多计 128.50",
                    "request": "汇总前按 status != 'Cancelled' 过滤明细行",
                    "acceptance_signal": "Summary 与 Detail 差额归零且无公式报错",
                }
            ]
        else:
            requested_changes = []
    return {
        "schema_version": "octagon-verdict-v1",
        "verdict_id": f"vrd_{attempt_id}",
        "attempt_id": attempt_id,
        "decision": decision,
        "decision_reason": decision_reason or f"decision={decision}",
        "provenance": {
            "schema_version": "octagon-attempt-provenance-v1",
            "env_dir_hash": "sha256:abc",
            "task_hash": "sha256:def",
            "agent": "blade-agent",
            "model_verified": "qwen3.8-max",
            "model_integrity": "verified",
            "eval_plan_hash": "sha256:plan",
            "scorer_version": "rubric-v1",
        },
        "hard_gates": hard_gates,
        "soft_findings": soft_findings,
        "requested_changes": requested_changes,
        "diff_vs_baseline": None,
        "replay_cmd": f"octagon replay --verdict vrd_{attempt_id}",
    }


def write_verdict(tmp_path: Path, payload: dict, name: str = "verdict.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def check_args(tmp_path: Path, verdict_path: Path, *extra: str) -> list[str]:
    return [
        "check",
        "--verdict-file",
        str(verdict_path),
        "--ledger-db",
        str(tmp_path / "ledger.sqlite3"),
        "--ledger-jsonl",
        str(tmp_path / "ledger.jsonl"),
        *extra,
    ]


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def query_rows(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM gate_checks ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture
def octagon_server():
    state: dict = {
        "payload": make_verdict(),
        "status": 200,
        "paths": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            state["paths"].append(self.path)
            if state["status"] != 200:
                body = json.dumps({"detail": "not found"}).encode("utf-8")
                self.send_response(state["status"])
            else:
                body = json.dumps(state["payload"], ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------- contract parsing and policy derivation ----------


def test_parse_verdict_accepts_valid_contract_payload():
    verdict = parse_verdict(make_verdict("warn"))
    assert verdict.schema_version == "octagon-verdict-v1"
    assert verdict.decision == "warn"
    assert verdict.provenance.agent == "blade-agent"
    assert verdict.soft_findings[0].id == "iteration_requested_change_1"


def test_parse_verdict_rejects_missing_schema_and_unknown_fields():
    payload = make_verdict()
    payload.pop("schema_version")
    with pytest.raises(GateSourceError, match="schema_version"):
        parse_verdict(payload)

    bad = make_verdict()
    bad["unexpected"] = True
    with pytest.raises(GateSourceError, match="validation"):
        parse_verdict(bad)

    wrong = make_verdict()
    wrong["schema_version"] = "octagon-verdict-v2"
    with pytest.raises(GateSourceError, match="schema_version"):
        parse_verdict(wrong)


def test_load_verdict_file_missing_or_invalid(tmp_path: Path):
    with pytest.raises(GateSourceError, match="unable to read"):
        load_verdict_file(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(GateSourceError, match="not valid JSON"):
        load_verdict_file(broken)


def test_derive_decision_is_defensive():
    certified_fail = {
        "id": "g",
        "layer": "L2",
        "status": "failed",
        "probe_certified": True,
    }
    soft = {
        "id": "s",
        "layer": "L3",
        "severity": "warn",
        "detail": "warn",
    }
    # A payload claiming pass still blocks on a certified failed gate.
    v = parse_verdict(make_verdict("pass", hard_gates=[certified_fail]))
    assert derive_decision(v) == "block"

    # A payload claiming pass with an L3 finding degrades to warn.
    v = parse_verdict(make_verdict("pass", soft_findings=[soft]))
    assert derive_decision(v) == "warn"

    # infra_error has highest priority even with failed certified gates.
    v = parse_verdict(make_verdict("infra_error", hard_gates=[certified_fail]))
    assert derive_decision(v) == "infra_error"

    # Uncertified failed gate cannot hard-block.
    uncertified = dict(certified_fail, probe_certified=False)
    v = parse_verdict(
        make_verdict("warn", hard_gates=[uncertified], soft_findings=[])
    )
    assert derive_decision(v) == "warn"


# ---------- check: layered exit codes ----------


def test_check_pass_exit_0_and_records_ledger(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("pass"))
    rc = main(check_args(tmp_path, verdict_path))
    out = capsys.readouterr()
    assert rc == EXIT_OK
    assert "PASS:" in out.out
    assert out.err == ""

    rows = query_rows(tmp_path / "ledger.sqlite3")
    assert len(rows) == 1
    row = rows[0]
    assert row["decision"] == "pass"
    assert row["mode"] == "enforce"
    assert row["verdict_exit_code"] == 0
    assert row["effective_exit_code"] == 0
    assert row["overridden"] == 0
    assert row["verdict_id"] == "vrd_att_20261218_001"

    jsonl = read_jsonl(tmp_path / "ledger.jsonl")
    assert len(jsonl) == 1
    assert jsonl[0]["decision"] == "pass"
    assert jsonl[0]["verdict"]["schema_version"] == "octagon-verdict-v1"


def test_check_warn_exit_0_with_warning_details(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("warn"))
    rc = main(check_args(tmp_path, verdict_path))
    out = capsys.readouterr()
    assert rc == EXIT_OK
    assert "WARN" in out.out
    assert "needs acknowledgement" in out.out
    assert "iteration_requested_change_1" in out.out
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["decision"] == "warn"
    assert row["effective_exit_code"] == 0


def test_check_block_exit_2_with_failures_and_requested_changes(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("block"))
    rc = main(check_args(tmp_path, verdict_path))
    out = capsys.readouterr()
    assert rc == EXIT_BLOCK
    assert "BLOCK:" in out.err
    assert "excel_reconciliation_balance" in out.err
    assert "probe_certified=true" in out.err
    assert "Sheet 'Summary' row 14 diff = +128.50" in out.err
    assert "Summary Sheet 摊销汇总" in out.err
    assert "过滤明细行" in out.err
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["decision"] == "block"
    assert row["verdict_exit_code"] == EXIT_BLOCK
    assert row["effective_exit_code"] == EXIT_BLOCK


def test_check_infra_error_exit_3_retryable(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("infra_error"))
    rc = main(check_args(tmp_path, verdict_path))
    out = capsys.readouterr()
    assert rc == EXIT_INFRA_ERROR
    assert "INFRA_ERROR" in out.err
    assert "retry" in out.err.lower()
    assert "not an agent failure" in out.err
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["decision"] == "infra_error"
    assert row["verdict_exit_code"] == EXIT_INFRA_ERROR
    assert row["effective_exit_code"] == EXIT_INFRA_ERROR


@pytest.mark.parametrize(
    ("decision", "verdict_exit"),
    [("pass", 0), ("warn", 0), ("block", EXIT_BLOCK), ("infra_error", EXIT_INFRA_ERROR)],
)
def test_check_shadow_mode_always_exit_0(
    tmp_path: Path, capsys, decision: str, verdict_exit: int
):
    verdict_path = write_verdict(tmp_path, make_verdict(decision))
    rc = main(check_args(tmp_path, verdict_path, "--mode", "shadow"))
    out = capsys.readouterr()
    assert rc == EXIT_OK
    combined = out.out + out.err
    assert "SHADOW MODE" in combined
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["mode"] == "shadow"
    assert row["decision"] == decision
    assert row["verdict_exit_code"] == verdict_exit
    assert row["effective_exit_code"] == 0
    record = read_jsonl(tmp_path / "ledger.jsonl")[0]
    assert record["mode"] == "shadow"
    assert record["effective_exit_code"] == 0


# ---------- sources: HTTP and local file ----------


def test_check_fetches_from_http_with_baseline(tmp_path: Path, octagon_server, capsys):
    base_url, state = octagon_server
    state["payload"] = make_verdict("block", attempt_id="att_http_1")
    rc = main(
        [
            "check",
            "--base-url",
            base_url,
            "--attempt-id",
            "att_http_1",
            "--baseline-attempt-id",
            "att_base_0",
            "--ledger-db",
            str(tmp_path / "ledger.sqlite3"),
            "--ledger-jsonl",
            str(tmp_path / "ledger.jsonl"),
        ]
    )
    out = capsys.readouterr()
    assert rc == EXIT_BLOCK
    assert "BLOCK:" in out.err
    assert state["paths"] == [
        "/api/v1/attempts/att_http_1/verdict?baseline_attempt_id=att_base_0"
    ]
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["attempt_id"] == "att_http_1"
    assert row["decision"] == "block"


def test_fetch_verdict_uses_mock_transport():
    import httpx

    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json=make_verdict("pass", attempt_id="att_mock"))

    verdict = fetch_verdict(
        "http://octagon.test/",
        "att_mock",
        "att_base",
        transport=httpx.MockTransport(handler),
    )
    assert verdict.attempt_id == "att_mock"
    assert captured["url"] == (
        "http://octagon.test/api/v1/attempts/att_mock/verdict"
        "?baseline_attempt_id=att_base"
    )


def test_check_http_404_and_invalid_file_are_retryable_infra_error(
    tmp_path: Path, octagon_server, capsys
):
    base_url, state = octagon_server
    state["status"] = 404
    rc = main(
        [
            "check",
            "--base-url",
            base_url,
            "--attempt-id",
            "att_missing",
            "--ledger-db",
            str(tmp_path / "ledger.sqlite3"),
            "--ledger-jsonl",
            str(tmp_path / "ledger.jsonl"),
        ]
    )
    out = capsys.readouterr()
    assert rc == EXIT_INFRA_ERROR
    assert "HTTP 404" in out.err

    # Shadow mode converts the same source failure into exit 0.
    rc_shadow = main(
        [
            "check",
            "--base-url",
            base_url,
            "--attempt-id",
            "att_missing",
            "--mode",
            "shadow",
            "--ledger-db",
            str(tmp_path / "ledger.sqlite3"),
            "--ledger-jsonl",
            str(tmp_path / "ledger.jsonl"),
        ]
    )
    capsys.readouterr()
    assert rc_shadow == EXIT_OK

    # Invalid local verdict schema is also infra_error (retryable), never block.
    bad_path = write_verdict(tmp_path, {"schema_version": "octagon-verdict-v1"})
    rc_bad = main(check_args(tmp_path, bad_path))
    capsys.readouterr()
    assert rc_bad == EXIT_INFRA_ERROR

    rows = query_rows(tmp_path / "ledger.sqlite3")
    assert [row["decision"] for row in rows] == ["infra_error", "infra_error", "infra_error"]
    assert rows[0]["error"]
    assert rows[1]["mode"] == "shadow"
    assert rows[1]["effective_exit_code"] == 0


def test_check_requires_one_valid_source(tmp_path: Path, capsys):
    ledger = [
        "--ledger-db",
        str(tmp_path / "ledger.sqlite3"),
        "--ledger-jsonl",
        str(tmp_path / "ledger.jsonl"),
    ]
    assert main(["check", *ledger]) == EXIT_BLOCK
    capsys.readouterr()
    assert main(["check", "--base-url", "http://x", *ledger]) == EXIT_BLOCK
    capsys.readouterr()
    assert main(["check", "--attempt-id", "att", *ledger]) == EXIT_BLOCK
    capsys.readouterr()
    verdict_path = write_verdict(tmp_path, make_verdict())
    assert (
        main(
            [
                "check",
                "--verdict-file",
                str(verdict_path),
                "--base-url",
                "http://x",
                "--attempt-id",
                "att",
                *ledger,
            ]
        )
        == EXIT_BLOCK
    )
    capsys.readouterr()
    # Rejections happen before ledger creation.
    assert not (tmp_path / "ledger.sqlite3").exists()


# ---------- audited overrides ----------


def test_validate_override_unit():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    grant = validate_override(
        " alice ",
        " hotfix approved ",
        "2026-12-19T00:00:00Z",
        now=now,
    )
    assert grant.by == "alice"
    assert grant.reason == "hotfix approved"
    assert grant.expires == "2026-12-19T00:00:00Z"
    assert grant.expires_at > now

    # Date-only expiry is valid through the end of that UTC day.
    date_grant = validate_override("alice", "ok", "2026-12-18", now=now)
    assert date_grant.expires_at == datetime(
        2026, 12, 18, 23, 59, 59, 999999, tzinfo=timezone.utc
    )

    # Naive timestamp is interpreted as UTC.
    naive_grant = validate_override("alice", "ok", "2026-12-19T08:00:00", now=now)
    assert naive_grant.expires_at == datetime(
        2026, 12, 19, 8, 0, tzinfo=timezone.utc
    )

    with pytest.raises(OverrideError, match="expired"):
        validate_override("alice", "ok", "2026-12-18T11:59:59Z", now=now)
    with pytest.raises(OverrideError, match="expired"):
        validate_override("alice", "ok", "2026-12-18T12:00:00Z", now=now)
    with pytest.raises(OverrideError, match="override-by"):
        validate_override("  ", "ok", "2026-12-19", now=now)
    with pytest.raises(OverrideError, match="override-reason"):
        validate_override("alice", "   ", "2026-12-19", now=now)
    with pytest.raises(OverrideError, match="override-expires"):
        validate_override("alice", "ok", None, now=now)
    with pytest.raises(OverrideError, match="invalid --override-expires"):
        validate_override("alice", "ok", "not-a-date", now=now)


def test_override_allows_block_and_records_audit(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("block"))
    expires = future_iso(2)
    rc = main(
        check_args(
            tmp_path,
            verdict_path,
            "--override-by",
            "alice",
            "--override-reason",
            "Incident #42 hotfix approved by release manager",
            "--override-expires",
            expires,
        )
    )
    out = capsys.readouterr()
    assert rc == EXIT_OK
    assert "OVERRIDE APPLIED" in out.out
    assert "alice" in out.out
    assert "Incident #42" in out.out

    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["decision"] == "block"
    assert row["verdict_exit_code"] == EXIT_BLOCK
    assert row["effective_exit_code"] == 0
    assert row["overridden"] == 1
    assert row["override_by"] == "alice"
    assert row["override_reason"] == "Incident #42 hotfix approved by release manager"
    assert row["override_expires"] == expires

    record = read_jsonl(tmp_path / "ledger.jsonl")[0]
    assert record["overridden"] is True
    assert record["override_by"] == "alice"


@pytest.mark.parametrize(
    ("extra", "expected_error"),
    [
        (
            ["--override-reason", "reason", "--override-expires", "2099-01-01"],
            "override-by",
        ),
        (
            ["--override-by", "alice", "--override-expires", "2099-01-01"],
            "override-reason",
        ),
        (
            ["--override-by", "alice", "--override-reason", "reason"],
            "override-expires",
        ),
        (
            ["--override-by", "  ", "--override-reason", "reason", "--override-expires", "2099-01-01"],
            "override-by",
        ),
        (
            ["--override-by", "alice", "--override-reason", "  ", "--override-expires", "2099-01-01"],
            "override-reason",
        ),
        (
            ["--override-by", "alice", "--override-reason", "reason", "--override-expires", "2000-01-01T00:00:00Z"],
            "expired",
        ),
        (
            ["--override-by", "alice", "--override-reason", "reason", "--override-expires", "not-a-timestamp"],
            "invalid --override-expires",
        ),
    ],
)
def test_invalid_or_expired_override_rejected_fail_closed(
    tmp_path: Path, capsys, extra: list[str], expected_error: str
):
    verdict_path = write_verdict(tmp_path, make_verdict("block"))
    rc = main(check_args(tmp_path, verdict_path, *extra))
    out = capsys.readouterr()
    assert rc == EXIT_BLOCK
    assert "OVERRIDE REJECTED" in out.err
    assert expected_error in out.err
    # Rejected override must not be written to the ledger.
    assert not (tmp_path / "ledger.sqlite3").exists()


def test_shadow_mode_with_invalid_override_still_exit_0(tmp_path: Path, capsys):
    verdict_path = write_verdict(tmp_path, make_verdict("block"))
    rc = main(
        check_args(
            tmp_path,
            verdict_path,
            "--mode",
            "shadow",
            "--override-by",
            "alice",
            "--override-reason",
            "expired",
            "--override-expires",
            "2000-01-01T00:00:00Z",
        )
    )
    out = capsys.readouterr()
    assert rc == EXIT_OK
    assert "override ignored in shadow mode" in out.err
    row = query_rows(tmp_path / "ledger.sqlite3")[0]
    assert row["overridden"] == 0
    assert row["override_by"] is None
    assert row["effective_exit_code"] == 0


# ---------- ledger and stats ----------


def test_ledger_appends_sqlite_and_jsonl(tmp_path: Path):
    ledger = Ledger(tmp_path / "nested" / "ledger.sqlite3", tmp_path / "nested" / "ledger.jsonl")
    for idx, decision in enumerate(["pass", "warn", "block"]):
        ledger.record(
            GateRecord(
                verdict_id=f"vrd_{idx}",
                attempt_id=f"att_{idx}",
                decision=decision,
                decision_reason="r",
                mode="enforce",
                verdict_exit_code={"pass": 0, "warn": 0, "block": 2}[decision],
                effective_exit_code={"pass": 0, "warn": 0, "block": 2}[decision],
            )
        )
    assert len(query_rows(tmp_path / "nested" / "ledger.sqlite3")) == 3
    lines = read_jsonl(tmp_path / "nested" / "ledger.jsonl")
    assert [line["verdict_id"] for line in lines] == ["vrd_0", "vrd_1", "vrd_2"]
    stats = ledger.stats()
    assert stats["total"] == 3
    assert stats["decisions"]["block"] == 1


def test_stats_reports_distribution_and_overrides(tmp_path: Path, capsys):
    db = tmp_path / "ledger.sqlite3"
    jsonl = tmp_path / "ledger.jsonl"

    def run(payload: dict, *extra: str) -> int:
        path = write_verdict(tmp_path, payload, name=f"{payload['verdict_id']}.json")
        return main(
            [
                "check",
                "--verdict-file",
                str(path),
                "--ledger-db",
                str(db),
                "--ledger-jsonl",
                str(jsonl),
                *extra,
            ]
        )

    assert run(make_verdict("pass", attempt_id="a1")) == 0
    assert run(make_verdict("warn", attempt_id="a2")) == 0
    assert run(make_verdict("block", attempt_id="a3")) == 2
    assert run(make_verdict("block", attempt_id="a4"), "--mode", "shadow") == 0
    assert (
        run(
            make_verdict("block", attempt_id="a5"),
            "--override-by",
            "alice",
            "--override-reason",
            "approved",
            "--override-expires",
            future_iso(1),
        )
        == 0
    )
    capsys.readouterr()

    stats = compute_stats(db, jsonl)
    assert stats["total"] == 5
    assert stats["decisions"] == {
        "pass": 1,
        "warn": 1,
        "block": 3,
        "infra_error": 0,
    }
    assert stats["overrides"] == {
        "applied": 1,
        "provided": 1,
        "rate": 0.2,
        "by_actor": {"alice": 1},
        "by_decision": {"block": 1},
    }
    assert stats["modes"] == {"enforce": 4, "shadow": 1}

    # CLI stats --json emits the same structured stats.
    rc = main(
        [
            "stats",
            "--ledger-db",
            str(db),
            "--ledger-jsonl",
            str(jsonl),
            "--json",
        ]
    )
    out = capsys.readouterr()
    assert rc == EXIT_OK
    assert json.loads(out.out) == stats

    rc_human = main(
        [
            "stats",
            "--ledger-db",
            str(db),
            "--ledger-jsonl",
            str(jsonl),
        ]
    )
    human = capsys.readouterr().out
    assert rc_human == EXIT_OK
    assert "Total checks: 5" in human
    assert "pass:        1" in human
    assert "warn:        1" in human
    assert "block:       3" in human
    assert "infra_error: 0" in human
    assert "applied:  1" in human
    assert "alice: 1" in human
    assert "shadow: 1" in human


def test_stats_jsonl_fallback_and_empty_ledger(tmp_path: Path, capsys):
    db = tmp_path / "missing.sqlite3"
    jsonl = tmp_path / "ledger.jsonl"
    ledger = Ledger(tmp_path / "other.sqlite3", jsonl)
    ledger.record(
        GateRecord(
            verdict_id="v1",
            attempt_id="a1",
            decision="infra_error",
            decision_reason="upstream 502",
            mode="shadow",
            verdict_exit_code=3,
            effective_exit_code=0,
        )
    )
    stats = compute_stats(db, jsonl)
    assert stats["total"] == 1
    assert stats["decisions"]["infra_error"] == 1
    assert stats["modes"]["shadow"] == 1

    empty = compute_stats(tmp_path / "nope.sqlite3", tmp_path / "nope.jsonl")
    assert empty["total"] == 0
    assert empty["decisions"] == {
        "pass": 0,
        "warn": 0,
        "block": 0,
        "infra_error": 0,
    }
    assert empty["overrides"]["applied"] == 0
    assert empty["overrides"]["rate"] == 0.0

    rc = main(
        [
            "stats",
            "--ledger-db",
            str(tmp_path / "nope.sqlite3"),
            "--ledger-jsonl",
            str(tmp_path / "nope.jsonl"),
        ]
    )
    human = capsys.readouterr().out
    assert rc == EXIT_OK
    assert "Total checks: 0" in human
