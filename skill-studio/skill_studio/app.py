"""Skill Studio FastAPI 服务。

路由面（统一前缀 ``/v1``）：
- ``POST /v1/assets`` / ``GET /v1/assets`` / ``GET /v1/assets/{asset_pk}``
- ``GET /v1/assets/{asset_pk}/versions``（版本演进链 + 最新评测稳定性摘要）
- ``POST /v1/assets/{asset_pk}/snapshots`` / ``POST /v1/assets/{asset_pk}/import-zip``
- ``GET|POST /v1/assets/{asset_pk}/test-cases`` / ``DELETE .../test-cases/{case_id}``
  （Prompt-First 常用用例：Prompt + 预期检查点）
- ``GET /v1/snapshots/{snapshot_hash}`` / ``GET /v1/snapshots/diff``
- ``POST /v1/benchmarks``（``stability`` 多模型稳定性压测 / 兼容 ``ab`` 对照压测）
  - Prompt-First：``env_ref`` 可省略，改传 ``prompt`` / ``test_case_id`` + ``expected_checks``，
    Studio 自动合成 ``__adhoc__`` 虚拟场景并把 prompt 注入 RunSpec metadata；
  - 兼容性说明：``mode`` 默认 ``ab``、``async_mode`` 默认 ``False``，保证既有同步调用方零破坏；
    新工作台显式传 ``mode="stability", async_mode=True`` 获得异步多模型稳定性压测。
- ``GET /v1/benchmarks/{benchmark_id}`` / ``GET /v1/benchmarks``
- ``GET /v1/benchmarks/{benchmark_id}/diagnosis``（L1 确定性归因 + 版本纵向对比）
- ``GET /v1/benchmarks/{benchmark_id}/reviews`` / ``PUT|DELETE .../reviews/{attempt_id}``
  （人工评定 good/flawed/bad + 问题备注持久化）
- ``GET|POST /v1/benchmarks/{benchmark_id}/issues``
  / ``PATCH|DELETE .../issues/{issue_id}``
  （P0/P1/P2 Bug 登记，按级别/状态排序并复用版本收敛统计）
- ``GET /v1/benchmarks/{benchmark_id}/artifacts``（按观测聚合 Kernel attempt 产物）
- ``GET /v1/kernel/runs/{run_id}/attempts/{attempt_id}/artifact-previews/{path}``
  / ``.../artifacts/{path}``（Kernel 产物只读薄代理：预览 URL 同源重写 + XSS 降级）
- ``POST /v1/benchmarks/{benchmark_id}/retest``（两段式复测：仅失败模型 / 全矩阵）
- ``GET /v1/kernel/envs`` / ``GET /v1/kernel/models``（内核目录代理）
- ``POST /v1/passports``（生成 SkillPassport）
- ``GET /v1/passports/{passport_id}`` / ``GET /v1/passports/latest`` / ``GET /v1/passports``
- ``GET /v1/capabilities`` / ``GET /healthz``

可选静态托管：配置 ``SKILL_STUDIO_WEB_DIST``（或自动探测 ``web/dist``）后，
在全部 API 路由之后挂载 ``/assets/*`` 与 SPA fallback（非 ``/v1`` 等路径返回 ``index.html``）。
"""

from __future__ import annotations

import base64
import binascii
import copy
import difflib
import email
import email.policy
import hashlib
import io
import json
import os
import re
import threading
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__
from .db import (
    ASSET_KINDS,
    StudioDB,
    StudioError,
    canonical_json,
    observation_treatment_decision,
    sha256_prefixed,
    utc_now,
)
from .diagnosis import build_benchmark_diagnosis
from .octagon_client import (
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    SUPPORTED_AGENTS,
    VERDICT_SCHEMA_VERSION,
    AssetKind,
    AssetRef,
    BudgetSpec,
    EnvRef,
    OctagonClient,
    OctagonError,
    PolicyMode,
    RunSpec,
    TargetSpec,
)
from .passport import (
    DEFAULT_TTL_DAYS,
    GENERATOR_NAME,
    GENERATOR_VERSION,
    PASSPORT_SCHEMA_VERSION,
    build_passport,
)

# ---------- settings ----------


DEFAULT_OCTAGON_BASE_URL = "http://127.0.0.1:8100"

#: Prompt-First 模式合成的虚拟场景名（不要求用户先在 Kernel 里挑 env）。
ADHOC_ENV_NAME = "__adhoc__"
ADHOC_ENV_VERSION = "v1"
ADHOC_PROMPT_METADATA_KEY = "adhoc_prompt"

#: ZIP 导入安全上限（防 ZIP 炸弹）。
MAX_ZIP_BODY_BYTES = 20 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_ZIP_FILES = 200
REQUIRED_SKILL_FILE = "SKILL.md"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class StudioSettings:
    db_path: str = "skill_studio.db"
    octagon_base_url: str = DEFAULT_OCTAGON_BASE_URL
    kernel_web_base_url: str = DEFAULT_OCTAGON_BASE_URL
    octagon_token: str | None = None
    octagon_timeout_seconds: float = 30.0
    octagon_wait_timeout_seconds: float = 30.0
    octagon_poll_interval_seconds: float = 0.1
    passport_ttl_days: int = DEFAULT_TTL_DAYS
    passport_secret: str | None = None
    passport_key_id: str = "default"
    web_dist_dir: str | None = None

    @classmethod
    def from_env(cls) -> "StudioSettings":
        octagon_base_url = os.environ.get(
            "OCTAGON_BASE_URL", DEFAULT_OCTAGON_BASE_URL
        )
        raw_web_dist = (os.environ.get("SKILL_STUDIO_WEB_DIST") or "").strip()
        if raw_web_dist:
            web_dist_dir: str | None = raw_web_dist
        else:
            # 自动探测 ``skill-studio/web/dist``（Vite 默认构建产物目录）。
            candidate = Path(__file__).resolve().parent.parent / "web" / "dist"
            web_dist_dir = (
                str(candidate) if (candidate / "index.html").is_file() else None
            )
        return cls(
            db_path=os.environ.get("SKILL_STUDIO_DB_PATH", "skill_studio.db"),
            octagon_base_url=octagon_base_url,
            # kernel/web 外链前缀：未单独配置时回落到内核基地址。
            kernel_web_base_url=(
                os.environ.get("KERNEL_WEB_BASE_URL") or octagon_base_url
            ),
            octagon_token=(
                os.environ.get("OCTAGON_TOKEN")
                or os.environ.get("OCTAGON_API_TOKEN")
                or None
            ),
            octagon_timeout_seconds=_env_float(
                "OCTAGON_HTTP_TIMEOUT_SECONDS", 30.0
            ),
            octagon_wait_timeout_seconds=_env_float(
                "OCTAGON_WAIT_TIMEOUT_SECONDS", 30.0
            ),
            octagon_poll_interval_seconds=_env_float(
                "OCTAGON_POLL_INTERVAL_SECONDS", 0.1
            ),
            passport_ttl_days=_env_int(
                "SKILL_STUDIO_PASSPORT_TTL_DAYS", DEFAULT_TTL_DAYS
            ),
            passport_secret=os.environ.get("SKILL_STUDIO_PASSPORT_SECRET") or None,
            passport_key_id=os.environ.get("SKILL_STUDIO_PASSPORT_KEY_ID", "default"),
            web_dist_dir=web_dist_dir,
        )


# ---------- request models ----------


class AssetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AssetKind
    asset_id: str = Field(min_length=1, max_length=200, description="blade-hub 资产 ID")
    name: str | None = Field(default=None, max_length=300)
    source: str = Field(default="blade-hub", min_length=1, max_length=100)
    source_revision: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] | None = None


class SnapshotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: dict[str, Any]
    source_revision: str | None = Field(default=None, max_length=200)
    expected_hash: str | None = Field(
        default=None,
        description="可选：调用方预先计算的 SHA-256（sha256:<hex> 或 64 位 hex），不一致时拒绝",
    )
    parent_snapshot_hash: str | None = Field(
        default=None,
        max_length=200,
        description="可选：上一版快照 hash，用于 v1 → v2 → v3 演进链",
    )
    note: str | None = Field(
        default=None, max_length=2000, description="可选：本版改动说明"
    )


class SnapshotZipImport(BaseModel):
    """ZIP 导入的 JSON 形态（无需 python-multipart 依赖）。"""

    model_config = ConfigDict(extra="forbid")

    zip_base64: str = Field(min_length=1, description="ZIP 文件内容的 base64")
    filename: str | None = Field(default=None, max_length=300)
    note: str | None = Field(default=None, max_length=2000)
    parent_snapshot_hash: str | None = Field(default=None, max_length=200)
    source_revision: str | None = Field(default=None, max_length=200)


class TargetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    policy_mode: PolicyMode = "eval_unrestricted"


class EnvRefInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=200)
    task_ids: list[str] = Field(default_factory=list)


class BudgetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_seconds: int = Field(default=900, gt=0)
    max_cost_usd: float = Field(default=2.0, ge=0)
    repeats: int = Field(default=1, ge=1, le=50)


class BenchmarkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(
        min_length=1,
        description="Studio 资产 ID（POST /v1/assets 返回的 id，形如 ast_...）",
    )
    snapshot_hash: str = Field(min_length=1, description="不可变快照 SHA-256")
    targets: list[TargetInput] = Field(
        min_length=1, max_length=100, description="Agent × 模型矩阵（支持全部 7 家 Agent）"
    )
    env_ref: EnvRefInput | None = Field(
        default=None,
        description=(
            "Kernel 基准场景（高级模式）。Prompt-First 模式可完全省略，"
            "此时 Studio 自动合成 ``__adhoc__`` 场景并把 prompt 注入 metadata。"
        ),
    )
    prompt: str | None = Field(
        default=None,
        max_length=20000,
        description="Prompt-First：直接描述要让 Agent 用该 Skill 完成的任务",
    )
    test_case_id: str | None = Field(
        default=None,
        max_length=200,
        description="可选：已保存的测试用例 ID，未显式提供 prompt 时从用例读取",
    )
    expected_checks: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Prompt-First：预期检查点（每行一条）",
    )
    budget: BudgetInput = Field(default_factory=BudgetInput)
    metadata: dict[str, Any] = Field(default_factory=dict)
    mode: Literal["stability", "ab"] = Field(
        default="ab",
        description=(
            "stability（推荐）：只跑挂载快照的实验组，多模型 × repeats 稳定性压测；"
            "ab：兼容旧的「无 Skill 对照组 vs 加载 Skill」成对压测。"
            "默认保持 ab 以兼容既有调用方，新工作台显式传 stability。"
        ),
    )
    async_mode: bool = Field(
        default=False,
        description=(
            "True 时立即返回 202 Accepted 并在后台线程池执行，"
            "可通过 GET /v1/benchmarks/{id} 轮询实时进度；"
            "默认 False 保持同步执行（兼容旧调用方）。"
        ),
    )


class RetestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_hash: str = Field(min_length=1, description="新的不可变快照 SHA-256")
    scope: Literal["failed_only", "all"] = Field(
        default="failed_only",
        description="failed_only：仅复测上次存在非 pass 实验观测的模型；all：全矩阵零回归复测",
    )
    repeats: int | None = Field(default=None, ge=1, le=50)
    async_mode: bool = Field(default=True)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TestCaseCreate(BaseModel):
    """Prompt-First 常用用例（Prompt + 预期检查点）。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=300)
    prompt: str = Field(min_length=1, max_length=20000)
    expected_checks: list[str] = Field(default_factory=list, max_length=100)


class AttemptReviewUpsert(BaseModel):
    """人工评定：档位 + 可选分值 + 问题备注（agent/model 可留空自动补全）。"""

    model_config = ConfigDict(extra="forbid")

    rating: Literal["good", "flawed", "bad"]
    score: int | None = Field(default=None, ge=0, le=100)
    note: str = Field(default="", max_length=5000)
    agent: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=200)


class BenchmarkIssueCreate(BaseModel):
    """P0/P1/P2 Bug 登记（attempt_id 可触发 agent/model 自动补全）。"""

    model_config = ConfigDict(extra="forbid")

    severity: Literal["P0", "P1", "P2"]
    title: str = Field(min_length=1, max_length=500)
    detail: str = Field(default="", max_length=20000)
    attempt_id: str | None = Field(default=None, max_length=200)
    agent: str = Field(default="", max_length=100)
    model: str = Field(default="", max_length=200)
    artifact_path: str | None = Field(default=None, max_length=2000)


class BenchmarkIssueUpdate(BaseModel):
    """问题局部更新：只传需要改动的字段。"""

    model_config = ConfigDict(extra="forbid")

    severity: Literal["P0", "P1", "P2"] | None = None
    title: str | None = Field(default=None, max_length=500)
    detail: str | None = Field(default=None, max_length=20000)
    status: Literal["open", "resolved"] | None = None


class PassportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    benchmark_id: str = Field(min_length=1)
    ttl_days: int | None = Field(default=None, gt=0, le=3650)


# ---------- ZIP import helpers ----------


def _safe_zip_path(name: str) -> str:
    raw = name.replace("\\", "/").strip()
    if not raw:
        raise StudioError("zip_invalid_entry", "ZIP 中存在空文件名", 422)
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or "\x00" in raw:
        raise StudioError(
            "zip_absolute_path", f"ZIP 中存在绝对路径：{name!r}", 422
        )
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StudioError(
            "zip_path_traversal",
            f"ZIP 中存在非法/穿越路径：{name!r}",
            422,
        )
    return "/".join(parts)


def _strip_common_prefix(paths: list[str]) -> list[str]:
    """若所有文件都在同一个顶层目录内（``myskill/SKILL.md``），去掉该层。"""
    if not paths:
        return paths
    split_paths = [path.split("/") for path in paths]
    if any(len(parts) == 1 for parts in split_paths):
        return paths
    top = split_paths[0][0]
    if not all(parts[0] == top for parts in split_paths):
        return paths
    return ["/".join(parts[1:]) for parts in split_paths]


def _decode_zip_base64(value: str) -> bytes:
    raw = value.strip()
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    raw = re.sub(r"\s+", "", raw)
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise StudioError(
            "invalid_zip_payload", "zip_base64 不是合法的 base64 内容", 422
        ) from exc


def _parse_multipart_payload(
    body: bytes, content_type: str
) -> tuple[bytes | None, dict[str, str]]:
    """不依赖 python-multipart 的最小 multipart 解析（取首个文件 + 文本字段）。"""
    header = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
    ).encode("utf-8")
    message = email.message_from_bytes(
        header + body, policy=email.policy.default
    )
    zip_bytes: bytes | None = None
    fields: dict[str, str] = {}
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        field_name = part.get_param("name", header="content-disposition") or ""
        if filename:
            if zip_bytes is None:
                zip_bytes = payload
                fields.setdefault("filename", str(filename))
        elif field_name:
            fields[str(field_name)] = payload.decode("utf-8", "replace")
    return zip_bytes, fields


def _extract_zip_skill(
    content: bytes, filename: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """解压并校验 ZIP，返回 ``(snapshot_content, import_meta)``。

    ``snapshot_content`` 只包含 ``files``（内容寻址：同文件树必得同 hash），
    文件名等元信息只出现在响应里，不参与不可变快照 hash。
    """
    if len(content) > MAX_ZIP_BODY_BYTES:
        raise StudioError(
            "zip_too_large",
            f"ZIP 体积超过上限 {MAX_ZIP_BODY_BYTES} 字节",
            413,
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise StudioError("invalid_zip", "上传内容不是合法的 ZIP 文件", 422) from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise StudioError(
                "zip_too_many_files",
                f"ZIP 文件数 {len(infos)} 超过上限 {MAX_ZIP_FILES}",
                413,
            )
        total_uncompressed = sum(max(0, info.file_size) for info in infos)
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise StudioError(
                "zip_too_large",
                f"ZIP 解压后体积 {total_uncompressed} 超过上限"
                f" {MAX_ZIP_UNCOMPRESSED_BYTES} 字节",
                413,
            )

        raw_paths = [_safe_zip_path(info.filename) for info in infos]
        if len(set(raw_paths)) != len(raw_paths):
            raise StudioError(
                "zip_duplicate_path", "ZIP 中存在重复文件路径", 422
            )
        final_paths = _strip_common_prefix(raw_paths)
        if len(set(final_paths)) != len(final_paths):
            raise StudioError(
                "zip_duplicate_path", "ZIP 去顶层目录后存在重复文件路径", 422
            )

        files: list[dict[str, Any]] = []
        for final_path, info in zip(final_paths, infos):
            try:
                data = archive.read(info)
            except (
                zipfile.BadZipFile,
                RuntimeError,
                OSError,
                EOFError,
                zlib.error,
            ) as exc:
                raise StudioError(
                    "invalid_zip",
                    f"ZIP 条目损坏或无法解压：{info.filename!r}",
                    422,
                ) from exc
            entry: dict[str, Any] = {"path": final_path}
            try:
                entry["content"] = data.decode("utf-8")
            except UnicodeDecodeError:
                entry["content"] = base64.b64encode(data).decode("ascii")
                entry["encoding"] = "base64"
            if (info.external_attr >> 16) & 0o111:
                entry["executable"] = True
            files.append(entry)

    files.sort(key=lambda item: str(item["path"]))
    if not any(item["path"] == REQUIRED_SKILL_FILE for item in files):
        raise StudioError(
            "skill_md_missing",
            f"ZIP 包根目录必须包含 {REQUIRED_SKILL_FILE}",
            422,
        )
    return {
        "files": files,
    }, {
        "filename": filename,
        "file_count": len(files),
        "uncompressed_bytes": total_uncompressed,
    }


# ---------- snapshot diff helpers ----------


def _snapshot_files(snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    content = snapshot.get("content")
    content = content if isinstance(content, Mapping) else {}
    files = content.get("files")
    result: dict[str, dict[str, Any]] = {}
    if isinstance(files, list):
        for item in files:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                result[str(item["path"])] = dict(item)
    return result


def _file_signature(entry: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        entry.get("content"),
        entry.get("encoding"),
        bool(entry.get("executable")),
    )


def _is_binary_entry(entry: Mapping[str, Any] | None) -> bool:
    if entry is None:
        return False
    return str(entry.get("encoding") or "").lower() == "base64"


def _text_of(entry: Mapping[str, Any] | None) -> str:
    if entry is None:
        return ""
    content = entry.get("content")
    return content if isinstance(content, str) else ""


def _unified_diff_for(
    path: str,
    left_entry: Mapping[str, Any] | None,
    right_entry: Mapping[str, Any] | None,
) -> tuple[str, bool, int, int]:
    """返回 (unified_diff, binary, left_lines, right_lines)。"""
    binary = _is_binary_entry(left_entry) or _is_binary_entry(right_entry)
    left_text = _text_of(left_entry)
    right_text = _text_of(right_entry)
    left_lines = len(left_text.splitlines())
    right_lines = len(right_text.splitlines())
    if binary:
        marker = (
            "Binary file added (base64)"
            if left_entry is None
            else "Binary file removed (base64)"
            if right_entry is None
            else "Binary file differs (base64)"
        )
        return f"# {path}: {marker}\n", True, left_lines, right_lines
    diff_iter = difflib.unified_diff(
        left_text.splitlines(keepends=True),
        right_text.splitlines(keepends=True),
        fromfile=f"left/{path}" if left_entry is not None else "/dev/null",
        tofile=f"right/{path}" if right_entry is not None else "/dev/null",
        lineterm="\n",
    )
    return "".join(diff_iter), False, left_lines, right_lines


def _compute_snapshot_diff(
    left: Mapping[str, Any], right: Mapping[str, Any]
) -> dict[str, Any]:
    left_files = _snapshot_files(left)
    right_files = _snapshot_files(right)
    added = sorted(set(right_files) - set(left_files))
    removed = sorted(set(left_files) - set(right_files))
    modified: list[str] = []
    unchanged = 0
    entries: list[dict[str, Any]] = []

    for path in added:
        diff, binary, left_lines, right_lines = _unified_diff_for(
            path, None, right_files[path]
        )
        entries.append(
            {
                "path": path,
                "status": "added",
                "binary": binary,
                "left_lines": left_lines,
                "right_lines": right_lines,
                "unified_diff": diff,
            }
        )
    for path in removed:
        diff, binary, left_lines, right_lines = _unified_diff_for(
            path, left_files[path], None
        )
        entries.append(
            {
                "path": path,
                "status": "removed",
                "binary": binary,
                "left_lines": left_lines,
                "right_lines": right_lines,
                "unified_diff": diff,
            }
        )
    for path in sorted(set(left_files) & set(right_files)):
        if _file_signature(left_files[path]) == _file_signature(right_files[path]):
            unchanged += 1
            continue
        modified.append(path)
        diff, binary, left_lines, right_lines = _unified_diff_for(
            path, left_files[path], right_files[path]
        )
        entries.append(
            {
                "path": path,
                "status": "modified",
                "binary": binary,
                "left_lines": left_lines,
                "right_lines": right_lines,
                "unified_diff": diff,
            }
        )

    return {
        "left": {
            "snapshot_hash": left.get("snapshot_hash"),
            "studio_asset_id": left.get("studio_asset_id"),
            "kind": left.get("kind"),
            "asset_id": left.get("asset_id"),
        },
        "right": {
            "snapshot_hash": right.get("snapshot_hash"),
            "studio_asset_id": right.get("studio_asset_id"),
            "kind": right.get("kind"),
            "asset_id": right.get("asset_id"),
        },
        "summary": {
            "added": len(added),
            "removed": len(removed),
            "modified": len(modified),
            "unchanged": unchanged,
            "changed": len(added) + len(removed) + len(modified),
            "left_files": len(left_files),
            "right_files": len(right_files),
        },
        "added": added,
        "removed": removed,
        "modified": modified,
        "files": entries,
        "unified_diff": "".join(
            entry["unified_diff"] for entry in entries if entry["unified_diff"]
        ),
    }


# ---------- benchmark helpers ----------


def _slug(value: str, max_len: int = 20) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()[:max_len]
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned or 'x'}_{digest}"


def _normalize_expected_checks(values: list[str] | None) -> list[str]:
    checks: list[str] = []
    for item in values or []:
        text = str(item).strip()
        if text and text not in checks:
            checks.append(text)
    return checks


def _prepare_benchmark_payload(
    payload: BenchmarkCreate, database: StudioDB
) -> BenchmarkCreate:
    """归一 Prompt-First / Kernel 基准场景两种启动方式。

    - 只给 ``test_case_id`` 时从 DB 读取 prompt 与预期检查点；
    - 未提供 ``env_ref`` 时合成 ``__adhoc__`` 场景，并把 prompt / 检查点写进
      RunSpec metadata（内核据此驱动 Agent，无需预置 Kernel env）；
    - 既没有 ``env_ref`` 又没有 prompt → 422 统一业务错误。
    """
    prompt = (payload.prompt or "").strip()
    expected_checks = _normalize_expected_checks(payload.expected_checks)
    test_case_name: str | None = None

    if payload.test_case_id:
        test_case = database.get_test_case(payload.test_case_id)
        if test_case["asset_pk"] != payload.asset_id:
            raise StudioError(
                "test_case_asset_mismatch",
                f"测试用例 {payload.test_case_id!r} 不属于资产 {payload.asset_id!r}",
                422,
            )
        if not prompt:
            prompt = str(test_case["prompt"]).strip()
        if not expected_checks:
            expected_checks = _normalize_expected_checks(
                list(test_case.get("expected_checks") or [])
            )
        test_case_name = str(test_case["name"])

    metadata = dict(payload.metadata)
    env_ref = payload.env_ref
    if env_ref is None:
        if not prompt:
            raise StudioError(
                "missing_env_or_prompt",
                "必须提供 env_ref（Kernel 基准场景）或 prompt / test_case_id"
                "（自定义测试 Prompt）之一",
                422,
            )
        env_ref = EnvRefInput(
            name=ADHOC_ENV_NAME, version=ADHOC_ENV_VERSION, task_ids=[]
        )
        metadata[ADHOC_PROMPT_METADATA_KEY] = prompt
        if expected_checks:
            metadata["expected_checks"] = expected_checks
        if test_case_name:
            metadata["test_case_name"] = test_case_name
    elif test_case_name:
        metadata.setdefault("test_case_name", test_case_name)

    return payload.model_copy(
        update={
            "env_ref": env_ref,
            "prompt": prompt or None,
            "expected_checks": expected_checks,
            "metadata": metadata,
        }
    )


def _resolved_env_ref(payload: BenchmarkCreate) -> EnvRefInput:
    """兜底返回 EnvRefInput（正常路径下 payload 已被归一为 ``__adhoc__``）。"""
    return payload.env_ref or EnvRefInput(
        name=ADHOC_ENV_NAME, version=ADHOC_ENV_VERSION, task_ids=[]
    )


def _compute_run_spec_hash(snapshot: dict[str, Any], payload: BenchmarkCreate) -> str:
    core: dict[str, Any] = {
        "asset": {
            "kind": snapshot["kind"],
            "asset_id": snapshot["asset_id"],
            "source": snapshot["source"],
            "snapshot_hash": snapshot["snapshot_hash"],
        },
        "targets": [target.model_dump(mode="json") for target in payload.targets],
        "env_ref": (
            payload.env_ref.model_dump(mode="json")
            if payload.env_ref is not None
            else None
        ),
        "budget": payload.budget.model_dump(mode="json"),
        "mode": payload.mode,
    }
    # Prompt-First：prompt / 检查点参与身份，避免「同快照不同任务」复用一个 spec hash。
    if payload.prompt:
        core["prompt"] = payload.prompt
        core["expected_checks"] = list(payload.expected_checks)
    return sha256_prefixed(canonical_json(core))


def _asset_payload(asset: Mapping[str, Any], snapshot: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "studio_asset_id": asset["id"],
        "kind": asset["kind"],
        "asset_id": asset["asset_id"],
        "name": asset["name"],
        "source": asset["source"],
        "source_revision": snapshot.get("source_revision"),
    }


class BenchmarkProgressTracker:
    """线程安全的逐目标实时进度跟踪器（异步压测写入 SQLite）。"""

    def __init__(
        self,
        database: StudioDB,
        benchmark_id: str,
        *,
        mode: str,
        targets: list[TargetInput],
        repeats: int,
    ) -> None:
        self._lock = threading.Lock()
        self._database = database
        self._benchmark_id = benchmark_id
        self._mode = mode
        self._repeats = repeats
        self._entries: list[dict[str, Any]] = [
            {
                "index": index,
                "agent": target.agent,
                "model": target.model,
                "policy_mode": target.policy_mode,
                "status": "pending",
                "run_id": None,
                "attempt_ids": [],
                "control_run_id": None,
                "control_attempt_ids": [],
                "runs": [],
                "error": None,
            }
            for index, target in enumerate(targets)
        ]
        self._persist_locked()

    # ---------- public API ----------

    def entry(self, index: int) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._entries[index])

    def update(self, index: int, entry: Mapping[str, Any]) -> None:
        with self._lock:
            self._entries[index] = copy.deepcopy(dict(entry))
            self._persist_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    # ---------- internals ----------

    def _snapshot_locked(self) -> dict[str, Any]:
        entries = copy.deepcopy(self._entries)
        total = len(entries)
        completed = sum(1 for entry in entries if entry["status"] == "completed")
        failed = sum(1 for entry in entries if entry["status"] == "failed")
        running = sum(1 for entry in entries if entry["status"] == "running")
        return {
            "mode": self._mode,
            "repeats": self._repeats,
            "total_targets": total,
            "completed_targets": completed,
            "failed_targets": failed,
            "running_targets": running,
            "pending_targets": total - completed - failed - running,
            "targets": entries,
        }

    def _persist_locked(self) -> None:
        self._database.update_benchmark_progress(
            self._benchmark_id, self._snapshot_locked()
        )


def _observation(
    *,
    repeat: int,
    target: TargetInput,
    mode: str,
    treatment: Mapping[str, Any],
    control: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "index": 0,
        "repeat": repeat,
        "agent": target.agent,
        "model": target.model,
        "policy_mode": target.policy_mode,
        "mode": mode,
        "control": dict(control) if control is not None else None,
        "treatment": dict(treatment),
    }


def _execute_target(
    client: OctagonClient,
    *,
    benchmark_id: str,
    target: TargetInput,
    target_index: int,
    mode: Literal["stability", "ab"],
    env_ref: EnvRef,
    budget: BudgetSpec,
    asset_ref: AssetRef,
    common_metadata: Mapping[str, Any],
    tracker: BenchmarkProgressTracker,
) -> list[dict[str, Any]]:
    """执行单个矩阵目标（stability：仅实验组；ab：对照组 + 实验组）。"""
    tag = _slug(f"{target.agent}:{target.model}")
    target_spec = TargetSpec(
        agent=target.agent,
        model=target.model,
        policy_mode=target.policy_mode,
    )
    entry = tracker.entry(target_index)
    entry["status"] = "running"
    tracker.update(target_index, entry)

    observations: list[dict[str, Any]] = []
    try:
        if mode == "stability":
            treatment_run_id = f"{benchmark_id}-t{target_index}-{tag}"
            treatment_spec = RunSpec(
                run_id=treatment_run_id,
                target=target_spec,
                env_ref=env_ref,
                assets=[asset_ref],
                budget=budget,
                metadata={
                    **common_metadata,
                    "role": "treatment",
                    "mode": "stability",
                },
            )
            treatment_run = client.create_run(
                treatment_spec,
                idempotency_key=f"{benchmark_id}:treatment:{target_index}:{tag}",
            )
            entry["run_id"] = treatment_run.run_id
            entry["attempt_ids"] = list(treatment_run.attempt_ids)
            tracker.update(target_index, entry)

            for repeat_index, attempt_id in enumerate(treatment_run.attempt_ids):
                entry["runs"].append(
                    {
                        "repeat": repeat_index,
                        "role": "treatment",
                        "run_id": treatment_run.run_id,
                        "attempt_id": attempt_id,
                        "status": "running",
                        "decision": None,
                    }
                )
                tracker.update(target_index, entry)

                treatment_evidence, treatment_verdict = client.collect_attempt(
                    attempt_id
                )
                entry["runs"][-1].update(
                    {
                        "status": "completed",
                        "decision": treatment_verdict.decision,
                        "verdict_id": treatment_verdict.verdict_id,
                        "execution_status": treatment_evidence.execution_status,
                    }
                )
                tracker.update(target_index, entry)
                observations.append(
                    _observation(
                        repeat=repeat_index,
                        target=target,
                        mode=mode,
                        control=None,
                        treatment={
                            "run_id": treatment_run.run_id,
                            "attempt_id": attempt_id,
                            "baseline_attempt_id": None,
                            "evidence": treatment_evidence.model_dump(mode="json"),
                            "verdict": treatment_verdict.model_dump(mode="json"),
                        },
                    )
                )
        else:
            control_run_id = f"{benchmark_id}-c{target_index}-{tag}"
            treatment_run_id = f"{benchmark_id}-t{target_index}-{tag}"
            control_spec = RunSpec(
                run_id=control_run_id,
                target=target_spec,
                env_ref=env_ref,
                assets=[],
                budget=budget,
                metadata={**common_metadata, "role": "control"},
            )
            treatment_spec = RunSpec(
                run_id=treatment_run_id,
                target=target_spec,
                env_ref=env_ref,
                assets=[asset_ref],
                budget=budget,
                metadata={**common_metadata, "role": "treatment"},
            )
            control_run = client.create_run(
                control_spec,
                idempotency_key=f"{benchmark_id}:control:{target_index}:{tag}",
            )
            treatment_run = client.create_run(
                treatment_spec,
                idempotency_key=f"{benchmark_id}:treatment:{target_index}:{tag}",
            )
            if (
                not control_run.attempt_ids
                or len(control_run.attempt_ids) != len(treatment_run.attempt_ids)
            ):
                raise StudioError(
                    "attempt_count_mismatch",
                    f"target {target.agent}/{target.model} 的对照组与实验组 attempt 数不一致"
                    f"（{len(control_run.attempt_ids)} vs {len(treatment_run.attempt_ids)}）",
                    502,
                )
            entry["control_run_id"] = control_run.run_id
            entry["control_attempt_ids"] = list(control_run.attempt_ids)
            entry["run_id"] = treatment_run.run_id
            entry["attempt_ids"] = list(treatment_run.attempt_ids)
            tracker.update(target_index, entry)

            for pair_index, (control_attempt, treatment_attempt) in enumerate(
                zip(control_run.attempt_ids, treatment_run.attempt_ids)
            ):
                entry["runs"].append(
                    {
                        "repeat": pair_index,
                        "role": "treatment",
                        "run_id": treatment_run.run_id,
                        "attempt_id": treatment_attempt,
                        "control_attempt_id": control_attempt,
                        "status": "running",
                        "decision": None,
                    }
                )
                tracker.update(target_index, entry)

                control_evidence, control_verdict = client.collect_attempt(
                    control_attempt
                )
                treatment_evidence, treatment_verdict = client.collect_attempt(
                    treatment_attempt, baseline_attempt_id=control_attempt
                )
                entry["runs"][-1].update(
                    {
                        "status": "completed",
                        "decision": treatment_verdict.decision,
                        "verdict_id": treatment_verdict.verdict_id,
                        "execution_status": treatment_evidence.execution_status,
                    }
                )
                tracker.update(target_index, entry)
                observations.append(
                    _observation(
                        repeat=pair_index,
                        target=target,
                        mode=mode,
                        control={
                            "run_id": control_run.run_id,
                            "attempt_id": control_attempt,
                            "evidence": control_evidence.model_dump(mode="json"),
                            "verdict": control_verdict.model_dump(mode="json"),
                        },
                        treatment={
                            "run_id": treatment_run.run_id,
                            "attempt_id": treatment_attempt,
                            "baseline_attempt_id": control_attempt,
                            "evidence": treatment_evidence.model_dump(mode="json"),
                            "verdict": treatment_verdict.model_dump(mode="json"),
                        },
                    )
                )
    except Exception as exc:  # noqa: BLE001 - 记录失败进度后原样抛出
        failed_entry = tracker.entry(target_index)
        failed_entry["status"] = "failed"
        failed_entry["error"] = {
            "code": getattr(exc, "code", None) or exc.__class__.__name__,
            "message": getattr(exc, "message", None) or str(exc),
        }
        tracker.update(target_index, failed_entry)
        raise

    completed_entry = tracker.entry(target_index)
    completed_entry["status"] = "completed"
    tracker.update(target_index, completed_entry)
    return observations


def _execute_benchmark(
    client: OctagonClient,
    *,
    tracker: BenchmarkProgressTracker,
    benchmark_id: str,
    asset: dict[str, Any],
    snapshot: dict[str, Any],
    payload: BenchmarkCreate,
    created_at: str,
    parent_benchmark_id: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """执行一次压测矩阵。

    - ``payload.mode == "stability"``：只提交携带快照的 treatment RunSpec，
      每个 target 一个 run（``budget.repeats`` 由内核展开为多次 attempt），
      目标间用 ``ThreadPoolExecutor(max_workers=4)`` 并发执行；
    - ``payload.mode == "ab"``：保持旧的 control vs treatment 成对语义，顺序执行；
    - 全程通过 ``tracker`` 实时落盘逐目标进度（run_id / attempt_id / status）。
    """
    env_ref_input = _resolved_env_ref(payload)
    env_ref = EnvRef(
        name=env_ref_input.name,
        version=env_ref_input.version,
        task_ids=list(env_ref_input.task_ids),
    )
    budget = BudgetSpec(
        timeout_seconds=payload.budget.timeout_seconds,
        max_cost_usd=payload.budget.max_cost_usd,
        repeats=payload.budget.repeats,
    )
    snapshot_hash = snapshot["snapshot_hash"]
    asset_ref = AssetRef(
        kind=snapshot["kind"],
        source=snapshot["source"],
        asset_id=snapshot["asset_id"],
        snapshot_hash=snapshot_hash,
    )
    base_metadata = dict(payload.metadata)
    base_metadata.setdefault("caller", "skill-studio")
    base_metadata.setdefault("trigger", "studio")
    common_metadata = {
        **base_metadata,
        "benchmark_id": benchmark_id,
        "asset_kind": snapshot["kind"],
        "asset_id": snapshot["asset_id"],
        "snapshot_hash": snapshot_hash,
    }

    def run_target(index: int) -> list[dict[str, Any]]:
        return _execute_target(
            client,
            benchmark_id=benchmark_id,
            target=payload.targets[index],
            target_index=index,
            mode=payload.mode,
            env_ref=env_ref,
            budget=budget,
            asset_ref=asset_ref,
            common_metadata=common_metadata,
            tracker=tracker,
        )

    results: dict[int, list[dict[str, Any]]] = {}
    if payload.mode == "stability":
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {
                index: pool.submit(run_target, index)
                for index in range(len(payload.targets))
            }
        for index in sorted(futures):
            results[index] = futures[index].result()
    else:
        for index in range(len(payload.targets)):
            results[index] = run_target(index)

    observations: list[dict[str, Any]] = []
    for index in sorted(results):
        for observation in results[index]:
            observation["index"] = len(observations)
            observations.append(observation)

    result: dict[str, Any] = {
        "benchmark_id": benchmark_id,
        "status": "completed",
        "mode": payload.mode,
        "async_mode": payload.async_mode,
        "parent_benchmark_id": parent_benchmark_id,
        "asset": _asset_payload(asset, snapshot),
        "snapshot_hash": snapshot_hash,
        "run_spec_hash": _compute_run_spec_hash(snapshot, payload),
        "env_ref": env_ref_input.model_dump(mode="json"),
        "budget": payload.budget.model_dump(mode="json"),
        "targets": [target.model_dump(mode="json") for target in payload.targets],
        "metadata": payload.metadata,
        "observations": observations,
        "created_at": created_at,
        "completed_at": utc_now(),
    }
    if extra:
        result.update(dict(extra))
    return result

# ---------- attempt reviews / artifacts helpers ----------


def _attempt_owner_index(
    benchmark: Mapping[str, Any],
) -> dict[str, tuple[str, str]]:
    """从 benchmark observations 建立 ``attempt_id -> (agent, model)`` 索引。"""
    result = benchmark.get("result")
    result = result if isinstance(result, Mapping) else {}
    owners: dict[str, tuple[str, str]] = {}
    for observation in result.get("observations") or []:
        if not isinstance(observation, Mapping):
            continue
        agent = str(observation.get("agent") or "").strip()
        model = str(observation.get("model") or "").strip()
        # treatment 优先（人工评定针对实验组产物），control 仅作兜底。
        for role in ("treatment", "control"):
            entry = observation.get(role)
            if not isinstance(entry, Mapping):
                continue
            attempt = entry.get("attempt_id")
            if isinstance(attempt, str) and attempt.strip():
                owners.setdefault(attempt.strip(), (agent, model))
    return owners


_ARTIFACT_CHILD_KEYS: tuple[str, ...] = (
    "files",
    "steps",
    "items",
    "artifacts",
    "entries",
    "dirs",
    "directories",
    "children",
    "nodes",
)
_ARTIFACT_SIZE_KEYS: tuple[str, ...] = ("size_bytes", "size", "bytes")

#: 构建噪声 / 隐藏临时目录标记（大小写不敏感，统一用 ``/`` 归一比较）。
_ARTIFACT_NOISE_DIR_MARKERS: tuple[str, ...] = (
    "bin/debug",
    "bin/release",
    "obj/",
    "/obj/",
    "__pycache__",
    "node_modules",
    ".git/",
    ".svn/",
    ".hg/",
    ".idea/",
    ".vs/",
    ".venv/",
    "venv/",
)

#: 构建噪声扩展名（且优先于交付物判定，防止 ``.deps.json`` 被当成 JSON 交付物）。
_ARTIFACT_NOISE_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".pyd",
    ".dll",
    ".pdb",
    ".exe",
    ".deps.json",
    ".runtimeconfig.json",
    ".class",
    ".o",
    ".obj",
    ".a",
    ".lib",
    ".so",
    ".dylib",
)

_ARTIFACT_DELIVERABLE_SUFFIXES: tuple[str, ...] = (
    ".docx",
    ".pptx",
    ".pdf",
    ".xlsx",
    ".md",
    ".html",
    ".htm",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".csv",
    ".txt",
    ".json",
)

_ARTIFACT_KIND_BY_SUFFIX: dict[str, str] = {
    ".docx": "office",
    ".pptx": "office",
    ".pdf": "office",
    ".xlsx": "office",
    ".md": "markdown",
    ".html": "html",
    ".htm": "html",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".svg": "image",
    ".gif": "image",
    ".txt": "text",
    ".csv": "text",
    ".json": "text",
    ".yaml": "text",
    ".yml": "text",
    ".xml": "text",
    ".log": "text",
    ".py": "code",
    ".sh": "code",
    ".js": "code",
    ".ts": "code",
    ".tsx": "code",
    ".css": "code",
    ".go": "code",
    ".rs": "code",
}

#: deliverable 内部排序：office / markdown / html / image 最前，其余交付物随后。
_ARTIFACT_DELIVERABLE_KIND_ORDER: dict[str, int] = {
    "office": 0,
    "markdown": 1,
    "html": 2,
    "image": 3,
    "text": 4,
    "code": 5,
    "binary": 6,
}
_ARTIFACT_CATEGORY_ORDER: dict[str, int] = {
    "deliverable": 0,
    "auxiliary": 1,
    "noise": 2,
}


def _artifact_path_suffix(normalized_path: str) -> str:
    for suffix in _ARTIFACT_NOISE_SUFFIXES:
        if normalized_path.endswith(suffix):
            return suffix
    return ""


def _artifact_kind(normalized_path: str) -> str:
    for suffix, kind in _ARTIFACT_KIND_BY_SUFFIX.items():
        if normalized_path.endswith(suffix):
            return kind
    return "binary"


def _artifact_category(normalized_path: str) -> str:
    parts = [part for part in normalized_path.split("/") if part]
    # 隐藏目录 / 隐藏临时文件 / Office 锁文件（~$xxx.docx）一律视为噪声。
    if any(part.startswith(".") or part.startswith("~$") for part in parts):
        return "noise"
    if _artifact_path_suffix(normalized_path):
        return "noise"
    lowered = normalized_path.lower()
    if any(marker in lowered for marker in _ARTIFACT_NOISE_DIR_MARKERS):
        return "noise"
    for suffix in _ARTIFACT_DELIVERABLE_SUFFIXES:
        if lowered.endswith(suffix):
            return "deliverable"
    return "auxiliary"


def _artifact_sort_key(entry: Mapping[str, Any]) -> tuple[int, int, str]:
    category = str(entry.get("category") or "auxiliary")
    path = str(entry.get("path") or "").lower()
    if category == "deliverable":
        kind_rank = _ARTIFACT_DELIVERABLE_KIND_ORDER.get(
            str(entry.get("kind") or "binary"), 6
        )
        return (0, kind_rank, path)
    return (_ARTIFACT_CATEGORY_ORDER.get(category, 1), 0, path)


def _artifact_size(node: Mapping[str, Any]) -> int | None:
    for key in _ARTIFACT_SIZE_KEYS:
        value = node.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def _artifact_file_nodes(payload: Any) -> list[Mapping[str, Any]]:
    """兼容 ``{'files': [...]}`` / ``{'steps': [...]}`` / 目录树 / 裸列表。"""
    found: list[Mapping[str, Any]] = []
    seen: set[str] = set()

    def walk(node: Any, depth: int) -> None:
        if depth > 32:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
            return
        if not isinstance(node, Mapping):
            return
        has_children = False
        for key in _ARTIFACT_CHILD_KEYS:
            child = node.get(key)
            if isinstance(child, (list, Mapping)):
                has_children = True
                walk(child, depth + 1)
        if has_children:
            return
        path = node.get("path")
        if not (isinstance(path, str) and path.strip()):
            return
        if not (
            any(key in node for key in _ARTIFACT_SIZE_KEYS)
            or "type" in node
            or "media_type" in node
        ):
            return
        key = path.strip()
        if key in seen:
            return
        seen.add(key)
        found.append(node)

    walk(payload, 0)
    return found


def _quoted_artifact_path(path: str) -> str:
    return quote(str(path or "").lstrip("/"), safe="/")


def _describe_artifacts(
    run_id: str, attempt_id: str, payload: Any
) -> list[dict[str, Any]]:
    """把 Kernel 产物结构归一为带 category / kind / 预览 URL 的扁平列表。"""
    run_segment = quote(str(run_id), safe="")
    attempt_segment = quote(str(attempt_id), safe="")
    entries: list[dict[str, Any]] = []
    for node in _artifact_file_nodes(payload):
        raw_path = str(node.get("path") or "").strip().replace("\\", "/")
        if not raw_path:
            continue
        normalized = raw_path.lstrip("/")
        quoted_path = _quoted_artifact_path(normalized)
        entries.append(
            {
                "path": normalized,
                "name": normalized.rsplit("/", 1)[-1],
                "size_bytes": _artifact_size(node),
                "category": _artifact_category(normalized),
                "kind": _artifact_kind(normalized.lower()),
                "preview_url": (
                    f"/v1/kernel/runs/{run_segment}/attempts/{attempt_segment}"
                    f"/artifact-previews/{quoted_path}"
                ),
                "content_url": (
                    f"/v1/kernel/runs/{run_segment}/attempts/{attempt_segment}"
                    f"/artifacts/{quoted_path}"
                ),
            }
        )
    entries.sort(key=_artifact_sort_key)
    return entries


#: 内核站内 URL（``/api/runs/...`` 或 ``/runs/...``，可带绝对 origin）。
_INTERNAL_KERNEL_URL_RE = re.compile(
    r"^(?:https?://[^/\s]+)?(?:/api)?(?P<rest>/runs(?:/|$).*)$", re.S
)


def _rewrite_kernel_url(value: str) -> str:
    match = _INTERNAL_KERNEL_URL_RE.match(value)
    if match is None:
        return value
    return "/v1/kernel" + match.group("rest")


def _rewrite_kernel_urls(value: Any) -> Any:
    """递归把预览描述符里的内核站内 URL 改写为同源 ``/v1/kernel/...``。"""
    if isinstance(value, str):
        return _rewrite_kernel_url(value)
    if isinstance(value, list):
        return [_rewrite_kernel_urls(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _rewrite_kernel_urls(item) for key, item in value.items()}
    return value


# ---------- app factory ----------


def create_app(
    *,
    db: StudioDB | None = None,
    octagon_client: OctagonClient | None = None,
    settings: StudioSettings | None = None,
) -> FastAPI:
    resolved_settings = settings or StudioSettings.from_env()
    database = db or StudioDB(resolved_settings.db_path)
    client_holder: dict[str, OctagonClient | None] = {"client": octagon_client}
    client_lock = threading.Lock()

    def get_client() -> OctagonClient:
        with client_lock:
            if client_holder["client"] is None:
                client_holder["client"] = OctagonClient(
                    resolved_settings.octagon_base_url,
                    token=resolved_settings.octagon_token,
                    timeout=resolved_settings.octagon_timeout_seconds,
                    wait_timeout=resolved_settings.octagon_wait_timeout_seconds,
                    poll_interval=resolved_settings.octagon_poll_interval_seconds,
                )
            client = client_holder["client"]
        assert client is not None
        return client

    def _proxy_error(exc: OctagonError, what: str) -> StudioError:
        return StudioError(
            "octagon_error",
            f"Octagon 内核{what}调用失败：{exc.message}",
            502,
        )

    def _validate_targets(targets: list[TargetInput]) -> None:
        seen: set[tuple[str, str, str]] = set()
        for target in targets:
            key = (target.agent, target.model, target.policy_mode)
            if key in seen:
                raise StudioError(
                    "duplicate_target",
                    f"重复的矩阵目标：{target.agent}/{target.model}/{target.policy_mode}",
                    422,
                )
            seen.add(key)

    def _start_benchmark(
        *,
        asset: dict[str, Any],
        snapshot: dict[str, Any],
        payload: BenchmarkCreate,
        parent_benchmark_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], int]:
        run_spec_hash = _compute_run_spec_hash(snapshot, payload)
        record = database.create_benchmark(
            asset_pk=asset["id"],
            snapshot_hash=snapshot["snapshot_hash"],
            request=payload.model_dump(mode="json"),
            run_spec_hash=run_spec_hash,
            mode=payload.mode,
            parent_benchmark_id=parent_benchmark_id,
        )
        benchmark_id = record["benchmark_id"]
        tracker = BenchmarkProgressTracker(
            database,
            benchmark_id,
            mode=payload.mode,
            targets=list(payload.targets),
            repeats=payload.budget.repeats,
        )

        async_mode = payload.async_mode

        if async_mode:
            def _background() -> None:
                try:
                    result = _execute_benchmark(
                        get_client(),
                        tracker=tracker,
                        benchmark_id=benchmark_id,
                        asset=asset,
                        snapshot=snapshot,
                        payload=payload,
                        created_at=record["created_at"],
                        parent_benchmark_id=parent_benchmark_id,
                        extra=extra,
                    )
                except OctagonError as exc:
                    database.fail_benchmark(
                        benchmark_id,
                        {
                            "code": exc.code or "octagon_error",
                            "message": exc.message,
                            "status_code": exc.status_code,
                        },
                    )
                    return
                except StudioError as exc:
                    database.fail_benchmark(
                        benchmark_id,
                        {
                            "code": exc.code,
                            "message": exc.message,
                            "status_code": exc.status_code,
                        },
                    )
                    return
                except Exception as exc:  # noqa: BLE001 - 后台线程必须落盘失败原因
                    database.fail_benchmark(
                        benchmark_id,
                        {
                            "code": "internal_error",
                            "message": str(exc),
                            "status_code": 500,
                        },
                    )
                    return
                database.complete_benchmark(benchmark_id, result)

            threading.Thread(
                target=_background,
                daemon=True,
                name=f"benchmark-{benchmark_id}",
            ).start()

            body: dict[str, Any] = {
                "benchmark_id": benchmark_id,
                "status": "running",
                "mode": payload.mode,
                "async_mode": True,
                "parent_benchmark_id": parent_benchmark_id,
                "asset": _asset_payload(asset, snapshot),
                "snapshot_hash": snapshot["snapshot_hash"],
                "run_spec_hash": run_spec_hash,
                "env_ref": _resolved_env_ref(payload).model_dump(mode="json"),
                "budget": payload.budget.model_dump(mode="json"),
                "targets": [
                    target.model_dump(mode="json") for target in payload.targets
                ],
                "metadata": payload.metadata,
                "observations": [],
                "progress": tracker.snapshot(),
                "created_at": record["created_at"],
                "completed_at": None,
            }
            if extra:
                body.update(dict(extra))
            return body, 202

        try:
            result = _execute_benchmark(
                get_client(),
                tracker=tracker,
                benchmark_id=benchmark_id,
                asset=asset,
                snapshot=snapshot,
                payload=payload,
                created_at=record["created_at"],
                parent_benchmark_id=parent_benchmark_id,
                extra=extra,
            )
        except OctagonError as exc:
            database.fail_benchmark(
                benchmark_id,
                {
                    "code": exc.code or "octagon_error",
                    "message": exc.message,
                    "status_code": exc.status_code,
                },
            )
            raise StudioError(
                "octagon_error",
                f"Octagon 内核调用失败：{exc.message}",
                502,
            ) from exc
        except StudioError as exc:
            database.fail_benchmark(
                benchmark_id,
                {
                    "code": exc.code,
                    "message": exc.message,
                    "status_code": exc.status_code,
                },
            )
            raise
        except BaseException:  # noqa: BLE001 - 落盘失败记录后原样抛出
            database.fail_benchmark(
                benchmark_id,
                {
                    "code": "internal_error",
                    "message": "benchmark execution aborted",
                    "status_code": 500,
                },
            )
            raise
        database.complete_benchmark(benchmark_id, result)
        return result, 201

    app = FastAPI(
        title="Octagon Skill Studio",
        version=__version__,
        description=(
            "独立 Skill Studio：blade-hub 资产快照、多模型稳定性压测与 "
            "SkillPassport 认证"
        ),
    )
    app.state.db = database
    app.state.settings = resolved_settings
    app.state.get_octagon_client = get_client

    @app.exception_handler(StudioError)
    async def _studio_error_handler(
        _request: Request, exc: StudioError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = []
        for item in exc.errors():
            location = ".".join(str(part) for part in item.get("loc", ()))
            details.append(f"{location}: {item.get('msg')}")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "; ".join(details) or "request validation failed",
                }
            },
        )

    # ---------- meta ----------

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "octagon-skill-studio", "version": __version__}

    @app.get("/v1/capabilities")
    def capabilities() -> dict[str, Any]:
        return {
            "service": "octagon-skill-studio",
            "version": __version__,
            "supported_agents": list(SUPPORTED_AGENTS),
            "asset_kinds": list(ASSET_KINDS),
            "benchmark_modes": ["stability", "ab"],
            "kernel_web_base_url": resolved_settings.kernel_web_base_url,
            "contracts": {
                "run_spec": RUN_SPEC_SCHEMA_VERSION,
                "evidence_bundle": EVIDENCE_BUNDLE_SCHEMA_VERSION,
                "verdict": VERDICT_SCHEMA_VERSION,
                "provenance": PROVENANCE_SCHEMA_VERSION,
            },
            "passport_schema_version": PASSPORT_SCHEMA_VERSION,
            "passport_generator": {
                "name": GENERATOR_NAME,
                "version": GENERATOR_VERSION,
            },
        }

    # ---------- assets & snapshots ----------

    @app.post("/v1/assets", status_code=201)
    def register_asset(payload: AssetCreate) -> dict[str, Any]:
        return database.register_asset(
            kind=payload.kind,
            asset_id=payload.asset_id,
            name=payload.name,
            source=payload.source,
            source_revision=payload.source_revision,
            metadata=payload.metadata,
        )

    @app.get("/v1/assets")
    def list_assets(
        kind: AssetKind | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        items = database.list_assets(kind=kind, limit=limit)
        return {"items": items, "count": len(items)}

    @app.get("/v1/assets/{asset_pk}/versions")
    def list_asset_versions(asset_pk: str) -> dict[str, Any]:
        items = database.list_asset_version_summaries(asset_pk)
        return {"items": items, "count": len(items)}

    @app.get("/v1/assets/{asset_pk}")
    def get_asset(asset_pk: str) -> dict[str, Any]:
        asset = database.get_asset(asset_pk)
        asset["snapshots"] = [
            {
                "snapshot_hash": snapshot["snapshot_hash"],
                "source_revision": snapshot["source_revision"],
                "size_bytes": snapshot["size_bytes"],
                "created_at": snapshot["created_at"],
                "parent_snapshot_hash": snapshot.get("parent_snapshot_hash"),
                "note": snapshot.get("note"),
                "latest_benchmark": snapshot.get("latest_benchmark"),
                "latest_benchmark_id": snapshot.get("latest_benchmark_id"),
            }
            for snapshot in database.list_asset_version_summaries(asset_pk)
        ]
        return asset

    @app.post("/v1/assets/{asset_pk}/snapshots", status_code=201)
    def register_snapshot(asset_pk: str, payload: SnapshotCreate) -> dict[str, Any]:
        return database.create_snapshot(
            asset_pk,
            content=payload.content,
            source_revision=payload.source_revision,
            expected_hash=payload.expected_hash,
            parent_snapshot_hash=payload.parent_snapshot_hash,
            note=payload.note,
        )

    @app.post("/v1/assets/{asset_pk}/import-zip", status_code=201)
    async def import_snapshot_zip(asset_pk: str, request: Request) -> dict[str, Any]:
        """上传 Skill ZIP 直接生成不可变快照。

        支持三种传输形态（均只依赖标准库，无需 python-multipart）：
        - ``application/json``：``{zip_base64, filename?, note?, parent_snapshot_hash?}``；
        - ``application/zip``（或任意二进制）：请求体即 ZIP 字节；
        - ``multipart/form-data``：文件字段即 ZIP，可选 ``note`` 文本字段。
        """
        database.get_asset(asset_pk)  # 不存在 → 404
        content_type_raw = request.headers.get("content-type") or ""
        content_type = content_type_raw.lower()
        body = await request.body()

        filename: str | None = None
        note: str | None = None
        parent_snapshot_hash: str | None = None
        source_revision: str | None = None
        zip_bytes: bytes | None = None

        if content_type.startswith("application/json"):
            try:
                raw_payload = json.loads(body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError) as exc:
                raise StudioError(
                    "invalid_json", "请求体不是合法的 JSON", 422
                ) from exc
            try:
                payload = SnapshotZipImport.model_validate(raw_payload)
            except ValidationError as exc:
                raise StudioError("validation_error", str(exc), 422) from exc
            zip_bytes = _decode_zip_base64(payload.zip_base64)
            filename = payload.filename
            note = payload.note
            parent_snapshot_hash = payload.parent_snapshot_hash
            source_revision = payload.source_revision
        elif content_type.startswith("multipart/form-data"):
            zip_bytes, fields = _parse_multipart_payload(body, content_type_raw)
            filename = fields.get("filename") or None
            note = fields.get("note") or None
            parent_snapshot_hash = fields.get("parent_snapshot_hash") or None
            source_revision = fields.get("source_revision") or None
        else:
            zip_bytes = body

        if not zip_bytes:
            raise StudioError(
                "zip_payload_missing", "未收到 ZIP 内容", 422
            )
        content = _extract_zip_skill(zip_bytes, filename)
        snapshot_content, import_meta = content
        snapshot = database.create_snapshot(
            asset_pk,
            content=snapshot_content,
            source_revision=source_revision,
            parent_snapshot_hash=parent_snapshot_hash,
            note=note,
        )
        snapshot["file_count"] = int(import_meta["file_count"])
        snapshot["file_paths"] = [item["path"] for item in snapshot_content["files"]]
        snapshot["imported_from"] = import_meta
        return snapshot

    @app.get("/v1/assets/{asset_pk}/snapshots")
    def list_snapshots(asset_pk: str) -> dict[str, Any]:
        items = database.list_asset_snapshots(asset_pk)
        return {"items": items, "count": len(items)}

    # ---------- Prompt-First 常用测试用例 ----------

    @app.get("/v1/assets/{asset_pk}/test-cases")
    def list_test_cases(asset_pk: str) -> dict[str, Any]:
        items = database.list_test_cases(asset_pk)
        return {"items": items, "count": len(items)}

    @app.post("/v1/assets/{asset_pk}/test-cases", status_code=201)
    def create_test_case(
        asset_pk: str, payload: TestCaseCreate
    ) -> dict[str, Any]:
        return database.create_test_case(
            asset_pk,
            name=payload.name,
            prompt=payload.prompt,
            expected_checks=payload.expected_checks,
        )

    @app.delete("/v1/assets/{asset_pk}/test-cases/{case_id}")
    def delete_test_case(asset_pk: str, case_id: str) -> dict[str, Any]:
        database.delete_test_case(case_id, asset_pk=asset_pk)
        return {"deleted": True}

    # 注意：必须在 ``/v1/snapshots/{snapshot_hash}`` 之前注册，否则 ``diff``
    # 会被动态路径参数吞掉。
    @app.get("/v1/snapshots/diff")
    def snapshot_diff(
        left: str = Query(min_length=1, description="左侧快照 hash"),
        right: str = Query(min_length=1, description="右侧快照 hash"),
    ) -> dict[str, Any]:
        left_snapshot = database.get_snapshot(left)
        right_snapshot = database.get_snapshot(right)
        return _compute_snapshot_diff(left_snapshot, right_snapshot)

    @app.get("/v1/snapshots/{snapshot_hash}")
    def get_snapshot(snapshot_hash: str) -> dict[str, Any]:
        return database.get_snapshot(snapshot_hash)

    # ---------- benchmarks ----------

    @app.post("/v1/benchmarks", status_code=201)
    def create_benchmark(payload: BenchmarkCreate) -> Any:
        asset = database.get_asset(payload.asset_id)
        snapshot = database.get_asset_snapshot(payload.asset_id, payload.snapshot_hash)
        _validate_targets(payload.targets)
        prepared = _prepare_benchmark_payload(payload, database)
        body, status = _start_benchmark(
            asset=asset, snapshot=snapshot, payload=prepared
        )
        if status != 201:
            return JSONResponse(status_code=status, content=body)
        return body

    @app.get("/v1/benchmarks")
    def list_benchmarks(
        asset_id: str | None = Query(
            default=None, description="Studio 资产 ID（ast_...）"
        ),
        snapshot_hash: str | None = None,
        status: Literal["running", "completed", "failed"] | None = None,
        parent_benchmark_id: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        records = database.list_benchmarks(
            asset_pk=asset_id,
            snapshot_hash=snapshot_hash,
            status=status,
            parent_benchmark_id=parent_benchmark_id,
            limit=limit,
        )
        items = [
            {
                "benchmark_id": record["benchmark_id"],
                "status": record["status"],
                "mode": record.get("mode"),
                "parent_benchmark_id": record.get("parent_benchmark_id"),
                "studio_asset_id": record["studio_asset_id"],
                "kind": record["kind"],
                "asset_id": record["asset_id"],
                "snapshot_hash": record["snapshot_hash"],
                "run_spec_hash": record["run_spec_hash"],
                "created_at": record["created_at"],
                "completed_at": record["completed_at"],
                "error": record["error"],
            }
            for record in records
        ]
        return {"items": items, "count": len(items)}

    @app.get("/v1/benchmarks/{benchmark_id}")
    def get_benchmark(benchmark_id: str) -> dict[str, Any]:
        record = database.get_benchmark(benchmark_id)
        if record["status"] == "completed" and record.get("result"):
            return record["result"]
        return {
            "benchmark_id": record["benchmark_id"],
            "status": record["status"],
            "mode": record.get("mode"),
            "parent_benchmark_id": record.get("parent_benchmark_id"),
            "studio_asset_id": record["studio_asset_id"],
            "kind": record["kind"],
            "asset_id": record["asset_id"],
            "snapshot_hash": record["snapshot_hash"],
            "run_spec_hash": record["run_spec_hash"],
            "request": record["request"],
            "error": record["error"],
            "progress": record.get("progress"),
            "created_at": record["created_at"],
            "completed_at": record["completed_at"],
        }

    def _resolve_previous_benchmark(
        record: Mapping[str, Any], snapshot: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """自动定位上一版对比评测：

        1. 优先使用显式 ``parent_benchmark_id``（复测链）；
        2. 否则按 ``studio_asset_id`` + 当前快照的 ``parent_snapshot_hash``
           + 相同 ``env_ref.name`` 查找最近一次完成的评测。
        """
        result = record.get("result") or {}
        parent_id = record.get("parent_benchmark_id") or result.get(
            "parent_benchmark_id"
        )
        if parent_id:
            try:
                parent_record = database.get_benchmark(str(parent_id))
            except StudioError:
                parent_record = None
            if (
                parent_record is not None
                and parent_record.get("status") == "completed"
                and parent_record.get("result")
            ):
                return parent_record["result"]

        parent_snapshot_hash = snapshot.get("parent_snapshot_hash")
        if not parent_snapshot_hash:
            return None
        env_name = (result.get("env_ref") or {}).get("name") or (
            (record.get("request") or {}).get("env_ref") or {}
        ).get("name")
        candidates = database.list_benchmarks(
            asset_pk=record["studio_asset_id"],
            snapshot_hash=parent_snapshot_hash,
            status="completed",
            limit=50,
        )
        for candidate in candidates:
            if candidate["benchmark_id"] == record["benchmark_id"]:
                continue
            candidate_result = candidate.get("result")
            if not candidate_result:
                continue
            candidate_env_name = (candidate_result.get("env_ref") or {}).get("name")
            if env_name and candidate_env_name and env_name != candidate_env_name:
                continue
            return candidate_result
        return None

    @app.get("/v1/benchmarks/{benchmark_id}/diagnosis")
    def get_benchmark_diagnosis(benchmark_id: str) -> dict[str, Any]:
        """L1 确定性归因：稳定性矩阵 + 根因初判 + 版本纵向对比。"""
        record = database.get_benchmark(benchmark_id)
        if record["status"] != "completed" or not record.get("result"):
            raise StudioError(
                "benchmark_not_completed",
                f"benchmark {benchmark_id!r} 状态为 {record['status']}，无法生成诊断报告",
                409,
            )
        asset = database.get_asset(record["studio_asset_id"])
        snapshot = database.get_snapshot(record["snapshot_hash"])
        return build_benchmark_diagnosis(
            benchmark=record["result"],
            asset=asset,
            snapshot=snapshot,
            previous_benchmark=_resolve_previous_benchmark(record, snapshot),
            kernel_web_base_url=resolved_settings.kernel_web_base_url,
        )

    @app.post("/v1/benchmarks/{benchmark_id}/retest", status_code=201)
    def retest_benchmark(benchmark_id: str, payload: RetestCreate) -> Any:
        parent = database.get_benchmark(benchmark_id)
        if parent["status"] != "completed" or not parent.get("result"):
            raise StudioError(
                "benchmark_not_completed",
                f"benchmark {benchmark_id!r} 状态为 {parent['status']}，无法发起复测",
                409,
            )
        parent_result = parent["result"]
        parent_request = parent["request"] or {}
        mode: Literal["stability", "ab"] = (
            parent_result.get("mode") or parent.get("mode") or "ab"
        )
        if mode not in ("stability", "ab"):
            mode = "ab"
        raw_targets = parent_result.get("targets") or parent_request.get("targets") or []
        targets = [TargetInput.model_validate(item) for item in raw_targets]
        if not targets:
            raise StudioError(
                "parent_benchmark_has_no_targets",
                f"benchmark {benchmark_id!r} 没有可复测的矩阵目标",
                422,
            )

        def key_of(agent: str, model: str, policy_mode: str) -> tuple[str, str, str]:
            return (agent, model, policy_mode)

        selected = list(targets)
        fallback_used = False
        if payload.scope == "failed_only":
            failed_keys: set[tuple[str, str, str]] = set()
            for observation in parent_result.get("observations") or []:
                if not isinstance(observation, Mapping):
                    continue
                decision = observation_treatment_decision(observation)
                if decision is None or decision == "pass":
                    continue
                failed_keys.add(
                    key_of(
                        str(observation.get("agent") or ""),
                        str(observation.get("model") or ""),
                        str(observation.get("policy_mode") or "eval_unrestricted"),
                    )
                )
            selected = [
                target
                for target in targets
                if key_of(target.agent, target.model, target.policy_mode) in failed_keys
            ]
            if not selected:
                # 上一轮无失败目标 → 回落到全矩阵复测（零回归验证）。
                selected = list(targets)
                fallback_used = True

        parent_budget = parent_request.get("budget") or {}
        repeats = (
            payload.repeats
            if payload.repeats is not None
            else int(parent_budget.get("repeats") or 1)
        )
        budget_payload = {
            "timeout_seconds": int(parent_budget.get("timeout_seconds", 900)),
            "max_cost_usd": float(parent_budget.get("max_cost_usd", 2.0)),
            "repeats": repeats,
        }
        parent_metadata = parent_request.get("metadata") or {}
        if not isinstance(parent_metadata, Mapping):
            parent_metadata = {}
        raw_env_ref = parent_request.get("env_ref")
        env_ref: EnvRefInput | None = (
            EnvRefInput.model_validate(raw_env_ref) if raw_env_ref else None
        )
        if env_ref is not None and env_ref.name == ADHOC_ENV_NAME:
            # Prompt-First 父评测：重新走 prompt 归一，避免把虚拟场景当真实 Kernel env。
            env_ref = None
        prompt = parent_request.get("prompt")
        if not (isinstance(prompt, str) and prompt.strip()):
            adhoc_prompt = parent_metadata.get(ADHOC_PROMPT_METADATA_KEY)
            prompt = adhoc_prompt if isinstance(adhoc_prompt, str) else None
        expected_checks_raw = parent_request.get("expected_checks")
        if not (isinstance(expected_checks_raw, list) and expected_checks_raw):
            expected_checks_raw = parent_metadata.get("expected_checks")
        expected_checks = _normalize_expected_checks(
            expected_checks_raw if isinstance(expected_checks_raw, list) else None
        )
        parent_test_case_id = parent_request.get("test_case_id")
        metadata = {
            **parent_metadata,
            **payload.metadata,
            "retest_of": benchmark_id,
            "retest_scope": payload.scope,
        }
        new_payload = BenchmarkCreate(
            asset_id=parent["studio_asset_id"],
            snapshot_hash=payload.snapshot_hash,
            targets=selected,
            env_ref=env_ref,
            prompt=prompt,
            test_case_id=(
                parent_test_case_id
                if isinstance(parent_test_case_id, str) and parent_test_case_id
                else None
            ),
            expected_checks=expected_checks,
            budget=BudgetInput.model_validate(budget_payload),
            metadata=metadata,
            mode=mode,
            async_mode=payload.async_mode,
        )
        prepared = _prepare_benchmark_payload(new_payload, database)
        asset = database.get_asset(parent["studio_asset_id"])
        snapshot = database.get_asset_snapshot(
            parent["studio_asset_id"], payload.snapshot_hash
        )
        retest_info = {
            "parent_benchmark_id": benchmark_id,
            "scope": payload.scope,
            "fallback_used": fallback_used,
            "repeats": repeats,
            "selected_targets": [
                target.model_dump(mode="json") for target in selected
            ],
        }
        body, status = _start_benchmark(
            asset=asset,
            snapshot=snapshot,
            payload=prepared,
            parent_benchmark_id=benchmark_id,
            extra={"retest": retest_info},
        )
        if status != 201:
            return JSONResponse(status_code=status, content=body)
        return body

    # ---------- attempt reviews（人工评定 + 问题备注） ----------

    @app.get("/v1/benchmarks/{benchmark_id}/reviews")
    def list_attempt_reviews(benchmark_id: str) -> dict[str, Any]:
        items = database.list_attempt_reviews(benchmark_id)
        return {"benchmark_id": benchmark_id, "items": items}

    @app.put("/v1/benchmarks/{benchmark_id}/reviews/{attempt_id}")
    def upsert_attempt_review(
        benchmark_id: str, attempt_id: str, payload: AttemptReviewUpsert
    ) -> dict[str, Any]:
        record = database.get_benchmark(benchmark_id)
        owners = _attempt_owner_index(record)
        fallback_agent, fallback_model = owners.get(
            attempt_id.strip(), ("", "")
        )
        agent = (payload.agent or "").strip() or fallback_agent
        model = (payload.model or "").strip() or fallback_model
        if not agent or not model:
            raise StudioError(
                "review_target_unknown",
                f"无法从 benchmark {benchmark_id!r} 的观测中定位 attempt"
                f" {attempt_id!r} 的 agent / model，请显式提供",
                422,
            )
        return database.upsert_attempt_review(
            benchmark_id,
            attempt_id,
            agent=agent,
            model=model,
            rating=payload.rating,
            score=payload.score,
            note=payload.note,
        )

    @app.delete("/v1/benchmarks/{benchmark_id}/reviews/{attempt_id}")
    def delete_attempt_review(benchmark_id: str, attempt_id: str) -> dict[str, Any]:
        return {
            "deleted": database.delete_attempt_review(benchmark_id, attempt_id)
        }

    # ---------- benchmark issues（P0 / P1 / P2 Bug 登记） ----------

    @app.get("/v1/benchmarks/{benchmark_id}/issues")
    def list_benchmark_issues(benchmark_id: str) -> dict[str, Any]:
        return database.list_benchmark_issues(benchmark_id)

    @app.post("/v1/benchmarks/{benchmark_id}/issues", status_code=201)
    def create_benchmark_issue(
        benchmark_id: str, payload: BenchmarkIssueCreate
    ) -> dict[str, Any]:
        record = database.get_benchmark(benchmark_id)  # 不存在 → 404
        agent = payload.agent.strip()
        model = payload.model.strip()
        attempt_id = (payload.attempt_id or "").strip() or None
        if attempt_id and (not agent or not model):
            # 只传 attempt_id 时，从 observations 里反查归属 agent / model。
            fallback_agent, fallback_model = _attempt_owner_index(record).get(
                attempt_id, ("", "")
            )
            agent = agent or fallback_agent
            model = model or fallback_model
        return database.create_benchmark_issue(
            benchmark_id,
            severity=payload.severity,
            title=payload.title,
            detail=payload.detail,
            attempt_id=attempt_id,
            agent=agent,
            model=model,
            artifact_path=payload.artifact_path,
        )

    @app.patch("/v1/benchmarks/{benchmark_id}/issues/{issue_id}")
    def update_benchmark_issue(
        benchmark_id: str, issue_id: str, payload: BenchmarkIssueUpdate
    ) -> dict[str, Any]:
        return database.update_benchmark_issue(
            benchmark_id,
            issue_id,
            severity=payload.severity,
            title=payload.title,
            detail=payload.detail,
            status=payload.status,
        )

    @app.delete("/v1/benchmarks/{benchmark_id}/issues/{issue_id}")
    def delete_benchmark_issue(benchmark_id: str, issue_id: str) -> dict[str, Any]:
        return {
            "deleted": database.delete_benchmark_issue(benchmark_id, issue_id)
        }

    # ---------- attempt artifacts（只读薄代理） ----------

    @app.get("/v1/benchmarks/{benchmark_id}/artifacts")
    def list_benchmark_artifacts(benchmark_id: str) -> dict[str, Any]:
        """按观测聚合 Kernel 侧 attempt 产物（单条失败降级为 error 字段）。"""
        record = database.get_benchmark(benchmark_id)
        result = record.get("result")
        result = result if isinstance(result, Mapping) else {}
        observations = [
            observation
            for observation in (result.get("observations") or [])
            if isinstance(observation, Mapping)
        ]
        items: list[dict[str, Any]] = []
        for observation in observations:
            treatment = observation.get("treatment")
            treatment = treatment if isinstance(treatment, Mapping) else {}
            run_id = treatment.get("run_id")
            attempt_id = treatment.get("attempt_id")
            if not (
                isinstance(run_id, str)
                and run_id.strip()
                and isinstance(attempt_id, str)
                and attempt_id.strip()
            ):
                continue
            entry: dict[str, Any] = {
                "agent": observation.get("agent"),
                "model": observation.get("model"),
                "repeat": observation.get("repeat"),
                "run_id": run_id,
                "attempt_id": attempt_id,
                "decision": observation_treatment_decision(observation),
                "files": [],
                "deliverable_count": 0,
                "total_count": 0,
                "error": None,
            }
            try:
                payload = get_client().list_attempt_artifacts(run_id, attempt_id)
                files = _describe_artifacts(run_id, attempt_id, payload)
            except (OctagonError, StudioError) as exc:
                entry["error"] = {
                    "code": getattr(exc, "code", None) or exc.__class__.__name__,
                    "message": getattr(exc, "message", None) or str(exc),
                }
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响整体聚合
                entry["error"] = {
                    "code": exc.__class__.__name__,
                    "message": str(exc),
                }
            else:
                entry["files"] = files
                entry["deliverable_count"] = sum(
                    1 for item in files if item["category"] == "deliverable"
                )
                entry["total_count"] = len(files)
            items.append(entry)
        return {"benchmark_id": benchmark_id, "items": items}

    @app.get(
        "/v1/kernel/runs/{run_id}/attempts/{attempt_id}"
        "/artifact-previews/{path:path}"
    )
    def proxy_artifact_preview(
        run_id: str, attempt_id: str, path: str
    ) -> Any:
        """透传预览描述符，并把其中内核站内 URL 改写为同源 ``/v1/kernel/...``。"""
        try:
            payload = get_client().get_attempt_artifact_preview(
                run_id, attempt_id, path
            )
        except OctagonError as exc:
            raise _proxy_error(exc, "产物预览") from exc
        return _rewrite_kernel_urls(payload)

    @app.get(
        "/v1/kernel/runs/{run_id}/attempts/{attempt_id}/artifacts/{path:path}"
    )
    def proxy_artifact_bytes(run_id: str, attempt_id: str, path: str) -> Response:
        """透传产物字节：nosniff + ``text/html`` 降级为纯文本（防同源 XSS）。"""
        try:
            content, media_type, extra_headers = get_client().fetch_attempt_artifact(
                run_id, attempt_id, path
            )
        except OctagonError as exc:
            raise _proxy_error(exc, "产物") from exc
        headers = dict(extra_headers)
        headers["X-Content-Type-Options"] = "nosniff"
        resolved_type = media_type or "application/octet-stream"
        if resolved_type.split(";", 1)[0].strip().lower() == "text/html":
            resolved_type = "text/plain; charset=utf-8"
        return Response(
            content=content, media_type=resolved_type, headers=headers
        )

    # ---------- kernel directory proxy ----------

    @app.get("/v1/kernel/envs")
    def kernel_envs() -> dict[str, Any]:
        try:
            items = get_client().list_envs()
        except OctagonError as exc:
            raise _proxy_error(exc, "场景目录") from exc
        return {
            "items": items,
            "count": len(items),
            "kernel_web_base_url": resolved_settings.kernel_web_base_url,
        }

    @app.get("/v1/kernel/models")
    def kernel_models() -> dict[str, Any]:
        try:
            items = get_client().list_models()
        except OctagonError as exc:
            raise _proxy_error(exc, "模型目录") from exc
        return {
            "items": items,
            "count": len(items),
            "kernel_web_base_url": resolved_settings.kernel_web_base_url,
        }

    # ---------- passports ----------

    @app.post("/v1/passports", status_code=201)
    def create_passport(payload: PassportCreate) -> dict[str, Any]:
        record = database.get_benchmark(payload.benchmark_id)
        existing = database.get_passport_by_benchmark(payload.benchmark_id)
        if existing is not None:
            return existing
        if record["status"] != "completed" or not record.get("result"):
            raise StudioError(
                "benchmark_not_completed",
                f"benchmark {payload.benchmark_id!r} 状态为 {record['status']}，无法生成 SkillPassport",
                409,
            )
        asset = database.get_asset(record["studio_asset_id"])
        snapshot = database.get_snapshot(record["snapshot_hash"])
        ttl_days = (
            payload.ttl_days
            if payload.ttl_days is not None
            else resolved_settings.passport_ttl_days
        )
        passport = build_passport(
            benchmark=record["result"],
            asset=asset,
            snapshot=snapshot,
            ttl_days=ttl_days,
            signing_secret=resolved_settings.passport_secret,
            signing_key_id=resolved_settings.passport_key_id,
        )
        stored, _created = database.save_passport(
            passport,
            asset_pk=asset["id"],
            benchmark_id=payload.benchmark_id,
        )
        return stored

    @app.get("/v1/passports/latest")
    def get_latest_passport(
        asset_id: str | None = Query(
            default=None, description="blade-hub 资产 ID（与 snapshot_hash 配合查询）"
        ),
        snapshot_hash: str | None = None,
        kind: AssetKind | None = None,
        studio_asset_id: str | None = Query(
            default=None, description="可选：Studio 资产 ID（ast_...）"
        ),
    ) -> dict[str, Any]:
        if studio_asset_id:
            return database.latest_passport(
                studio_asset_id=studio_asset_id,
                snapshot_hash=snapshot_hash,
                kind=kind,
            )
        if not asset_id or not snapshot_hash:
            raise StudioError(
                "missing_identity",
                "需要提供 asset_id（blade-hub 资产 ID）与 snapshot_hash，或提供 studio_asset_id",
                422,
            )
        return database.latest_passport(
            blade_hub_asset_id=asset_id,
            snapshot_hash=snapshot_hash,
            kind=kind,
        )

    @app.get("/v1/passports")
    def list_passports(
        studio_asset_id: str | None = None,
        asset_id: str | None = Query(
            default=None, description="blade-hub 资产 ID"
        ),
        snapshot_hash: str | None = None,
        kind: AssetKind | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = database.list_passports(
            studio_asset_id=studio_asset_id,
            blade_hub_asset_id=asset_id,
            snapshot_hash=snapshot_hash,
            kind=kind,
            limit=limit,
        )
        return {"items": items, "count": len(items)}

    @app.get("/v1/passports/{passport_id}")
    def get_passport(passport_id: str) -> dict[str, Any]:
        return database.get_passport(passport_id)

    # ---------- optional static SPA hosting（必须注册在所有 API 路由之后） ----------

    web_dist_dir = resolved_settings.web_dist_dir
    if web_dist_dir:
        dist_path = Path(web_dist_dir)
        index_path = dist_path / "index.html"
        if index_path.is_file():
            assets_dir = dist_path / "assets"
            if assets_dir.is_dir():
                app.mount(
                    "/assets",
                    StaticFiles(directory=str(assets_dir)),
                    name="assets",
                )

            @app.get("/{full_path:path}", include_in_schema=False)
            def spa_fallback(full_path: str) -> Any:
                # API / 文档 / 健康检查路径绝不回落到 index.html，保持 404 语义。
                first_segment = full_path.split("/", 1)[0]
                if first_segment in (
                    "v1",
                    "healthz",
                    "docs",
                    "redoc",
                    "openapi.json",
                ):
                    raise StudioError(
                        "not_found", f"路径 {full_path!r} 不存在", 404
                    )
                return FileResponse(index_path)

    return app


__all__ = [
    "ADHOC_ENV_NAME",
    "AssetCreate",
    "AttemptReviewUpsert",
    "BenchmarkCreate",
    "BenchmarkIssueCreate",
    "BenchmarkIssueUpdate",
    "BenchmarkProgressTracker",
    "PassportCreate",
    "RetestCreate",
    "SnapshotCreate",
    "SnapshotZipImport",
    "StudioSettings",
    "TargetInput",
    "TestCaseCreate",
    "create_app",
]
