"""Probe 探针认证框架：用已知好/坏样本给 env scorer 做确定性单元测试。

每个可进入硬门禁的评分维度都应配备至少一个已知坏探针（期望命中失败维度）和
已知好探针（防止 scorer 误报）。探针执行零 LLM、零外网：只把样本工作区/环境
数据库物化到隔离的临时 attempt 目录，然后按正式评分接口调用 env 的
``scorer.py:score``。

探针清单位于 ``envs/<env>/probes/manifest.yaml``，结构见
``docs/extracted-probes-and-gate.md``（octagon-release-gate 仓库）。
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ProbeManifestError(ValueError):
    """探针清单缺失、格式非法或样本不完整。"""


class ProbeScorerError(RuntimeError):
    """加载或执行 scorer 失败。"""


@dataclass
class ProbeSpec:
    """单个探针样本的声明。"""

    id: str
    expected_pass: bool
    expected_failed_dims: list[str]
    workspace_dir: Path
    description: str = ""
    task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "expected_pass": self.expected_pass,
            "expected_failed_dims": list(self.expected_failed_dims),
            "workspace_dir": str(self.workspace_dir),
            "description": self.description,
            "task_id": self.task_id,
        }


@dataclass
class ProbeResult:
    """单个探针样本的实际执行结果与预期比对。"""

    id: str
    description: str
    expected_pass: bool
    expected_failed_dims: list[str]
    actual_passed: bool
    score_total: int
    pass_threshold: int
    scores: list[dict[str, Any]] = field(default_factory=list)
    actual_failed_dims: list[str] = field(default_factory=list)
    ok: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "expected_pass": self.expected_pass,
            "expected_failed_dims": list(self.expected_failed_dims),
            "actual_passed": self.actual_passed,
            "score_total": self.score_total,
            "pass_threshold": self.pass_threshold,
            "scores": list(self.scores),
            "actual_failed_dims": list(self.actual_failed_dims),
            "ok": self.ok,
            "errors": list(self.errors),
        }


@dataclass
class DimensionCertification:
    """单个评分维度的探针认证状态。"""

    dimension: str
    probe_certified: bool
    positive_probes: int = 0
    negative_probes: int = 0
    matched_negative_probes: int = 0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "probe_certified": self.probe_certified,
            "positive_probes": self.positive_probes,
            "negative_probes": self.negative_probes,
            "matched_negative_probes": self.matched_negative_probes,
            "detail": self.detail,
        }


@dataclass
class ProbeReport:
    """一个 env 的完整探针认证报告。"""

    env_name: str
    env_dir: Path
    manifest_path: Path
    probes: list[ProbeResult] = field(default_factory=list)
    dimensions: dict[str, DimensionCertification] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            bool(self.probes)
            and all(p.ok for p in self.probes)
            and bool(self.dimensions)
            and all(d.probe_certified for d in self.dimensions.values())
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "env_name": self.env_name,
            "env_dir": str(self.env_dir),
            "manifest_path": str(self.manifest_path),
            "ok": self.ok,
            "probes": [p.to_dict() for p in self.probes],
            "dimensions": {
                name: cert.to_dict() for name, cert in self.dimensions.items()
            },
        }


def load_manifest(probes_dir: Path) -> tuple[dict[str, Any], list[ProbeSpec]]:
    """解析 ``probes/manifest.yaml``，返回 (原始清单, ProbeSpec 列表)。"""
    manifest_path = probes_dir / "manifest.yaml"
    if not manifest_path.is_file():
        raise ProbeManifestError(f"未找到探针清单: {manifest_path}")
    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProbeManifestError(f"读取探针清单失败 {manifest_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProbeManifestError(f"探针清单必须是 YAML mapping: {manifest_path}")
    items = raw.get("probes")
    if not isinstance(items, list) or not items:
        raise ProbeManifestError(f"探针清单缺少非空 probes 列表: {manifest_path}")

    specs: list[ProbeSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ProbeManifestError(f"probes[{index}] 必须是 mapping")
        probe_id = str(item.get("id") or "").strip()
        if not probe_id:
            raise ProbeManifestError(f"probes[{index}] 缺少 id")
        if probe_id in seen:
            raise ProbeManifestError(f"探针 id 重复: {probe_id!r}")
        seen.add(probe_id)

        expected_pass = item.get("expected_pass")
        if not isinstance(expected_pass, bool):
            raise ProbeManifestError(
                f"probe {probe_id!r} 的 expected_pass 必须是 bool"
            )
        raw_dims = item.get("expected_failed_dims", [])
        if not isinstance(raw_dims, list) or not all(
            isinstance(d, str) and d for d in raw_dims
        ):
            raise ProbeManifestError(
                f"probe {probe_id!r} 的 expected_failed_dims 必须是字符串列表"
            )
        if expected_pass and raw_dims:
            raise ProbeManifestError(
                f"probe {probe_id!r} expected_pass=true 时 expected_failed_dims 必须为空"
            )
        if not expected_pass and not raw_dims:
            raise ProbeManifestError(
                f"probe {probe_id!r} expected_pass=false 时必须声明 expected_failed_dims"
            )

        raw_workspace = item.get("workspace_dir")
        if not isinstance(raw_workspace, str) or not raw_workspace.strip():
            raise ProbeManifestError(
                f"probe {probe_id!r} 缺少 workspace_dir（相对 probes 目录）"
            )
        workspace_dir = (probes_dir / raw_workspace).resolve()
        if not workspace_dir.is_dir():
            raise ProbeManifestError(
                f"probe {probe_id!r} 的样本目录不存在: {workspace_dir}"
            )
        try:
            workspace_dir.relative_to(probes_dir.resolve())
        except ValueError as exc:
            raise ProbeManifestError(
                f"probe {probe_id!r} 的 workspace_dir 不得越出 probes 目录: "
                f"{raw_workspace!r}"
            ) from exc

        specs.append(
            ProbeSpec(
                id=probe_id,
                expected_pass=expected_pass,
                expected_failed_dims=list(raw_dims),
                workspace_dir=workspace_dir,
                description=str(item.get("description") or ""),
                task_id=(
                    str(item["task_id"]) if item.get("task_id") is not None else None
                ),
            )
        )
    return raw, specs


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProbeManifestError(f"读取 {path} 失败: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _load_task(env_dir: Path, task_id: str | None) -> dict[str, Any]:
    tasks_dir = env_dir / "tasks"
    if task_id:
        candidates = [tasks_dir / f"{task_id}.json"]
        if not candidates[0].is_file():
            # 也兼容 task 文件内部 id 与文件名不一致的情况。
            candidates = sorted(tasks_dir.glob("*.json"))
    else:
        candidates = sorted(tasks_dir.glob("*.json"))
    matched: list[dict[str, Any]] = []
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProbeManifestError(f"读取任务文件失败 {path}: {exc}") from exc
        if not isinstance(data, dict):
            continue
        if task_id and str(data.get("id") or data.get("task_id") or "") != task_id:
            continue
        matched.append(data)
    if not matched:
        raise ProbeManifestError(
            f"env {env_dir.name!r} 找不到任务 task_id={task_id!r}"
        )
    if len(matched) > 1 and not task_id:
        raise ProbeManifestError(
            f"env {env_dir.name!r} 有多个任务，探针必须显式指定 task_id"
        )
    return matched[0]


def _load_scorer(env_dir: Path) -> Any:
    scorer_path = env_dir / "scorer.py"
    if not scorer_path.is_file():
        raise ProbeScorerError(f"env {env_dir.name!r} 缺少 scorer.py")
    module_name = f"_octagon_probe_scorer_{env_dir.name}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, scorer_path)
    if spec is None or spec.loader is None:
        raise ProbeScorerError(f"无法加载 scorer: {scorer_path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - 汇总为可读的探针错误
        raise ProbeScorerError(f"import {scorer_path} 失败: {exc}") from exc
    if not callable(getattr(module, "score", None)):
        raise ProbeScorerError(f"{scorer_path} 缺少 callable score")
    return module


def _call_scorer(
    module: Any,
    *,
    attempt_id: str,
    task: dict[str, Any],
    env_db: Path,
    data_path: Path,
) -> list[dict[str, Any]]:
    import inspect

    score_fn = module.score
    candidate_kwargs: dict[str, Any] = {
        "attempt_id": attempt_id,
        "task": task,
        "env_db": env_db,
        "trace": [],
        "final_state": {},
        "data_path": data_path,
    }
    sig = inspect.signature(score_fn)
    has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    kwargs = (
        candidate_kwargs
        if has_var_kw
        else {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
    )
    try:
        raw_scores = score_fn(**kwargs)
    except Exception as exc:  # noqa: BLE001 - 探针报告需要保留失败明细
        raise ProbeScorerError(f"score() 执行失败: {exc}") from exc
    if not isinstance(raw_scores, list):
        raise ProbeScorerError(
            f"score() 必须返回 list[dict]，实际为 {type(raw_scores).__name__}"
        )
    normalized: list[dict[str, Any]] = []
    for row in raw_scores:
        if not isinstance(row, dict) or not row.get("dimension"):
            raise ProbeScorerError(f"score() 返回了非法维度行: {row!r}")
        try:
            value = int(row.get("value", 0))
        except (TypeError, ValueError) as exc:
            raise ProbeScorerError(
                f"score() 维度 {row.get('dimension')!r} 的 value 非数值: "
                f"{row.get('value')!r}"
            ) from exc
        normalized.append(
            {
                "dimension": str(row["dimension"]),
                "value": value,
                "detail": row.get("detail", ""),
            }
        )
    return normalized


def _materialize_sample(
    *,
    env_dir: Path,
    probe: ProbeSpec,
    attempt_id: str,
    data_path: Path,
) -> tuple[Path, Path]:
    """把探针样本物化到隔离的 attempt 目录，返回 (attempt_dir, env_db)。"""
    attempt_dir = data_path / "attempts" / attempt_id
    skill_workspace = attempt_dir / "skill_workspace"
    skill_workspace.mkdir(parents=True, exist_ok=True)

    source_workspace = probe.workspace_dir / "workspace"
    if source_workspace.is_dir():
        shutil.copytree(source_workspace, skill_workspace, dirs_exist_ok=True)
    else:
        # 兼容直接把产物放在样本根目录的写法（排除 env.sql / env.db）。
        for path in probe.workspace_dir.iterdir():
            if path.name in {"env.sql", "env.db"}:
                continue
            target = skill_workspace / path.name
            if path.is_dir():
                shutil.copytree(path, target, dirs_exist_ok=True)
            else:
                shutil.copy2(path, target)

    env_db = attempt_dir / "env.db"
    schema_path = env_dir / "schema.sql"
    if schema_path.is_file():
        conn = sqlite3.connect(str(env_db))
        try:
            conn.executescript(schema_path.read_text(encoding="utf-8"))
            conn.commit()
        finally:
            conn.close()

    sample_db = probe.workspace_dir / "env.db"
    sample_sql = probe.workspace_dir / "env.sql"
    if sample_db.is_file():
        shutil.copy2(sample_db, env_db)
    elif sample_sql.is_file():
        conn = sqlite3.connect(str(env_db))
        try:
            conn.executescript(sample_sql.read_text(encoding="utf-8"))
            conn.commit()
        finally:
            conn.close()
    return attempt_dir, env_db


def _aggregate_total(scores: list[dict[str, Any]], weights: dict[str, int]) -> int:
    weighted_sum = 0
    weight_total = 0
    fallback_values: list[int] = []
    for row in scores:
        value = int(row.get("value", 0))
        fallback_values.append(value)
        weight = weights.get(str(row.get("dimension") or ""), 0)
        if weight > 0:
            weighted_sum += value * weight
            weight_total += weight
    if weight_total > 0:
        return round(weighted_sum / weight_total)
    if fallback_values:
        return round(sum(fallback_values) / len(fallback_values))
    return 0


def _declared_dimensions(meta: dict[str, Any]) -> list[str]:
    dims = meta.get("dimensions") or []
    if not dims:
        dims = ((meta.get("eval") or {}).get("plan") or {}).get("dimensions") or []
    names: list[str] = []
    for dim in dims:
        if isinstance(dim, dict):
            name = dim.get("name") or dim.get("id")
            if name:
                names.append(str(name))
    return names


def _dimension_weights(meta: dict[str, Any]) -> dict[str, int]:
    weights: dict[str, int] = {}
    dims = meta.get("dimensions") or []
    if not dims:
        dims = ((meta.get("eval") or {}).get("plan") or {}).get("dimensions") or []
    for dim in dims:
        if not isinstance(dim, dict):
            continue
        name = dim.get("name") or dim.get("id")
        if not name:
            continue
        try:
            weights[str(name)] = int(dim.get("weight", 0) or 0)
        except (TypeError, ValueError):
            weights[str(name)] = 0
    return weights


def _certify_dimensions(
    declared_dims: list[str],
    results: list[ProbeResult],
) -> dict[str, DimensionCertification]:
    observed: list[str] = []
    for result in results:
        for row in result.scores:
            dim = str(row["dimension"])
            if dim not in observed:
                observed.append(dim)
    dims = declared_dims or observed
    certifications: dict[str, DimensionCertification] = {}
    for dim in dims:
        positive = [r for r in results if r.expected_pass]
        negative = [
            r for r in results
            if not r.expected_pass and dim in r.expected_failed_dims
        ]
        positive_ok = bool(positive) and all(
            not r.errors and dim not in r.actual_failed_dims for r in positive
        )
        matched_negative = [
            r for r in negative
            if r.ok and not r.errors and dim in r.actual_failed_dims
        ]
        certified = positive_ok and bool(matched_negative)
        if not positive:
            detail = "缺少 expected_pass=true 的防误报探针"
        elif not positive_ok:
            detail = "已知好探针未通过该维度（可能误报）"
        elif not negative:
            detail = "缺少命中该维度的已知坏探针（可能漏报）"
        elif not matched_negative:
            detail = "已知坏探针未按预期命中该维度"
        else:
            detail = (
                f"已认证：{len(positive)} 个好探针通过，"
                f"{len(matched_negative)} 个坏探针命中失败"
            )
        certifications[dim] = DimensionCertification(
            dimension=dim,
            probe_certified=certified,
            positive_probes=len(positive),
            negative_probes=len(negative),
            matched_negative_probes=len(matched_negative),
            detail=detail,
        )
    return certifications


def verify_env_probes(env_dir: str | Path) -> ProbeReport:
    """执行一个 env 的全部探针，返回可 JSON 序列化的认证报告。"""
    env_dir = Path(env_dir).resolve()
    probes_dir = env_dir / "probes"
    manifest_path = probes_dir / "manifest.yaml"
    raw_manifest, specs = load_manifest(probes_dir)
    meta = _load_yaml_mapping(env_dir / "meta.yaml")
    pass_threshold = int(meta.get("pass_threshold", 60))
    weights = _dimension_weights(meta)
    declared_dims = _declared_dimensions(meta)
    task_default = (
        str(raw_manifest["task_id"])
        if raw_manifest.get("task_id") is not None
        else None
    )

    scorer_module = _load_scorer(env_dir)
    results: list[ProbeResult] = []
    with tempfile.TemporaryDirectory(prefix=f"octagon-probe-{env_dir.name}-") as tmp:
        data_path = Path(tmp)
        for probe in specs:
            result = ProbeResult(
                id=probe.id,
                description=probe.description,
                expected_pass=probe.expected_pass,
                expected_failed_dims=list(probe.expected_failed_dims),
                actual_passed=False,
                score_total=0,
                pass_threshold=pass_threshold,
            )
            # attempt_id 需要同时满足 scorer 的路径约定（env_db.parent.name == attempt_id）。
            safe_id = "".join(
                ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in probe.id
            ) or "probe"
            attempt_id = f"{safe_id}-{uuid.uuid4().hex[:8]}"
            try:
                task = _load_task(env_dir, probe.task_id or task_default)
                _, env_db = _materialize_sample(
                    env_dir=env_dir,
                    probe=probe,
                    attempt_id=attempt_id,
                    data_path=data_path,
                )
                scores = _call_scorer(
                    scorer_module,
                    attempt_id=attempt_id,
                    task=task,
                    env_db=env_db,
                    data_path=data_path,
                )
                total = _aggregate_total(scores, weights)
                failed_dims = [
                    str(row["dimension"])
                    for row in scores
                    if int(row["value"]) < pass_threshold
                ]
                result.scores = scores
                result.score_total = total
                # 与正式 evaluator 的门禁口径一致：总分达到 pass_threshold 即通过。
                result.actual_passed = total >= pass_threshold
                result.actual_failed_dims = failed_dims
                missing_expected = [
                    dim for dim in probe.expected_failed_dims
                    if dim not in failed_dims
                ]
                if probe.expected_pass:
                    result.ok = result.actual_passed
                    if not result.actual_passed:
                        result.errors.append(
                            f"预期通过但实际失败（score_total={total}, "
                            f"threshold={pass_threshold}, failed_dims={failed_dims}）"
                        )
                else:
                    result.ok = (not result.actual_passed) and not missing_expected
                    if result.actual_passed:
                        result.errors.append(
                            f"预期失败但实际通过（score_total={total}, "
                            f"threshold={pass_threshold}）"
                        )
                    if missing_expected:
                        result.errors.append(
                            "未命中预期失败维度: " + ", ".join(missing_expected)
                        )
                if not result.actual_passed and not probe.expected_pass and not failed_dims:
                    result.errors.append(
                        "总分低于阈值但没有维度低于阈值，无法对应 expected_failed_dims"
                    )
            except (ProbeManifestError, ProbeScorerError) as exc:
                result.errors.append(str(exc))
                result.ok = False
            results.append(result)

    dimensions = _certify_dimensions(declared_dims, results)
    return ProbeReport(
        env_name=str(meta.get("name") or env_dir.name),
        env_dir=env_dir,
        manifest_path=manifest_path,
        probes=results,
        dimensions=dimensions,
    )
