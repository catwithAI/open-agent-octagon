"""SkillPassport 生成器。

输入：同一资产快照在矩阵目标上的成对压测观测（无 Skill 对照组 control vs
加载 Skill 实验组 treatment），每组包含完整 ``EvidenceBundle`` 与 ``Verdict``。

输出：对齐 blade-hub 消费的只读、版本化 ``SkillPassport`` JSON，包含：
- 资产身份（kind / asset_id / snapshot_hash / revision）与评测矩阵（RunSpec hash）；
- 净增益（通过率、决策分、硬门禁通过率、成本/耗时增量）；
- 多 Agent / 多模型兼容矩阵；
- 已知失效边界（硬门禁失败、软告警、回归、infra_error）；
- 证据引用（provenance 四锚、ATIF、artifacts hash、wire coverage、成本）；
- 摘要裁决（pass / warn / block / infra_error）与门禁动作、过期时间、hash 与签名。
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from .db import canonical_json, sha256_prefixed, utc_now

PASSPORT_SCHEMA_VERSION = "blade-hub-skill-passport-v1"
GENERATOR_NAME = "octagon-skill-studio"
GENERATOR_VERSION = "0.1.0"
DEFAULT_TTL_DAYS = 90

DECISION_SCORE: dict[str, float] = {"pass": 1.0, "warn": 0.5, "block": 0.0}
DECISION_RANK: dict[str, int] = {"pass": 3, "warn": 2, "block": 1}
CAPABILITY_DECISIONS: tuple[str, ...] = ("pass", "warn", "block")
ALL_DECISIONS: tuple[str, ...] = ("pass", "warn", "block", "infra_error")

RECOMMENDATION_BY_DECISION = {
    "pass": "certified",
    "warn": "certified_with_warnings",
    "block": "rejected",
    "infra_error": "inconclusive",
}
GATE_ACTION_BY_DECISION = {
    "pass": "allow",
    "warn": "allow_with_warnings",
    "block": "deny",
    "infra_error": "retry",
}


# ---------- small utilities -------------------------------------------------


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _ratio(numerator: int | float, denominator: int | float) -> float | None:
    if not denominator:
        return None
    return numerator / denominator


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _format_ts(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def effective_decision(verdict: Mapping[str, Any], evidence: Mapping[str, Any] | None) -> str:
    """按契约语义归一裁决：infra 故障绝不计入能力失败。"""
    raw = verdict.get("decision")
    failure_kind = (evidence or {}).get("failure_kind")
    if raw == "infra_error" or failure_kind == "infra":
        return "infra_error"
    if raw in CAPABILITY_DECISIONS:
        return str(raw)
    return "block"


def compute_passport_hash(passport: Mapping[str, Any]) -> str:
    """对除 passport_hash / signature 外的完整内容做规范化 SHA-256。"""
    body = {
        key: value
        for key, value in passport.items()
        if key not in ("passport_hash", "signature")
    }
    return sha256_prefixed(canonical_json(body))


def sign_passport(
    passport: Mapping[str, Any], secret: str, *, key_id: str = "default"
) -> dict[str, Any]:
    body = {key: value for key, value in passport.items() if key != "signature"}
    digest = hmac.new(
        secret.encode("utf-8"),
        canonical_json(body).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {"algorithm": "hmac-sha256", "key_id": key_id, "value": digest}


def verify_passport_hash(passport: Mapping[str, Any]) -> bool:
    expected = passport.get("passport_hash")
    if not isinstance(expected, str):
        return False
    return hmac.compare_digest(expected, compute_passport_hash(passport))


def verify_passport_signature(passport: Mapping[str, Any], secret: str) -> bool:
    signature = passport.get("signature")
    if not isinstance(signature, Mapping):
        return False
    body = {key: value for key, value in passport.items() if key != "signature"}
    expected = hmac.new(
        secret.encode("utf-8"),
        canonical_json(body).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    value = signature.get("value")
    return isinstance(value, str) and hmac.compare_digest(value, expected)


# ---------- side analysis ---------------------------------------------------


def _analyze_side(role: str, side: Mapping[str, Any]) -> dict[str, Any]:
    evidence = side.get("evidence") or {}
    verdict = side.get("verdict") or {}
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
                "probe_certified": bool(gate.get("probe_certified")),
                "detail": gate.get("detail"),
            }
        )
    gates_total = len(gates)
    gates_passed = sum(1 for gate in gates if gate["status"] == "passed")
    cost = evidence.get("cost") or {}
    total_usd = _num(cost.get("total_usd"))
    duration_seconds = _num(cost.get("duration_seconds"))
    return {
        "role": role,
        "run_id": side.get("run_id") or evidence.get("run_id"),
        "attempt_id": side.get("attempt_id") or evidence.get("attempt_id") or verdict.get("attempt_id"),
        "verdict_id": verdict.get("verdict_id"),
        "decision": decision,
        "raw_decision": verdict.get("decision"),
        "decision_reason": verdict.get("decision_reason"),
        "failure_kind": evidence.get("failure_kind"),
        "execution_status": evidence.get("execution_status"),
        "gates": gates,
        "gates_total": gates_total,
        "gates_passed": gates_passed,
        "gate_pass_rate": _ratio(gates_passed, gates_total),
        "cost": {
            "source": cost.get("source"),
            "status": cost.get("status"),
            "total_usd": total_usd,
            "prompt_tokens": cost.get("prompt_tokens"),
            "completion_tokens": cost.get("completion_tokens"),
            "duration_seconds": duration_seconds,
        },
        "total_usd": total_usd,
        "duration_seconds": duration_seconds,
    }


def _aggregate_states(states: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    count = len(states)
    if count == 0:
        return {
            "observations": 0,
            "decisions": {decision: 0 for decision in CAPABILITY_DECISIONS},
            "pass_rate": None,
            "avg_decision_score": None,
            "hard_gates_passed": 0,
            "hard_gates_total": 0,
            "hard_gate_pass_rate": None,
        }
    decisions = {d: sum(1 for s in states if s["decision"] == d) for d in CAPABILITY_DECISIONS}
    passed = sum(int(s["gates_passed"]) for s in states)
    total = sum(int(s["gates_total"]) for s in states)
    return {
        "observations": count,
        "decisions": decisions,
        "pass_rate": _round(decisions["pass"] / count),
        "avg_decision_score": _round(
            sum(DECISION_SCORE[s["decision"]] for s in states) / count
        ),
        "hard_gates_passed": passed,
        "hard_gates_total": total,
        "hard_gate_pass_rate": _round(_ratio(passed, total)),
    }


def _aggregate_net_gain(pairs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total_observations = len(pairs)
    comparable = [p for p in pairs if p["comparable"]]
    with_control = [p for p in pairs if p["control"] is not None]
    control_comparable = [p for p in comparable if p["control"] is not None]
    control_agg = _aggregate_states([p["control"] for p in control_comparable])
    treatment_agg = _aggregate_states([p["treatment"] for p in comparable])

    def delta(key: str) -> float | None:
        if not control_comparable:
            return None
        left = control_agg[key]
        right = treatment_agg[key]
        if left is None or right is None:
            return None
        return _round(right - left)

    # 成本：仅对双侧成本已知的观测计算差值，避免“偏小假数”。
    # stability 模式无对照组 → control 侧成本为 None，绝不估算。
    control_known = [
        p["control"]["total_usd"]
        for p in with_control
        if p["control"]["total_usd"] is not None
    ]
    treatment_known = [
        p["treatment"]["total_usd"]
        for p in pairs
        if p["treatment"]["total_usd"] is not None
    ]
    cost_comparable = [
        (p["control"]["total_usd"], p["treatment"]["total_usd"])
        for p in with_control
        if p["control"]["total_usd"] is not None
        and p["treatment"]["total_usd"] is not None
    ]
    cost_delta = (
        _round(sum(t - c for c, t in cost_comparable)) if cost_comparable else None
    )
    if not cost_comparable:
        cost_comparability = "none"
    elif len(cost_comparable) == total_observations:
        cost_comparability = "complete"
    else:
        cost_comparability = "partial"

    control_durations = [
        p["control"]["duration_seconds"]
        for p in with_control
        if p["control"]["duration_seconds"] is not None
    ]
    treatment_durations = [
        p["treatment"]["duration_seconds"]
        for p in pairs
        if p["treatment"]["duration_seconds"] is not None
    ]
    duration_comparable = [
        (p["control"]["duration_seconds"], p["treatment"]["duration_seconds"])
        for p in with_control
        if p["control"]["duration_seconds"] is not None
        and p["treatment"]["duration_seconds"] is not None
    ]
    duration_delta = (
        _round(sum(t - c for c, t in duration_comparable))
        if duration_comparable
        else None
    )
    if not duration_comparable:
        duration_comparability = "none"
    elif len(duration_comparable) == total_observations:
        duration_comparability = "complete"
    else:
        duration_comparability = "partial"

    return {
        "observations": total_observations,
        "capability_observations": len(comparable),
        "excluded_observations": total_observations - len(comparable),
        "has_control": bool(with_control),
        "control": control_agg,
        "treatment": treatment_agg,
        "pass_rate_delta": delta("pass_rate"),
        "decision_score_delta": delta("avg_decision_score"),
        "hard_gate_pass_rate_delta": delta("hard_gate_pass_rate"),
        "improved_observations": sum(1 for p in comparable if p["improved"]),
        "regressed_observations": sum(1 for p in comparable if p["regressed"]),
        "recovered_gate_ids": sorted(
            {gid for p in comparable for gid in p["recovered_gate_ids"]}
        ),
        "regressed_gate_ids": sorted(
            {gid for p in comparable for gid in p["newly_failed_gate_ids"]}
        ),
        "cost": {
            "control_total_usd": _round(sum(control_known)) if control_known else None,
            "treatment_total_usd": (
                _round(sum(treatment_known)) if treatment_known else None
            ),
            "delta_usd": cost_delta,
            "comparability": cost_comparability,
            "comparable_observations": len(cost_comparable),
            "control_known_observations": len(control_known),
            "treatment_known_observations": len(treatment_known),
            "control_settling_observations": sum(
                1 for p in with_control if p["control"]["total_usd"] is None
            ),
            "treatment_settling_observations": sum(
                1 for p in pairs if p["treatment"]["total_usd"] is None
            ),
        },
        "duration": {
            "control_total_seconds": (
                _round(sum(control_durations)) if control_durations else None
            ),
            "treatment_total_seconds": (
                _round(sum(treatment_durations)) if treatment_durations else None
            ),
            "delta_seconds": duration_delta,
            "comparability": duration_comparability,
            "comparable_observations": len(duration_comparable),
        },
    }


# ---------- passport builder ------------------------------------------------


def _target_average_cost(entry: Mapping[str, Any]) -> float | None:
    net_gain = entry.get("net_gain") or {}
    cost = net_gain.get("cost") or {}
    known = cost.get("treatment_known_observations") or 0
    total = cost.get("treatment_total_usd")
    if not known or total is None:
        return None
    try:
        return float(total) / float(known)
    except (TypeError, ZeroDivisionError):
        return None


def _minimum_stable_model(
    compatibility_matrix: Sequence[Mapping[str, Any]],
) -> str | None:
    """最低稳定可用模型：兼容性 full 中成本最低者；成本未知时取矩阵最后一档。"""
    candidates = [
        entry
        for entry in compatibility_matrix
        if entry.get("compatibility") == "full"
    ]
    if not candidates:
        return None
    priced: list[tuple[float, int, Mapping[str, Any]]] = []
    for index, entry in enumerate(candidates):
        average = _target_average_cost(entry)
        if average is not None:
            priced.append((average, index, entry))
    if priced:
        # 成本相同则取矩阵中靠后者（越靠后通常档位越弱）。
        _cost, _index, chosen = min(priced, key=lambda item: (item[0], -item[1]))
        return str(chosen.get("model") or "") or None
    return str(candidates[-1].get("model") or "") or None


def build_passport(
    *,
    benchmark: Mapping[str, Any],
    asset: Mapping[str, Any],
    snapshot: Mapping[str, Any] | None = None,
    generated_at: str | None = None,
    ttl_days: int = DEFAULT_TTL_DAYS,
    signing_secret: str | None = None,
    signing_key_id: str = "default",
    generator_version: str = GENERATOR_VERSION,
) -> dict[str, Any]:
    """从一次完成的对比压测生成 SkillPassport JSON。"""
    observations = [obs for obs in (benchmark.get("observations") or []) if isinstance(obs, Mapping)]
    benchmark_id = str(benchmark.get("benchmark_id") or "")
    snapshot_hash = str(
        benchmark.get("snapshot_hash")
        or (snapshot or {}).get("snapshot_hash")
        or ""
    )
    kind = str(asset.get("kind") or "")
    blade_hub_asset_id = str(asset.get("asset_id") or "")
    studio_asset_id = str(asset.get("id") or "")

    # ----- pair analysis -----
    # stability 模式没有对照组：``obs["control"]`` 为 None（只跑挂载快照的实验组）。
    has_control_side = any(
        isinstance(obs.get("control"), Mapping) for obs in observations
    )
    declared_mode = str(benchmark.get("mode") or "").strip().lower()
    if declared_mode in ("stability", "ab"):
        mode = declared_mode
    else:
        mode = "ab" if has_control_side else "stability"

    pairs: list[dict[str, Any]] = []
    target_keys: list[tuple[str, str, str]] = []
    for obs in observations:
        agent = str(obs.get("agent") or "")
        model = str(obs.get("model") or "")
        policy_mode = str(obs.get("policy_mode") or "eval_unrestricted")
        repeat = int(obs.get("repeat") or 0)
        control_raw = obs.get("control")
        if not isinstance(control_raw, Mapping):
            control_raw = None
        treatment_raw = obs.get("treatment") or {}
        control = _analyze_side("control", control_raw) if control_raw else None
        treatment = _analyze_side("treatment", treatment_raw)
        comparable = treatment["decision"] != "infra_error" and (
            control is None or control["decision"] != "infra_error"
        )
        improved = False
        regressed = False
        recovered_gate_ids: list[str] = []
        newly_failed_gate_ids: list[str] = []
        decision_rank_delta: int | None = None
        decision_score_delta: float | None = None
        if comparable and control is not None:
            c_rank = DECISION_RANK[control["decision"]]
            t_rank = DECISION_RANK[treatment["decision"]]
            decision_rank_delta = t_rank - c_rank
            decision_score_delta = _round(
                DECISION_SCORE[treatment["decision"]]
                - DECISION_SCORE[control["decision"]]
            )
            improved = t_rank > c_rank
            regressed = t_rank < c_rank
            c_gates = {g["id"]: g["status"] for g in control["gates"]}
            t_gates = {g["id"]: g["status"] for g in treatment["gates"]}
            recovered_gate_ids = sorted(
                gid
                for gid, status in c_gates.items()
                if status != "passed" and t_gates.get(gid) == "passed"
            )
            newly_failed_gate_ids = sorted(
                gid
                for gid, status in c_gates.items()
                if status == "passed"
                and gid in t_gates
                and t_gates[gid] != "passed"
            )
        c_cost = control["total_usd"] if control is not None else None
        t_cost = treatment["total_usd"]
        c_duration = control["duration_seconds"] if control is not None else None
        t_duration = treatment["duration_seconds"]
        key = (agent, model, policy_mode)
        if key not in target_keys:
            target_keys.append(key)
        pairs.append(
            {
                "index": len(pairs),
                "repeat": repeat,
                "agent": agent,
                "model": model,
                "policy_mode": policy_mode,
                "key": key,
                "control": control,
                "treatment": treatment,
                "control_raw": control_raw,
                "treatment_raw": treatment_raw,
                "comparable": comparable,
                "improved": improved,
                "regressed": regressed,
                "decision_rank_delta": decision_rank_delta,
                "decision_score_delta": decision_score_delta,
                "recovered_gate_ids": recovered_gate_ids,
                "newly_failed_gate_ids": newly_failed_gate_ids,
                "cost_delta_usd": (
                    _round(t_cost - c_cost)
                    if c_cost is not None and t_cost is not None
                    else None
                ),
                "duration_delta_seconds": (
                    _round(t_duration - c_duration)
                    if c_duration is not None and t_duration is not None
                    else None
                ),
            }
        )

    comparable_pairs = [p for p in pairs if p["comparable"]]
    net_gain = _aggregate_net_gain(pairs)

    # ----- compatibility matrix -----
    compatibility_matrix: list[dict[str, Any]] = []
    compatibility_counts = {"full": 0, "partial": 0, "none": 0, "unknown": 0}
    for key in target_keys:
        agent, model, policy_mode = key
        tpairs = [p for p in pairs if p["key"] == key]
        tpairs_comparable = [p for p in tpairs if p["comparable"]]
        t_states = [p["treatment"] for p in tpairs_comparable]
        if not t_states:
            compatibility = "unknown"
        elif all(s["decision"] == "pass" for s in t_states):
            compatibility = "full"
        elif all(s["decision"] == "block" for s in t_states):
            compatibility = "none"
        else:
            compatibility = "partial"
        compatibility_counts[compatibility] += 1
        infra_observations = sum(
            1
            for p in tpairs
            if (p["control"] is not None and p["control"]["decision"] == "infra_error")
            or p["treatment"]["decision"] == "infra_error"
        )
        compatibility_matrix.append(
            {
                "agent": agent,
                "model": model,
                "policy_mode": policy_mode,
                "compatibility": compatibility,
                "compatible": compatibility in ("full", "partial"),
                "observations": len(tpairs),
                "capability_observations": len(tpairs_comparable),
                "infra_observations": infra_observations,
                "improved": any(p["improved"] for p in tpairs_comparable),
                "regressed": any(p["regressed"] for p in tpairs_comparable),
                "control": _aggregate_states(
                    [p["control"] for p in tpairs_comparable if p["control"] is not None]
                ),
                "treatment": _aggregate_states(t_states),
                "net_gain": _aggregate_net_gain(tpairs),
                "attempts": [
                    {
                        "repeat": p["repeat"],
                        "control_attempt_id": (
                            p["control"]["attempt_id"] if p["control"] is not None else None
                        ),
                        "treatment_attempt_id": p["treatment"]["attempt_id"],
                        "control_verdict_id": (
                            p["control"]["verdict_id"] if p["control"] is not None else None
                        ),
                        "treatment_verdict_id": p["treatment"]["verdict_id"],
                        "control_decision": (
                            p["control"]["decision"] if p["control"] is not None else None
                        ),
                        "treatment_decision": p["treatment"]["decision"],
                        "cost_delta_usd": p["cost_delta_usd"],
                        "duration_delta_seconds": p["duration_delta_seconds"],
                    }
                    for p in tpairs
                ],
            }
        )

    # ----- minimum stable model -----
    minimum_stable_model = _minimum_stable_model(compatibility_matrix)

    # ----- gates & verdict states -----
    verdict_states: dict[str, dict[str, int]] = {
        "control": {d: 0 for d in ALL_DECISIONS},
        "treatment": {d: 0 for d in ALL_DECISIONS},
    }
    for pair in pairs:
        if pair["control"] is not None:
            verdict_states["control"][pair["control"]["decision"]] += 1
        verdict_states["treatment"][pair["treatment"]["decision"]] += 1

    gate_stats: dict[str, dict[str, Any]] = {}
    for pair in comparable_pairs:
        roles = ("control", "treatment") if pair["control"] is not None else ("treatment",)
        for role in roles:
            for gate in pair[role]["gates"]:
                entry = gate_stats.setdefault(
                    gate["id"],
                    {
                        "id": gate["id"],
                        "layer": gate["layer"],
                        "probe_certified": True,
                        "control_passed": 0,
                        "control_total": 0,
                        "treatment_passed": 0,
                        "treatment_total": 0,
                    },
                )
                entry["probe_certified"] = entry["probe_certified"] and bool(
                    gate["probe_certified"]
                )
                if gate["layer"] and (
                    not entry["layer"] or str(gate["layer"]) < str(entry["layer"])
                ):
                    entry["layer"] = gate["layer"]
                entry[f"{role}_total"] += 1
                if gate["status"] == "passed":
                    entry[f"{role}_passed"] += 1

    hard_gates: list[dict[str, Any]] = []
    for entry in sorted(gate_stats.values(), key=lambda e: (str(e["layer"]), e["id"])):
        control_rate = _ratio(entry["control_passed"], entry["control_total"])
        treatment_rate = _ratio(entry["treatment_passed"], entry["treatment_total"])
        hard_gates.append(
            {
                **entry,
                "control_pass_rate": _round(control_rate),
                "treatment_pass_rate": _round(treatment_rate),
                "regression": bool(
                    control_rate is not None
                    and treatment_rate is not None
                    and treatment_rate < control_rate
                ),
            }
        )
    probe_certified = bool(hard_gates) and all(
        gate["probe_certified"] for gate in hard_gates
    )

    soft_findings: list[dict[str, Any]] = []
    requested_changes: list[dict[str, Any]] = []
    baseline_diffs: list[dict[str, Any]] = []
    for pair in pairs:
        raw_verdict = pair["treatment_raw"].get("verdict") or {}
        if not isinstance(raw_verdict, Mapping):
            continue
        for finding in raw_verdict.get("soft_findings") or []:
            if isinstance(finding, Mapping):
                soft_findings.append(
                    {
                        "agent": pair["agent"],
                        "model": pair["model"],
                        "verdict_id": pair["treatment"]["verdict_id"],
                        "id": finding.get("id"),
                        "layer": finding.get("layer"),
                        "severity": finding.get("severity"),
                        "detail": finding.get("detail"),
                        "score_hint": finding.get("score_hint"),
                    }
                )
        for change in raw_verdict.get("requested_changes") or []:
            if isinstance(change, Mapping):
                requested_changes.append(
                    {
                        "agent": pair["agent"],
                        "model": pair["model"],
                        "verdict_id": pair["treatment"]["verdict_id"],
                        "priority": change.get("priority"),
                        "area": change.get("area"),
                        "problem": change.get("problem"),
                        "request": change.get("request"),
                        "acceptance_signal": change.get("acceptance_signal"),
                    }
                )
        diff = raw_verdict.get("diff_vs_baseline")
        if isinstance(diff, Mapping):
            baseline_diffs.append(
                {
                    "agent": pair["agent"],
                    "model": pair["model"],
                    "control_verdict_id": (
                        pair["control"]["verdict_id"]
                        if pair["control"] is not None
                        else None
                    ),
                    "treatment_verdict_id": pair["treatment"]["verdict_id"],
                    "diff_vs_baseline": dict(diff),
                }
            )

    regressed_gate_ids = sorted(
        {gid for p in comparable_pairs for gid in p["newly_failed_gate_ids"]}
        | {
            gid
            for diff in baseline_diffs
            for gid in (
                (diff.get("diff_vs_baseline") or {}).get("gate_regressions") or []
            )
        }
    )

    # ----- known failure boundaries -----
    boundaries: list[dict[str, Any]] = []
    for pair in pairs:
        agent, model = pair["agent"], pair["model"]
        control, treatment = pair["control"], pair["treatment"]
        if control is not None and control["decision"] == "infra_error":
            boundaries.append(
                {
                    "agent": agent,
                    "model": model,
                    "role": "control",
                    "kind": "infra_error",
                    "severity": "info",
                    "detail": control.get("decision_reason")
                    or f"failure_kind={control.get('failure_kind')}",
                    "verdict_id": control.get("verdict_id"),
                    "attempt_id": control.get("attempt_id"),
                    "gate_ids": [],
                    "excluded_from_capability_stats": True,
                }
            )
        if treatment["decision"] == "infra_error":
            boundaries.append(
                {
                    "agent": agent,
                    "model": model,
                    "role": "treatment",
                    "kind": "infra_error",
                    "severity": "info",
                    "detail": treatment.get("decision_reason")
                    or f"failure_kind={treatment.get('failure_kind')}",
                    "verdict_id": treatment.get("verdict_id"),
                    "attempt_id": treatment.get("attempt_id"),
                    "gate_ids": [],
                    "excluded_from_capability_stats": True,
                }
            )
        if treatment["decision"] == "block":
            failed_gates = [
                g["id"] for g in treatment["gates"] if g["status"] != "passed"
            ]
            boundaries.append(
                {
                    "agent": agent,
                    "model": model,
                    "role": "treatment",
                    "kind": "hard_gate_failure",
                    "severity": "high",
                    "detail": treatment.get("decision_reason")
                    or "hard gate failed",
                    "verdict_id": treatment.get("verdict_id"),
                    "attempt_id": treatment.get("attempt_id"),
                    "gate_ids": failed_gates,
                    "excluded_from_capability_stats": False,
                }
            )
        if treatment["decision"] == "warn":
            finding_ids = [
                str(f.get("id"))
                for f in (pair["treatment_raw"].get("verdict") or {}).get(
                    "soft_findings"
                )
                or []
                if isinstance(f, Mapping) and f.get("id")
            ]
            boundaries.append(
                {
                    "agent": agent,
                    "model": model,
                    "role": "treatment",
                    "kind": "soft_warning",
                    "severity": "low",
                    "detail": treatment.get("decision_reason")
                    or "soft warning",
                    "verdict_id": treatment.get("verdict_id"),
                    "attempt_id": treatment.get("attempt_id"),
                    "gate_ids": [],
                    "soft_finding_ids": finding_ids,
                    "excluded_from_capability_stats": False,
                }
            )
        if pair["regressed"] and control is not None:
            boundaries.append(
                {
                    "agent": agent,
                    "model": model,
                    "role": "treatment",
                    "kind": "regression",
                    "severity": "high"
                    if treatment["decision"] == "block"
                    else "medium",
                    "detail": f"control={control['decision']} -> treatment={treatment['decision']}",
                    "verdict_id": treatment.get("verdict_id"),
                    "attempt_id": treatment.get("attempt_id"),
                    "gate_ids": pair["newly_failed_gate_ids"],
                    "excluded_from_capability_stats": False,
                }
            )

    # ----- summary decision -----
    treatment_capability_decisions = [
        p["treatment"]["decision"] for p in comparable_pairs
    ]
    if not treatment_capability_decisions:
        overall_decision = "infra_error"
    elif any(d == "block" for d in treatment_capability_decisions):
        overall_decision = "block"
    elif any(d == "warn" for d in treatment_capability_decisions) or any(
        p["regressed"] for p in comparable_pairs
    ):
        overall_decision = "warn"
    else:
        overall_decision = "pass"

    infra_side_count = (
        verdict_states["control"]["infra_error"]
        + verdict_states["treatment"]["infra_error"]
    )

    # ----- evidence references -----
    evidence_refs: list[dict[str, Any]] = []
    for pair in pairs:
        roles = ("control", "treatment") if pair["control"] is not None else ("treatment",)
        for role in roles:
            state = pair[role]
            raw_side = pair[f"{role}_raw"]
            evidence = raw_side.get("evidence") or {}
            verdict = raw_side.get("verdict") or {}
            provenance = evidence.get("provenance") or {}
            payload = evidence.get("evidence") or {}
            wire = payload.get("wire_summary") or {}
            cost = evidence.get("cost") or {}
            evidence_refs.append(
                {
                    "agent": pair["agent"],
                    "model": pair["model"],
                    "policy_mode": pair["policy_mode"],
                    "role": role,
                    "repeat": pair["repeat"],
                    "run_id": raw_side.get("run_id") or evidence.get("run_id"),
                    "attempt_id": state.get("attempt_id"),
                    "verdict_id": state.get("verdict_id"),
                    "decision": state["decision"],
                    "raw_decision": state["raw_decision"],
                    "failure_kind": evidence.get("failure_kind"),
                    "execution_status": evidence.get("execution_status"),
                    "evidence_bundle": {
                        "provenance": {
                            "schema_version": provenance.get("schema_version"),
                            "env_dir_hash": provenance.get("env_dir_hash"),
                            "task_hash": provenance.get("task_hash"),
                            "input_snapshot_ref": provenance.get("input_snapshot_ref"),
                            "agent": provenance.get("agent"),
                            "agent_cli_version": provenance.get("agent_cli_version"),
                            "model_declared": provenance.get("model_declared"),
                            "model_verified": provenance.get("model_verified"),
                            "model_integrity": provenance.get("model_integrity"),
                            "provenance_complete": provenance.get("provenance_complete"),
                            "task_id": provenance.get("task_id"),
                            "manifest_ref": provenance.get("manifest_ref"),
                        },
                        "atif_uri": payload.get("atif_uri"),
                        "artifacts_dir": payload.get("artifacts_dir"),
                        "artifacts_manifest_hash": payload.get(
                            "artifacts_manifest_hash"
                        ),
                        "wire_summary": {
                            "coverage": wire.get("coverage"),
                            "claims_checked": wire.get("claims_checked", 0),
                            "unverified_claims": wire.get("unverified_claims", 0),
                            "security_event_count": len(
                                wire.get("security_events") or []
                            ),
                        },
                        "cost": {
                            "source": cost.get("source"),
                            "status": cost.get("status"),
                            "total_usd": cost.get("total_usd"),
                            "prompt_tokens": cost.get("prompt_tokens"),
                            "completion_tokens": cost.get("completion_tokens"),
                            "duration_seconds": cost.get("duration_seconds"),
                        },
                    },
                    "verdict_ref": {
                        "verdict_id": state.get("verdict_id"),
                        "decision": state["decision"],
                        "replay_cmd": verdict.get("replay_cmd"),
                    },
                }
            )

    # ----- identity & timestamps -----
    generated = _parse_ts(generated_at) if generated_at else _parse_ts(utc_now())
    expires = generated + timedelta(days=int(ttl_days))
    passport_id = "ppt_" + hashlib.sha256(
        f"{benchmark_id}:{studio_asset_id}:{snapshot_hash}".encode("utf-8")
    ).hexdigest()[:16]
    source_revision = (
        (snapshot or {}).get("source_revision")
        if (snapshot or {}).get("source_revision") is not None
        else asset.get("source_revision")
    )

    summary = {
        "overall_decision": overall_decision,
        "decision_reason": _summary_reason(
            overall_decision,
            treatment_capability_decisions,
            comparable_pairs,
            len(pairs),
        ),
        "mode": mode,
        "recommendation": RECOMMENDATION_BY_DECISION[overall_decision],
        "gate_action": GATE_ACTION_BY_DECISION[overall_decision],
        "certified": overall_decision == "pass",
        "requires_ack": overall_decision == "warn",
        "retryable": overall_decision == "infra_error",
        "probe_certified": probe_certified,
        "observations": len(pairs),
        "capability_observations": len(comparable_pairs),
        "infra_observations": infra_side_count,
        "coverage_complete": len(comparable_pairs) == len(pairs) and len(pairs) > 0,
        "minimum_stable_model": minimum_stable_model,
        "verdict_states": verdict_states,
        "compatibility": compatibility_counts,
    }

    passport: dict[str, Any] = {
        "schema_version": PASSPORT_SCHEMA_VERSION,
        "passport_id": passport_id,
        "generator": {"name": GENERATOR_NAME, "version": generator_version},
        "generated_at": _format_ts(generated),
        "expires_at": _format_ts(expires),
        "asset": {
            "kind": kind,
            "asset_id": blade_hub_asset_id,
            "name": asset.get("name"),
            "source": asset.get("source"),
            "source_revision": source_revision,
            "snapshot_hash": snapshot_hash,
            "studio_asset_id": studio_asset_id,
        },
        "evaluation": {
            "benchmark_id": benchmark_id,
            "mode": mode,
            "run_spec_hash": benchmark.get("run_spec_hash"),
            "env_ref": benchmark.get("env_ref"),
            "budget": benchmark.get("budget"),
            "targets": benchmark.get("targets")
            or [
                {"agent": k[0], "model": k[1], "policy_mode": k[2]}
                for k in target_keys
            ],
            "started_at": benchmark.get("created_at"),
            "completed_at": benchmark.get("completed_at"),
        },
        "summary": summary,
        "net_gain": net_gain,
        "compatibility_matrix": compatibility_matrix,
        "cost": {
            **net_gain["cost"],
            "per_target": [
                {
                    "agent": entry["agent"],
                    "model": entry["model"],
                    "control_total_usd": entry["net_gain"]["cost"][
                        "control_total_usd"
                    ],
                    "treatment_total_usd": entry["net_gain"]["cost"][
                        "treatment_total_usd"
                    ],
                    "delta_usd": entry["net_gain"]["cost"]["delta_usd"],
                    "comparability": entry["net_gain"]["cost"]["comparability"],
                }
                for entry in compatibility_matrix
            ],
        },
        "capabilities_and_gates": {
            "probe_certified": probe_certified,
            "hard_gates": hard_gates,
            "soft_findings": soft_findings,
            "verdict_states": verdict_states,
        },
        "known_failure_boundaries": boundaries,
        "behavior_diff": {
            "requested_changes": requested_changes,
            "gate_regressions": regressed_gate_ids,
            "recovered_gate_ids": net_gain["recovered_gate_ids"],
            "baseline_diffs": baseline_diffs,
        },
        "evidence": evidence_refs,
    }
    passport["passport_hash"] = compute_passport_hash(passport)
    passport["signature"] = (
        sign_passport(passport, signing_secret, key_id=signing_key_id)
        if signing_secret
        else None
    )
    return passport


def _summary_reason(
    overall: str,
    treatment_decisions: Sequence[str],
    comparable_pairs: Sequence[Mapping[str, Any]],
    total_pairs: int,
) -> str:
    if overall == "infra_error":
        return (
            "无可用的能力对比观测（全部为 infra_error 或对照组不可比），"
            "基础设施故障不计入能力失败，应重试"
        )
    blocks = sum(1 for d in treatment_decisions if d == "block")
    warns = sum(1 for d in treatment_decisions if d == "warn")
    passes = sum(1 for d in treatment_decisions if d == "pass")
    regressions = sum(1 for p in comparable_pairs if p["regressed"])
    parts = [
        f"可观测 {len(comparable_pairs)}/{total_pairs} 组",
        f"实验组 pass={passes} warn={warns} block={blocks}",
    ]
    if regressions:
        parts.append(f"相对对照组回归 {regressions} 组")
    return "；".join(parts)


def passport_to_markdown(passport: Mapping[str, Any]) -> str:
    """可选的人类可读摘要（便于评测报告/PR 评论展示）。"""
    asset = passport.get("asset") or {}
    summary = passport.get("summary") or {}
    net_gain = passport.get("net_gain") or {}
    lines = [
        f"# SkillPassport · {asset.get('asset_id')} ({asset.get('kind')})",
        "",
        f"- Snapshot: `{asset.get('snapshot_hash')}`",
        f"- 裁决: **{summary.get('overall_decision')}** / {summary.get('recommendation')}",
        f"- 净增益: pass_rate {net_gain.get('pass_rate_delta')}, "
        f"decision_score {net_gain.get('decision_score_delta')}, "
        f"hard_gate {net_gain.get('hard_gate_pass_rate_delta')}",
        "",
        "| Agent | Model | 兼容性 | 对照 | 实验 | 成本增量(USD) |",
        "|---|---|---|---|---|---|",
    ]
    for entry in passport.get("compatibility_matrix") or []:
        lines.append(
            "| {agent} | {model} | {compat} | {c} | {t} | {cost} |".format(
                agent=entry.get("agent"),
                model=entry.get("model"),
                compat=entry.get("compatibility"),
                c=(entry.get("control") or {}).get("pass_rate"),
                t=(entry.get("treatment") or {}).get("pass_rate"),
                cost=((entry.get("net_gain") or {}).get("cost") or {}).get(
                    "delta_usd"
                ),
            )
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "DEFAULT_TTL_DAYS",
    "GENERATOR_NAME",
    "GENERATOR_VERSION",
    "PASSPORT_SCHEMA_VERSION",
    "build_passport",
    "compute_passport_hash",
    "effective_decision",
    "passport_to_markdown",
    "sign_passport",
    "verify_passport_hash",
    "verify_passport_signature",
]
