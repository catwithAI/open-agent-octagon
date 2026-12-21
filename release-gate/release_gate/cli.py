"""Command line interface for the standalone release gate."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .gate import (
    EXIT_BLOCK,
    EXIT_CODE_BY_DECISION,
    EXIT_INFRA_ERROR,
    EXIT_OK,
    OVERRIDE_REJECTED_EXIT,
    GateSourceError,
    OverrideDecision,
    OverrideError,
    Verdict,
    derive_decision,
    fetch_verdict,
    load_verdict_file,
    validate_override,
)
from .ledger import GateRecord, Ledger, compute_stats, format_stats

DEFAULT_LEDGER_DB = "octagon-release-gate-ledger.sqlite3"
DEFAULT_LEDGER_JSONL = "octagon-release-gate-ledger.jsonl"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release-gate",
        description=(
            "CI release gate for octagon-verdict-v1: layered exit codes, "
            "shadow mode, audited overrides and a SQLite/JSONL ledger."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser(
        "check",
        help="evaluate a verdict from the Octagon HTTP API or a local verdict.json",
    )
    check.add_argument("--base-url", help="Octagon API base URL, e.g. http://127.0.0.1:8100")
    check.add_argument("--attempt-id", help="attempt id to fetch from the verdict API")
    check.add_argument(
        "--baseline-attempt-id",
        help="optional baseline attempt id passed as ?baseline_attempt_id=...",
    )
    check.add_argument("--verdict-file", help="path to a local octagon-verdict-v1 JSON file")
    check.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP timeout in seconds (default: 15)",
    )
    check.add_argument(
        "--mode",
        choices=("enforce", "shadow"),
        default="enforce",
        help="enforce exits with block/infra codes; shadow always exits 0",
    )
    check.add_argument("--override-by", help="audited override actor (required with override)")
    check.add_argument("--override-reason", help="audited override reason (required)")
    check.add_argument(
        "--override-expires",
        help="override expiry as ISO-8601 date/timestamp in the future (required)",
    )
    check.add_argument(
        "--ledger-db",
        default=DEFAULT_LEDGER_DB,
        help=f"SQLite ledger path (default: {DEFAULT_LEDGER_DB})",
    )
    check.add_argument(
        "--ledger-jsonl",
        default=DEFAULT_LEDGER_JSONL,
        help=f"JSONL ledger path (default: {DEFAULT_LEDGER_JSONL})",
    )

    stats = sub.add_parser("stats", help="summarize decisions and overrides from the ledger")
    stats.add_argument(
        "--ledger-db",
        default=DEFAULT_LEDGER_DB,
        help=f"SQLite ledger path (default: {DEFAULT_LEDGER_DB})",
    )
    stats.add_argument(
        "--ledger-jsonl",
        default=DEFAULT_LEDGER_JSONL,
        help=f"JSONL ledger path fallback (default: {DEFAULT_LEDGER_JSONL})",
    )
    stats.add_argument("--json", action="store_true", dest="as_json", help="emit JSON")
    return parser


def _print_verdict_details(verdict: Verdict, *, stream) -> None:
    failed_gates = [gate for gate in verdict.hard_gates if gate.status == "failed"]
    if failed_gates:
        print("Failed hard gates:", file=stream)
        for gate in failed_gates:
            detail = f": {gate.detail}" if gate.detail else ""
            print(
                f"  - [{gate.layer}] {gate.id} "
                f"(probe_certified={str(gate.probe_certified).lower()}){detail}",
                file=stream,
            )
    if verdict.soft_findings:
        print("Soft findings:", file=stream)
        for finding in verdict.soft_findings:
            print(
                f"  - [{finding.severity}] {finding.id}: {finding.detail}",
                file=stream,
            )
    if verdict.requested_changes:
        print("Requested changes:", file=stream)
        for change in verdict.requested_changes:
            print(
                f"  - [{change.priority}] {change.area}: {change.request} "
                f"(problem: {change.problem}; signal: {change.acceptance_signal})",
                file=stream,
            )


def _emit_verdict_output(
    verdict: Verdict,
    *,
    decision: str,
    mode: str,
    verdict_exit_code: int,
    effective_exit_code: int,
    override: OverrideDecision | None,
    overridden: bool,
) -> None:
    identity = f"{verdict.verdict_id} (attempt {verdict.attempt_id})"
    reason = verdict.decision_reason
    if decision == "pass":
        print(f"PASS: {identity} — {reason}")
    elif decision == "warn":
        print(
            f"WARN (non-blocking, needs acknowledgement): {identity} — {reason}"
        )
        _print_verdict_details(verdict, stream=sys.stdout)
    elif decision == "block":
        print(f"BLOCK: {identity} — {reason}", file=sys.stderr)
        _print_verdict_details(verdict, stream=sys.stderr)
    else:
        print(
            f"INFRA_ERROR (retryable, not an agent failure): {identity} — {reason}",
            file=sys.stderr,
        )
        print(
            "Retry this attempt/pipeline; do not count it as an agent capability failure.",
            file=sys.stderr,
        )

    if overridden and override is not None:
        print(
            f"OVERRIDE APPLIED: {decision} allowed by {override.by} "
            f"until {override.expires} — {override.reason}"
        )
    if mode == "shadow":
        print(
            f"SHADOW MODE: recorded decision={decision} "
            f"(verdict_exit={verdict_exit_code}, effective_exit={effective_exit_code})"
        )


def _run_check(args: argparse.Namespace) -> int:
    verdict_file = args.verdict_file
    base_url = args.base_url
    attempt_id = args.attempt_id

    if verdict_file and (base_url or attempt_id):
        print(
            "ERROR: use either --verdict-file or --base-url with --attempt-id, not both",
            file=sys.stderr,
        )
        return OVERRIDE_REJECTED_EXIT
    if not verdict_file and not (base_url and attempt_id):
        print(
            "ERROR: provide --verdict-file or both --base-url and --attempt-id",
            file=sys.stderr,
        )
        return OVERRIDE_REJECTED_EXIT

    shadow = args.mode == "shadow"

    override: OverrideDecision | None = None
    override_error: str | None = None
    override_requested = any(
        value is not None
        for value in (args.override_by, args.override_reason, args.override_expires)
    )
    if override_requested:
        try:
            override = validate_override(
                args.override_by, args.override_reason, args.override_expires
            )
        except OverrideError as exc:
            override_error = str(exc)
            if not shadow:
                print(f"OVERRIDE REJECTED: {override_error}", file=sys.stderr)
                return OVERRIDE_REJECTED_EXIT
            print(
                f"WARNING: override ignored in shadow mode: {override_error}",
                file=sys.stderr,
            )
            override = None

    ledger = Ledger(args.ledger_db, args.ledger_jsonl)

    try:
        if verdict_file:
            verdict = load_verdict_file(verdict_file)
        else:
            verdict = fetch_verdict(
                base_url,
                attempt_id,
                args.baseline_attempt_id,
                timeout=args.timeout,
            )
    except GateSourceError as exc:
        verdict_exit = EXIT_CODE_BY_DECISION["infra_error"]
        overridden = bool(override is not None)
        effective_exit = (
            EXIT_OK if (shadow or overridden) else verdict_exit
        )
        ledger.record(
            GateRecord(
                verdict_id=None,
                attempt_id=attempt_id,
                decision="infra_error",
                decision_reason=str(exc),
                mode=args.mode,
                verdict_exit_code=verdict_exit,
                effective_exit_code=effective_exit,
                overridden=overridden,
                override_by=override.by if override else None,
                override_reason=override.reason if override else None,
                override_expires=override.expires if override else None,
                error=str(exc),
            )
        )
        print(f"INFRA_ERROR (retryable): {exc}", file=sys.stderr)
        if overridden and override is not None:
            print(
                f"OVERRIDE APPLIED: infra_error allowed by {override.by} "
                f"until {override.expires} — {override.reason}"
            )
        if shadow:
            print(
                f"SHADOW MODE: recorded decision=infra_error "
                f"(verdict_exit={verdict_exit}, effective_exit={effective_exit})"
            )
            return EXIT_OK
        return effective_exit

    decision = derive_decision(verdict)
    verdict_exit = EXIT_CODE_BY_DECISION[decision]
    overridden = bool(override is not None and verdict_exit != EXIT_OK)
    effective_exit = EXIT_OK if (shadow or overridden) else verdict_exit

    ledger.record(
        GateRecord(
            verdict_id=verdict.verdict_id,
            attempt_id=verdict.attempt_id,
            decision=decision,
            decision_reason=verdict.decision_reason,
            mode=args.mode,
            verdict_exit_code=verdict_exit,
            effective_exit_code=effective_exit,
            overridden=overridden,
            override_by=override.by if override else None,
            override_reason=override.reason if override else None,
            override_expires=override.expires if override else None,
            verdict=verdict.model_dump(mode="json"),
        )
    )
    _emit_verdict_output(
        verdict,
        decision=decision,
        mode=args.mode,
        verdict_exit_code=verdict_exit,
        effective_exit_code=effective_exit,
        override=override,
        overridden=overridden,
    )
    return effective_exit


def _run_stats(args: argparse.Namespace) -> int:
    stats = compute_stats(args.ledger_db, args.ledger_jsonl)
    if args.as_json:
        print(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(format_stats(stats))
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return _run_check(args)
    if args.command == "stats":
        return _run_stats(args)
    parser.error(f"unknown command: {args.command}")
    return OVERRIDE_REJECTED_EXIT


if __name__ == "__main__":
    raise SystemExit(main())
