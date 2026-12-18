#!/usr/bin/env python3
"""CI 探针认证入口：校验所有带 ``probes/manifest.yaml`` 的 env。

用法::

    python scripts/verify_probes.py --envs-path ./envs

全部探针通过且所有评分维度 ``probe_certified=true`` 时 exit 0；任一失败
exit 1，并在 stderr 打印失败明细，stdout 始终输出机器可消费的 JSON 报告。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.probes import ProbeReport, verify_env_probes  # noqa: E402


def discover_env_dirs(envs_path: Path, selected: list[str] | None = None) -> list[Path]:
    if not envs_path.is_dir():
        return []
    envs = [
        child
        for child in sorted(envs_path.iterdir())
        if child.is_dir() and (child / "probes" / "manifest.yaml").is_file()
    ]
    if selected:
        wanted = set(selected)
        envs = [env for env in envs if env.name in wanted]
    return envs


def _failure_details(report: ProbeReport) -> list[str]:
    failures: list[str] = []
    for probe in report.probes:
        if probe.ok:
            continue
        reason = "; ".join(probe.errors) or "未知失败"
        failures.append(
            f"[{report.env_name}] probe {probe.id}: {reason} "
            f"(expected_pass={probe.expected_pass}, "
            f"expected_failed_dims={probe.expected_failed_dims}, "
            f"actual_failed_dims={probe.actual_failed_dims}, "
            f"score_total={probe.score_total})"
        )
    for dim in report.dimensions.values():
        if dim.probe_certified:
            continue
        failures.append(
            f"[{report.env_name}] dimension {dim.dimension}: "
            f"probe_certified=false ({dim.detail})"
        )
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify known-good / known-bad Probe samples for Octagon envs."
    )
    parser.add_argument(
        "--envs-path",
        default=None,
        help="包含各 env 目录的根路径（默认优先 ./envs，否则 ../envs）",
    )
    parser.add_argument(
        "--env",
        action="append",
        dest="envs",
        default=None,
        help="只校验指定 env 名称；可重复传入",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="可选：将 JSON 报告另存到指定文件",
    )
    args = parser.parse_args(argv)

    if args.envs_path is not None:
        envs_path = Path(args.envs_path).resolve()
    elif Path("./envs").is_dir():
        envs_path = Path("./envs").resolve()
    elif Path("../envs").is_dir():
        envs_path = Path("../envs").resolve()
    else:
        envs_path = Path("./envs").resolve()
    env_dirs = discover_env_dirs(envs_path, args.envs)

    reports: list[ProbeReport] = []
    failures: list[str] = []
    if not env_dirs:
        failures.append(
            f"未在 {envs_path} 下找到任何带 probes/manifest.yaml 的 env"
        )
    for env_dir in env_dirs:
        try:
            report = verify_env_probes(env_dir)
        except Exception as exc:  # noqa: BLE001 - CLI 汇总错误后 exit 1
            failures.append(f"[{env_dir.name}] 执行探针认证异常: {exc}")
            continue
        reports.append(report)
        failures.extend(_failure_details(report))

    payload: dict[str, Any] = {
        "schema_version": "octagon-probe-report-v1",
        "envs_path": str(envs_path),
        "ok": bool(reports) and not failures,
        "summary": {
            "envs": len(reports),
            "probes": sum(len(r.probes) for r in reports),
            "probes_failed": sum(
                1 for r in reports for p in r.probes if not p.ok
            ),
            "dimensions": sum(len(r.dimensions) for r in reports),
            "dimensions_certified": sum(
                1
                for r in reports
                for d in r.dimensions.values()
                if d.probe_certified
            ),
        },
        "reports": [r.to_dict() for r in reports],
        "failures": failures,
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if failures:
        print("\nProbe verification failed:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
