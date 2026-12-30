"""CLI entrypoint for octagon-app-audit."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .db import AuditStore
from .models import AuditTarget
from .report import render_markdown
from .runner import new_audit_id, run_audit


def cmd_run(args: argparse.Namespace) -> int:
    target_path = Path(args.target)
    if not target_path.is_file():
        print(f"Target file not found: {target_path}", file=sys.stderr)
        return 3
    raw = json.loads(target_path.read_text(encoding="utf-8"))
    target = AuditTarget.model_validate(raw)
    if args.no_browser:
        target.run_browser = False
    if args.no_api:
        target.run_api_redteam = False
    if args.no_static:
        target.run_static = False

    audit_id = new_audit_id()
    out_dir = Path(args.out) if args.out else Path("data/reports") / audit_id
    report = run_audit(target, out_dir=out_dir, audit_id=audit_id)

    if args.db:
        AuditStore(args.db).save(report)

    print(render_markdown(report))
    print(f"报告已写入：{out_dir.resolve()}")
    if args.gate:
        if report.grade == "ERR":
            return 3
        return 0 if report.grade in ("A", "B") else 2
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    from .resolvers.blade_agent import resolve_blade_agent_chat

    try:
        result = resolve_blade_agent_chat(
            args.chat_url,
            args.auth or "",
            snapshots_root=args.snapshots_dir,
        )
    except ValueError as exc:
        print(f"Resolve failed: {exc}", file=sys.stderr)
        return 2
    payload = result.target.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app

    app = create_app(db_path=args.db, artifacts_root=args.reports_dir)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app-audit", description="Octagon software factory artifact auditor")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run black-box audit against a target JSON spec")
    p_run.add_argument("target", help="Path to target JSON file")
    p_run.add_argument("--out", help="Output directory for JSON/MD/HTML/Verdict reports")
    p_run.add_argument("--db", default="data/app-audit.db", help="SQLite DB path to persist audit history")
    p_run.add_argument("--no-browser", action="store_true", help="Skip Playwright browser crawl probe")
    p_run.add_argument("--no-api", action="store_true", help="Skip cross-role API red-team probe")
    p_run.add_argument("--no-static", action="store_true", help="Skip static source probe")
    p_run.add_argument("--gate", action="store_true", help="Exit 2 on Grade C/D (CI release-gate mode)")
    p_run.set_defaults(func=cmd_run)

    p_serve = sub.add_parser("serve", help="Start standalone FastAPI server")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8040)
    p_serve.add_argument("--db", default="data/app-audit.db")
    p_serve.add_argument("--reports-dir", default="data/reports")
    p_serve.set_defaults(func=cmd_serve)

    p_resolve = sub.add_parser(
        "resolve", help="Resolve a Blade Agent chat URL into an AuditTarget JSON"
    )
    p_resolve.add_argument("chat_url", help="Blade Agent chat URL")
    p_resolve.add_argument("--auth", default="", help="Cookie / blade_token / Bearer token")
    p_resolve.add_argument("--out", help="Write resolved AuditTarget JSON to this path")
    p_resolve.add_argument("--snapshots-dir", default="data/snapshots")
    p_resolve.set_defaults(func=cmd_resolve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
