"""L1 确定性归因引擎（零模型成本）。

输入一次完成的 benchmark 结果（``observations[*].treatment`` 内嵌
``EvidenceBundle`` + ``Verdict``）、资产与不可变快照文件树，输出：

- 多模型稳定性矩阵（逐 ``(agent, model)`` 通过率 / 均分 / 耗时 / 成本 / 失败门禁
  / 逐次运行明细）；
- 故障分层标签 ``healthy | inconclusive | weak_model_only | common_failure``；
- 脚本合规性审计（快照自带 ``scripts/*`` 脚本清单与 ``SKILL.md`` 体积估算）；
- 确定性根因初判（``instruction_drift | script_bug | prompt_overload | trigger_miss``），
  每条结论附带可一键跳转 ``kernel/web`` 的证据锚点；
- 版本纵向对比 ``v(n-1) → v(n)``（通过率变化、提升 / 回归模型清单）。

语义不变量（与 ``passport.py`` 完全一致）：

- ``infra_error``（含 ``evidence.failure_kind == "infra"``）永远从能力分母中剔除，
  只单独计入 ``infra_error_runs``，绝不误导作者修改 Skill；
- 成本 / 耗时只用已知值求均值，未结算（``None``）时保持 ``None``，不写偏小假数。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .passport import DECISION_SCORE, effective_decision

#: 标准根因分类（顺序即优先级）。
ATTRIBUTION_CATEGORIES: tuple[str, ...] = (
    "instruction_drift",
    "script_bug",
    "prompt_overload",
    "trigger_miss",
)
CATEGORY_RANK: dict[str, int] = {
    category: index for index, category in enumerate(ATTRIBUTION_CATEGORIES)
}

SEVERITY_RANK: dict[str, int] = {"high": 0, "medium": 1, "low": 2}

#: 快照内脚本路径识别：``scripts/`` 前缀或常见脚本后缀。
SCRIPT_PATH_PREFIX = "scripts/"
SCRIPT_SUFFIXES: tuple[str, ...] = (".py", ".sh", ".js", ".ts")
SKILL_MD_PATH = "SKILL.md"

#: token 估算启发式（≈4 字符 = 1 token）与指令过载阈值。
CHARS_PER_TOKEN = 4
PROMPT_OVERLOAD_TOKEN_THRESHOLD = 3000

#: 脚本 / 命令类失败的确定性特征词。
SCRIPT_ERROR_PATTERN = re.compile(
    r"traceback"
    r"|exit[ _-]?code"
    r"|non[ _-]?zero exit"
    r"|command error"
    r"|script (?:error|exception|failure|failed|crash|bug)"
    r"|missing (?:dependency|module)"
    r"|(?:脚本|命令)(?:报错|异常|失败|崩溃)"
    r"|退出码",
    re.IGNORECASE,
)

#: 根因关键词映射（确定性、可解释；未命中时回落到 ``instruction_drift``）。
SCRIPT_BUG_HINTS: tuple[str, ...] = (
    "traceback",
    "exit code",
    "exit_code",
    "non-zero exit",
    "command error",
    "command failed",
    "script error",
    "script failed",
    "脚本报错",
    "脚本异常",
    "脚本失败",
    "命令报错",
    "退出码",
    "缺依赖",
    "missing dependency",
)
PROMPT_OVERLOAD_HINTS: tuple[str, ...] = (
    "过长",
    "冗长",
    "精简",
    "简化",
    "trim",
    "token",
    "上下文",
    "context",
    "冲突",
    "conflict",
    "指令过载",
    "too long",
    "verbose",
    "overload",
)
TRIGGER_MISS_HINTS: tuple[str, ...] = (
    "触发",
    "trigger",
    "frontmatter",
    "description",
    "未加载",
    "未读到",
    "未识别",
    "未匹配",
    "not triggered",
    "missed",
)


# ---------- small helpers ---------------------------------------------------


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _average(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return _round(sum(values) / len(values))


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _dedupe(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _run_url(kernel_web_base_url: str, run_id: Any) -> str | None:
    if not kernel_web_base_url or not run_id:
        return None
    return f"{kernel_web_base_url.rstrip('/')}/runs/{run_id}"


def _normalize_benchmark(benchmark: Mapping[str, Any]) -> Mapping[str, Any]:
    """允许调用方既传完整 benchmark record，也直接传 ``result``。"""
    if not benchmark.get("observations") and isinstance(
        benchmark.get("result"), Mapping
    ):
        return benchmark["result"]
    return benchmark


# ---------- observation / model aggregation --------------------------------


def _analyze_observation(observation: Mapping[str, Any]) -> dict[str, Any] | None:
    treatment = observation.get("treatment")
    if not isinstance(treatment, Mapping):
        return None
    evidence = _mapping(treatment.get("evidence"))
    verdict = _mapping(treatment.get("verdict"))
    decision = effective_decision(verdict, evidence)
    gates: list[dict[str, Any]] = []
    for gate in verdict.get("hard_gates") or []:
        if not isinstance(gate, Mapping):
            continue
        gates.append(
            {
                "id": str(gate.get("id") or "unnamed_gate"),
                "layer": gate.get("layer"),
                "status": gate.get("status"),
                "detail": gate.get("detail"),
            }
        )
    cost = _mapping(evidence.get("cost"))
    return {
        "agent": str(observation.get("agent") or ""),
        "model": str(observation.get("model") or ""),
        "repeat": int(observation.get("repeat") or 0),
        "run_id": treatment.get("run_id") or evidence.get("run_id"),
        "attempt_id": (
            treatment.get("attempt_id")
            or evidence.get("attempt_id")
            or verdict.get("attempt_id")
        ),
        "verdict_id": verdict.get("verdict_id"),
        "decision": decision,
        "decision_reason": verdict.get("decision_reason"),
        "failure_kind": evidence.get("failure_kind"),
        "execution_status": evidence.get("execution_status"),
        "gates": gates,
        "cost_usd": _number(cost.get("total_usd")),
        "duration_seconds": _number(cost.get("duration_seconds")),
        "soft_findings": [
            dict(item)
            for item in (verdict.get("soft_findings") or [])
            if isinstance(item, Mapping)
        ],
        "requested_changes": [
            dict(item)
            for item in (verdict.get("requested_changes") or [])
            if isinstance(item, Mapping)
        ],
    }


def _compatibility(records: Sequence[Mapping[str, Any]]) -> str:
    capability = [r for r in records if r["decision"] != "infra_error"]
    if not capability:
        return "unknown"
    decisions = [r["decision"] for r in capability]
    if all(decision == "pass" for decision in decisions):
        return "full"
    if all(decision == "block" for decision in decisions):
        return "none"
    return "partial"


def _failed_gates(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for record in records:
        if record["decision"] in ("pass", "infra_error"):
            continue
        for gate in record["gates"]:
            if gate["status"] == "passed":
                continue
            entry = stats.setdefault(
                gate["id"],
                {
                    "id": gate["id"],
                    "count": 0,
                    "layer": gate["layer"],
                    "sample_detail": None,
                },
            )
            entry["count"] += 1
            if entry["layer"] is None and gate["layer"] is not None:
                entry["layer"] = gate["layer"]
            if entry["sample_detail"] is None and gate["detail"]:
                entry["sample_detail"] = gate["detail"]
    return sorted(
        stats.values(), key=lambda entry: (-entry["count"], str(entry["layer"]), entry["id"])
    )


def _aggregate_model(
    agent: str,
    model: str,
    records: Sequence[Mapping[str, Any]],
    kernel_web_base_url: str,
) -> dict[str, Any]:
    total_runs = len(records)
    capability = [r for r in records if r["decision"] != "infra_error"]
    capability_runs = len(capability)
    passed_runs = sum(1 for r in capability if r["decision"] == "pass")
    infra_error_runs = total_runs - capability_runs
    pass_rate = _round(passed_runs / capability_runs) if capability_runs else None
    avg_score = (
        _round(
            sum(DECISION_SCORE[r["decision"]] for r in capability) / capability_runs
        )
        if capability_runs
        else None
    )
    durations = [
        float(r["duration_seconds"])
        for r in records
        if r["duration_seconds"] is not None
    ]
    costs = [float(r["cost_usd"]) for r in records if r["cost_usd"] is not None]
    runs = [
        {
            "repeat": record["repeat"],
            "run_id": record["run_id"],
            "attempt_id": record["attempt_id"],
            "verdict_id": record["verdict_id"],
            "decision": record["decision"],
            "decision_reason": record["decision_reason"],
            "duration_seconds": record["duration_seconds"],
            "cost_usd": record["cost_usd"],
            "kernel_run_url": _run_url(kernel_web_base_url, record["run_id"]),
        }
        for record in sorted(records, key=lambda r: r["repeat"])
    ]
    return {
        "agent": agent,
        "model": model,
        "compatibility": _compatibility(records),
        "total_runs": total_runs,
        "capability_runs": capability_runs,
        "passed_runs": passed_runs,
        "failed_runs": capability_runs - passed_runs,
        "infra_error_runs": infra_error_runs,
        "pass_rate": pass_rate,
        "avg_decision_score": avg_score,
        "avg_duration_seconds": _average(durations),
        "avg_cost_usd": _average(costs),
        "failed_gates": _failed_gates(records),
        "runs": runs,
        "delta_vs_previous": None,
    }


def _aggregate_overall(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total_runs = len(records)
    capability = [r for r in records if r["decision"] != "infra_error"]
    capability_runs = len(capability)
    passed_runs = sum(1 for r in capability if r["decision"] == "pass")
    infra_error_runs = total_runs - capability_runs
    durations = [
        float(r["duration_seconds"])
        for r in records
        if r["duration_seconds"] is not None
    ]
    costs = [float(r["cost_usd"]) for r in records if r["cost_usd"] is not None]
    return {
        "total_runs": total_runs,
        "capability_runs": capability_runs,
        "passed_runs": passed_runs,
        "failed_runs": capability_runs - passed_runs,
        "infra_error_runs": infra_error_runs,
        "pass_rate": _round(passed_runs / capability_runs) if capability_runs else None,
        "avg_decision_score": (
            _round(
                sum(DECISION_SCORE[r["decision"]] for r in capability) / capability_runs
            )
            if capability_runs
            else None
        ),
        "avg_duration_seconds": _average(durations),
        "avg_cost_usd": _average(costs),
    }


def _failure_tier(
    summary: Mapping[str, Any], models: Sequence[Mapping[str, Any]]
) -> str:
    if summary["capability_runs"] == 0:
        return "inconclusive"
    if summary["failed_runs"] == 0:
        return "healthy"
    passing = [
        entry
        for entry in models
        if entry["capability_runs"] > 0 and entry["failed_runs"] == 0
    ]
    failing = [entry for entry in models if entry["failed_runs"] > 0]
    if passing and failing:
        return "weak_model_only"
    return "common_failure"


# ---------- script audit ----------------------------------------------------


def _script_audit(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    content = _mapping(snapshot.get("content"))
    declared: list[str] = []
    skill_md_chars = 0
    files = content.get("files")
    for entry in files if isinstance(files, list) else []:
        if not isinstance(entry, Mapping):
            continue
        path = str(entry.get("path") or "").strip()
        if not path:
            continue
        if path == SKILL_MD_PATH:
            text = entry.get("content")
            if isinstance(text, str):
                skill_md_chars = len(text)
        if path.startswith(SCRIPT_PATH_PREFIX) or path.lower().endswith(
            SCRIPT_SUFFIXES
        ):
            declared.append(path)
    declared = sorted(set(declared))
    estimated_tokens = (
        skill_md_chars + CHARS_PER_TOKEN - 1
    ) // CHARS_PER_TOKEN
    return {
        "declared_scripts": declared,
        "skill_md_chars": skill_md_chars,
        "estimated_skill_tokens": estimated_tokens,
    }


# ---------- deterministic attributions -------------------------------------


def _anchor(record: Mapping[str, Any], kernel_web_base_url: str) -> dict[str, Any]:
    return {
        "agent": record["agent"],
        "model": record["model"],
        "run_id": record["run_id"],
        "attempt_id": record["attempt_id"],
        "kernel_run_url": _run_url(kernel_web_base_url, record["run_id"]),
    }


def _anchor_key(anchor: Mapping[str, Any]) -> tuple[Any, ...]:
    return (anchor.get("agent"), anchor.get("model"), anchor.get("attempt_id"))


def _merge_attribution(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    if SEVERITY_RANK[incoming["severity"]] < SEVERITY_RANK[existing["severity"]]:
        existing["severity"] = incoming["severity"]
    existing["affected_models"] = _dedupe(
        list(existing["affected_models"]) + list(incoming["affected_models"])
    )
    existing["gate_ids"] = sorted(
        set(existing["gate_ids"]) | set(incoming["gate_ids"])
    )
    seen = {_anchor_key(anchor) for anchor in existing["evidence_anchors"]}
    for anchor in incoming["evidence_anchors"]:
        if _anchor_key(anchor) not in seen:
            existing["evidence_anchors"].append(anchor)
            seen.add(_anchor_key(anchor))
    if incoming["detail"] and incoming["detail"] not in existing["detail"]:
        existing["detail"] = (
            f"{existing['detail']}；{incoming['detail']}"
            if existing["detail"]
            else incoming["detail"]
        )
    if not existing["suggestion"]:
        existing["suggestion"] = incoming["suggestion"]
    if not existing["acceptance_signal"]:
        existing["acceptance_signal"] = incoming["acceptance_signal"]


def _merge_by_category(items: list[dict[str, Any]], item: dict[str, Any]) -> None:
    for existing in items:
        if existing["category"] == item["category"]:
            _merge_attribution(existing, item)
            return
    items.append(item)


def _classify_feedback(*parts: Any) -> str:
    text = " ".join(str(part) for part in parts if part).lower()
    if SCRIPT_ERROR_PATTERN.search(text):
        return "script_bug"
    if any(hint in text for hint in SCRIPT_BUG_HINTS):
        return "script_bug"
    if any(hint in text for hint in PROMPT_OVERLOAD_HINTS):
        return "prompt_overload"
    if any(hint in text for hint in TRIGGER_MISS_HINTS):
        return "trigger_miss"
    return "instruction_drift"


def _severity_from(value: Any, default: str = "medium") -> str:
    text = str(value or "").strip().lower()
    if text in ("high", "error", "critical", "block", "blocking", "fatal"):
        return "high"
    if text in ("low", "info", "minor", "notice"):
        return "low"
    return default


def _run_gate_ids(record: Mapping[str, Any]) -> list[str]:
    return [
        gate["id"] for gate in record["gates"] if gate["status"] != "passed"
    ]


def _feedback_attributions(
    groups: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    kernel_web_base_url: str,
) -> list[dict[str, Any]]:
    """聚合 failed/warned 观测的 ``requested_changes`` 与 ``soft_findings``。"""
    keyed: dict[tuple[Any, ...], dict[str, Any]] = {}
    order: list[tuple[Any, ...]] = []

    def upsert(key: tuple[Any, ...], incoming: dict[str, Any]) -> None:
        if key not in keyed:
            keyed[key] = incoming
            order.append(key)
        else:
            _merge_attribution(keyed[key], incoming)

    for (agent, model), records in groups.items():
        for record in records:
            if record["decision"] not in ("warn", "block"):
                continue
            anchors = [_anchor(record, kernel_web_base_url)]
            gate_ids = _run_gate_ids(record)
            for change in record["requested_changes"]:
                area = str(change.get("area") or "").strip()
                problem = str(change.get("problem") or "").strip()
                request = str(change.get("request") or "").strip()
                acceptance = str(change.get("acceptance_signal") or "").strip()
                key = ("requested_change", area or problem, problem or area)
                upsert(
                    key,
                    {
                        "category": _classify_feedback(area, problem, request),
                        "severity": _severity_from(change.get("priority")),
                        "title": area or "待修改项",
                        "detail": problem or request,
                        "affected_models": [model],
                        "gate_ids": sorted(set(gate_ids)),
                        "evidence_anchors": anchors,
                        "suggestion": request,
                        "acceptance_signal": acceptance,
                    },
                )
            for finding in record["soft_findings"]:
                finding_id = str(finding.get("id") or "").strip()
                layer = str(finding.get("layer") or "").strip()
                detail = str(finding.get("detail") or "").strip()
                key = ("soft_finding", finding_id, layer)
                upsert(
                    key,
                    {
                        "category": _classify_feedback(finding_id, detail),
                        "severity": _severity_from(finding.get("severity")),
                        "title": (
                            f"{layer} 软发现：{finding_id}"
                            if finding_id
                            else f"{layer or 'L3'} 软发现"
                        ),
                        "detail": detail,
                        "affected_models": [model],
                        "gate_ids": sorted(set(gate_ids)),
                        "evidence_anchors": anchors,
                        "suggestion": "按软发现建议优化对应章节，复测确认告警消失",
                        "acceptance_signal": "",
                    },
                )
    return [keyed[key] for key in order]


def _weak_model_attribution(
    models: Sequence[Mapping[str, Any]],
    groups: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    kernel_web_base_url: str,
) -> dict[str, Any] | None:
    passing = [
        entry
        for entry in models
        if entry["capability_runs"] > 0 and entry["failed_runs"] == 0
    ]
    failing = [entry for entry in models if entry["failed_runs"] > 0]
    if not passing or not failing:
        return None

    gate_ids = sorted({gate["id"] for entry in failing for gate in entry["failed_gates"]})
    anchors: list[dict[str, Any]] = []
    for entry in failing:
        failed_runs = [
            record
            for record in groups[(entry["agent"], entry["model"])]
            if record["decision"] not in ("pass", "infra_error")
        ]
        if failed_runs:
            anchors.append(_anchor(failed_runs[0], kernel_web_base_url))

    passing_text = "、".join(
        f"{entry['model']}（{entry['passed_runs']}/{entry['capability_runs']}）"
        for entry in passing
    )
    failing_text = "、".join(
        f"{entry['model']}（{entry['passed_runs']}/{entry['capability_runs']}）"
        for entry in failing
    )
    detail = f"强模型 {passing_text} 全部通过，弱模型 {failing_text} 存在失败"
    if gate_ids:
        detail += f"；失败硬门禁：{', '.join(gate_ids)}"
    return {
        "category": "instruction_drift",
        "severity": "high",
        "title": "弱模型专属失败：强模型稳定通过，弱模型偶发翻车",
        "detail": detail,
        "affected_models": _dedupe([entry["model"] for entry in failing]),
        "gate_ids": gate_ids,
        "evidence_anchors": anchors,
        "suggestion": (
            "把关键步骤从「靠模型自觉」下沉为确定性脚本 / 强制 Checklist，"
            "在 SKILL.md 中加入显式完成门禁与失败立即重试约束。"
        ),
        "acceptance_signal": (
            f"弱模型（{'、'.join(entry['model'] for entry in failing)}）复测 repeats 全部通过"
            + (f" 且 {', '.join(gate_ids)} 全部 passed" if gate_ids else "")
            + f"；强模型（{'、'.join(entry['model'] for entry in passing)}）保持 100% 通过"
        ),
    }


def _script_bug_attribution(
    groups: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    kernel_web_base_url: str,
) -> dict[str, Any] | None:
    affected: list[str] = []
    gate_ids: set[str] = set()
    anchors: list[dict[str, Any]] = []
    samples: list[str] = []
    for (_agent, model), records in groups.items():
        for record in records:
            if record["decision"] in ("pass", "infra_error"):
                continue
            texts = [str(record["decision_reason"] or "")]
            for gate in record["gates"]:
                if gate["status"] == "passed":
                    continue
                samples_gate = str(gate["detail"] or "")
                texts.append(samples_gate)
                if samples_gate and SCRIPT_ERROR_PATTERN.search(samples_gate):
                    gate_ids.add(gate["id"])
            if any(SCRIPT_ERROR_PATTERN.search(text) for text in texts):
                if model not in affected:
                    affected.append(model)
                anchors.append(_anchor(record, kernel_web_base_url))
                detail = next(
                    (text for text in texts if text and SCRIPT_ERROR_PATTERN.search(text)),
                    "",
                )
                if detail and detail not in samples:
                    samples.append(detail)
    if not affected:
        return None
    detail = "失败详情指向脚本 / 命令执行异常：" + "；".join(samples)
    return {
        "category": "script_bug",
        "severity": "high",
        "title": "Skill 自带脚本 / 命令执行报错",
        "detail": detail,
        "affected_models": affected,
        "gate_ids": sorted(gate_ids),
        "evidence_anchors": anchors,
        "suggestion": (
            "修复脚本容错与清晰报错信息（参数兼容、缺依赖、异常未处理），"
            "让弱模型遇到异常也能按报错提示自愈或重试。"
        ),
        "acceptance_signal": "复测中脚本零非零退出（exit code 0）且相关硬门禁全部 passed",
    }


def _prompt_overload_attribution(
    summary: Mapping[str, Any],
    models: Sequence[Mapping[str, Any]],
    audit: Mapping[str, Any],
    groups: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    kernel_web_base_url: str,
) -> dict[str, Any] | None:
    tokens = int(audit.get("estimated_skill_tokens") or 0)
    if tokens <= PROMPT_OVERLOAD_TOKEN_THRESHOLD or summary["failed_runs"] == 0:
        return None
    failing = [entry for entry in models if entry["failed_runs"] > 0]
    anchors: list[dict[str, Any]] = []
    for entry in failing:
        failed_runs = [
            record
            for record in groups[(entry["agent"], entry["model"])]
            if record["decision"] not in ("pass", "infra_error")
        ]
        if failed_runs:
            anchors.append(_anchor(failed_runs[0], kernel_web_base_url))
    return {
        "category": "prompt_overload",
        "severity": "medium",
        "title": f"SKILL.md 指令过载：约 {tokens} tokens",
        "detail": (
            f"SKILL.md 约 {tokens} tokens（阈值 {PROMPT_OVERLOAD_TOKEN_THRESHOLD}），"
            f"长示例 / 堆砌规则会稀释弱模型注意力；当前矩阵存在 "
            f"{summary['failed_runs']} 次能力失败"
        ),
        "affected_models": _dedupe([entry["model"] for entry in failing]),
        "gate_ids": [],
        "evidence_anchors": anchors,
        "suggestion": (
            "精简 SKILL.md 主指令，把长示例拆到按需读取的 references/，"
            "消除冲突条款并把硬约束前移到开头。"
        ),
        "acceptance_signal": (
            f"SKILL.md 精简到 {PROMPT_OVERLOAD_TOKEN_THRESHOLD} tokens 以内，"
            "弱模型复测稳定通过且强模型零回归"
        ),
    }


def _attributions(
    *,
    summary: Mapping[str, Any],
    models: Sequence[Mapping[str, Any]],
    groups: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    audit: Mapping[str, Any],
    kernel_web_base_url: str,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    tier = summary["failure_tier"]
    if tier == "weak_model_only":
        item = _weak_model_attribution(models, groups, kernel_web_base_url)
        if item is not None:
            items.append(item)

    for item in _feedback_attributions(groups, kernel_web_base_url):
        # ``_feedback_attributions`` 已按 area/problem 或软发现 id 去重，逐条保留。
        items.append(item)

    script_item = _script_bug_attribution(groups, kernel_web_base_url)
    if script_item is not None:
        _merge_by_category(items, script_item)

    overload_item = _prompt_overload_attribution(
        summary, models, audit, groups, kernel_web_base_url
    )
    if overload_item is not None:
        _merge_by_category(items, overload_item)

    return sorted(
        items,
        key=lambda item: (
            SEVERITY_RANK.get(item["severity"], len(SEVERITY_RANK)),
            CATEGORY_RANK.get(item["category"], len(CATEGORY_RANK)),
            item["title"],
        ),
    )


# ---------- version comparison ---------------------------------------------


def _previous_delta(
    entry: Mapping[str, Any],
    previous_entry: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if previous_entry is None:
        return None
    previous_pass_rate = previous_entry["pass_rate"]
    pass_rate_delta = None
    if entry["pass_rate"] is not None and previous_pass_rate is not None:
        pass_rate_delta = _round(entry["pass_rate"] - previous_pass_rate)
    return {
        "previous_passed_runs": previous_entry["passed_runs"],
        # 与 pass_rate 同分母（能力运行数，已剔除 infra_error），保证自洽。
        "previous_total_runs": previous_entry["capability_runs"],
        "previous_pass_rate": previous_pass_rate,
        "pass_rate_delta": pass_rate_delta,
        "regressed": bool(
            pass_rate_delta is not None and pass_rate_delta < 0
        ),
    }


def _version_comparison(
    *,
    previous_benchmark: Mapping[str, Any],
    models: Sequence[Mapping[str, Any]],
    previous_models: Sequence[Mapping[str, Any]],
    summary: Mapping[str, Any],
    previous_summary: Mapping[str, Any],
) -> dict[str, Any]:
    previous_by_key = {
        (entry["agent"], entry["model"]): entry for entry in previous_models
    }
    improved: list[str] = []
    regressed: list[str] = []
    for entry in models:
        previous_entry = previous_by_key.get((entry["agent"], entry["model"]))
        if previous_entry is None:
            continue
        if entry["pass_rate"] is None or previous_entry["pass_rate"] is None:
            continue
        if entry["pass_rate"] > previous_entry["pass_rate"]:
            improved.append(entry["model"])
        elif entry["pass_rate"] < previous_entry["pass_rate"]:
            regressed.append(entry["model"])
    pass_rate_delta = None
    if summary["pass_rate"] is not None and previous_summary["pass_rate"] is not None:
        pass_rate_delta = _round(summary["pass_rate"] - previous_summary["pass_rate"])
    return {
        "previous_benchmark_id": previous_benchmark.get("benchmark_id"),
        "previous_snapshot_hash": previous_benchmark.get("snapshot_hash"),
        "pass_rate_delta": pass_rate_delta,
        "improved_models": _dedupe(improved),
        "regressed_models": _dedupe(regressed),
    }


# ---------- public builder --------------------------------------------------


def build_benchmark_diagnosis(
    *,
    benchmark: dict[str, Any],
    asset: dict[str, Any],
    snapshot: dict[str, Any],
    previous_benchmark: dict[str, Any] | None = None,
    kernel_web_base_url: str = "",
) -> dict[str, Any]:
    """从一次完成的 benchmark 生成 L1 确定性归因报告（纯函数、零模型成本）。"""
    current = _normalize_benchmark(benchmark or {})
    observations = [
        observation
        for observation in (current.get("observations") or [])
        if isinstance(observation, Mapping)
    ]
    records = [
        record
        for record in (_analyze_observation(observation) for observation in observations)
        if record is not None
    ]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault((record["agent"], record["model"]), []).append(record)

    models = [
        _aggregate_model(agent, model, groups[(agent, model)], kernel_web_base_url)
        for agent, model in sorted(groups)
    ]
    summary = _aggregate_overall(records)
    summary["failure_tier"] = _failure_tier(summary, models)
    summary["stable_models"] = _dedupe(
        [entry["model"] for entry in models if entry["compatibility"] == "full"]
    )
    summary["partial_models"] = _dedupe(
        [entry["model"] for entry in models if entry["compatibility"] == "partial"]
    )
    summary["failing_models"] = _dedupe(
        [entry["model"] for entry in models if entry["compatibility"] == "none"]
    )
    summary["unknown_models"] = _dedupe(
        [entry["model"] for entry in models if entry["compatibility"] == "unknown"]
    )

    # ----- 版本纵向对比（v(n-1) → v(n)） -----
    version_comparison: dict[str, Any] | None = None
    if previous_benchmark is not None:
        previous = _normalize_benchmark(previous_benchmark)
        previous_records = [
            record
            for record in (
                _analyze_observation(observation)
                for observation in (previous.get("observations") or [])
                if isinstance(observation, Mapping)
            )
            if record is not None
        ]
        previous_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for record in previous_records:
            previous_groups.setdefault(
                (record["agent"], record["model"]), []
            ).append(record)
        previous_models = [
            _aggregate_model(agent, model, previous_groups[(agent, model)], "")
            for agent, model in sorted(previous_groups)
        ]
        previous_summary = _aggregate_overall(previous_records)
        previous_by_key = {
            (entry["agent"], entry["model"]): entry for entry in previous_models
        }
        for entry in models:
            entry["delta_vs_previous"] = _previous_delta(
                entry, previous_by_key.get((entry["agent"], entry["model"]))
            )
        version_comparison = _version_comparison(
            previous_benchmark=previous,
            models=models,
            previous_models=previous_models,
            summary=summary,
            previous_summary=previous_summary,
        )

    audit = _script_audit(snapshot or {})

    return {
        "benchmark_id": current.get("benchmark_id"),
        "status": current.get("status") or "completed",
        "mode": current.get("mode") or "stability",
        "asset": {
            "studio_asset_id": asset.get("id"),
            "kind": asset.get("kind"),
            "asset_id": asset.get("asset_id"),
            "name": asset.get("name"),
        },
        "snapshot_hash": current.get("snapshot_hash") or snapshot.get("snapshot_hash"),
        "parent_benchmark_id": current.get("parent_benchmark_id"),
        "kernel_web_base_url": kernel_web_base_url,
        "summary": summary,
        "models": models,
        "script_audit": audit,
        "attributions": _attributions(
            summary=summary,
            models=models,
            groups=groups,
            audit=audit,
            kernel_web_base_url=kernel_web_base_url,
        ),
        "version_comparison": version_comparison,
    }


__all__ = [
    "ATTRIBUTION_CATEGORIES",
    "PROMPT_OVERLOAD_TOKEN_THRESHOLD",
    "SCRIPT_ERROR_PATTERN",
    "build_benchmark_diagnosis",
]