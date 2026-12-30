"""Layer 1c: Static source-tree smell probe for generated web applications."""

from __future__ import annotations

import re
import time
from pathlib import Path

from ..models import AuditTarget, Finding, ProbeSummary, ReproStep

# Patterns verified against real CRM & Car-Wash failure modes
RAW_ACTION_SEND_RE = re.compile(r"""pb\.send\s*(?:<[^>]*>)?\s*\(\s*['"`]/api/actions/""")
EXPAND_ARRAY_INDEX_RE = re.compile(r"""\.expand\?\.\w+\?\.\[0\]""")
HARDCODED_PASSWORD_RE = re.compile(
    r"""(?:统一密码|默认密码|测试密码|测试账号)[^<\n]{0,40}(?:Crm@|shop123|123456|Admin@|Pass@|test\d{4})""",
    re.IGNORECASE,
)
EXTERNAL_URL_RE = re.compile(r"""https?://(?!(?:127\.0\.0\.1|localhost)\b)[^\s'"`<>)]+""")
PB_INIT_RE = re.compile(r"""new\s+PocketBase\s*\(""")
AUTOCANCEL_DISABLE_RE = re.compile(r"""autoCancellation\s*\(\s*false\s*\)""")


def _iter_source_files(root: Path) -> list[Path]:
    exts = {".ts", ".tsx", ".js", ".jsx", ".html", ".css"}
    skip_dirs = {"node_modules", ".git", "dist", "pb_data", "pb_migrations", "pb_hooks", "generated", "docs"}
    files: list[Path] = []
    for p in root.rglob("*"):
        if any(part in skip_dirs for part in p.parts):
            continue
        if p.is_file() and p.suffix.lower() in exts:
            files.append(p)
    return sorted(files)


def run_static_probe(target: AuditTarget, start_idx: int = 1) -> tuple[list[Finding], ProbeSummary]:
    """Scan optional local source directory for high-signal factory defect smells."""
    t0 = time.monotonic()
    if not target.run_static or not target.source_dir:
        return [], ProbeSummary(
            name="static_source",
            status="skipped",
            detail="未提供 source_dir 或已关闭静态体检",
        )

    root = Path(target.source_dir)
    if not root.is_dir():
        return [], ProbeSummary(
            name="static_source",
            status="error",
            detail=f"源码目录不存在：{root}",
        )

    findings: list[Finding] = []
    idx = start_idx

    def add(**kwargs) -> None:
        nonlocal idx
        if "repro_steps" not in kwargs:
            kwargs["repro_steps"] = [
                ReproStep(
                    step=1,
                    action=kwargs.get("repro") or "检查对应源码位置",
                    expected="符合工程底线与强类型契约规范",
                    actual=kwargs.get("evidence") or kwargs.get("detail", ""),
                )
            ]
        findings.append(Finding(id=f"ST-{idx:02d}", probe="static_source", **kwargs))
        idx += 1

    files = _iter_source_files(root)
    has_generated_client = (root / "generated" / "client.ts").is_file()

    raw_action_hits: list[str] = []
    generated_client_imported = False
    expand_array_hits: list[str] = []
    ext_cdn_hits: list[str] = []
    pw_hits: list[str] = []
    pb_init_files: list[str] = []
    has_autocancel_false = False
    person_hits: dict[str, list[str]] = {}

    for f in files:
        rel = str(f.relative_to(root))
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        if "generated/client" in text:
            generated_client_imported = True

        if PB_INIT_RE.search(text):
            pb_init_files.append(rel)
        if AUTOCANCEL_DISABLE_RE.search(text):
            has_autocancel_false = True

        for lineno, line in enumerate(text.splitlines(), 1):
            if RAW_ACTION_SEND_RE.search(line):
                raw_action_hits.append(f"{rel}:{lineno}")
            if EXPAND_ARRAY_INDEX_RE.search(line):
                expand_array_hits.append(f"{rel}:{lineno}")
            if HARDCODED_PASSWORD_RE.search(line) and f.suffix.lower() in {".tsx", ".jsx", ".html"}:
                pw_hits.append(f"{rel}:{lineno}")
            if f.name == "index.html" or f.suffix.lower() == ".css":
                for m in EXTERNAL_URL_RE.finditer(line):
                    url = m.group(0)
                    if "w3.org" not in url and "creativecommons" not in url:
                        ext_cdn_hits.append(f"{rel}:{lineno} -> {url[:80]}")

        # Detect hardcoded business person names inside array literals like ['罗安', '周宁']
        if target.known_person_names and f.suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}:
            if "Login" not in f.name and "login" not in f.name:
                for name in target.known_person_names:
                    # Match quoted name in includes / array filter logic
                    if re.search(rf"""['"]{re.escape(name)}['"]""", text):
                        person_hits.setdefault(rel, []).append(name)

    # 1. Bypassing generated/client.ts with raw pb.send('/api/actions/...')
    if has_generated_client and raw_action_hits and not generated_client_imported:
        add(
            severity="P1",
            dimension="zero_basic_errors",
            title="前端绕过蓝图强类型客户端，裸调 /api/actions/*",
            detail=(
                f"工作区存在 generated/client.ts，但前端从未 import，而是有 {len(raw_action_hits)} 处直接 "
                f"pb.send('/api/actions/...')，导致入参字段名错位（如 id vs targetId）完全绕过 TypeScript 检查。"
            ),
            deduction=6,
            repro="检查 src/ 下所有 /api/actions/ 调用是否走 generated/client.ts",
            evidence=", ".join(raw_action_hits[:8]),
            root_cause="self_test_gap",
        )

    # 2. PocketBase single-relation expand treated as array [0]
    if expand_array_hits:
        add(
            severity="P1",
            dimension="zero_basic_errors",
            title="PocketBase 单关系 expand 错当数组下标 [0] 读取",
            detail=(
                f"发现 {len(expand_array_hits)} 处 `expand?.xxx?.[0]` 写法；PocketBase 单关系 expand 返回对象而非数组，"
                "会导致名称/类型显示为空或回退占位符。"
            ),
            deduction=5,
            repro="打开关联字段展示页或详情抽屉核对扩展字段",
            evidence=", ".join(expand_array_hits[:8]),
            root_cause="model_impl",
        )

    # 3. PocketBase SDK without autoCancellation(false)
    if pb_init_files and not has_autocancel_false:
        add(
            severity="P2",
            dimension="zero_basic_errors",
            title="PocketBase 客户端未关闭 autoCancellation(false)",
            detail=(
                "在 React 19 StrictMode 或并发加载下极易触发 `The request was aborted (most likely autocancelled)` 红框报错。"
            ),
            deduction=3,
            repro="初始化 PocketBase 实例处未调用 pb.autoCancellation(false)",
            evidence=", ".join(pb_init_files[:4]),
            root_cause="scaffold_runtime",
        )

    # 4. Hardcoded business person names in logic pages
    hardcoded_files = [f"{rel}({','.join(sorted(set(names)))})" for rel, names in person_hits.items() if len(set(names)) >= 2]
    if hardcoded_files:
        add(
            severity="P1",
            dimension="no_critical_bugs",
            title="前端业务逻辑硬编码具体员工姓名",
            detail=(
                f"在 {len(hardcoded_files)} 个业务页面中直接写死了具体员工姓名用于筛选/统计，"
                "新增人员后系统无法识别。"
            ),
            deduction=8,
            repro="新增账号后检查下拉选项、统计看板或提醒名单是否自动出现",
            evidence="; ".join(hardcoded_files[:6]),
            root_cause="model_impl",
        )

    # 5. External CDN URLs blocking offline deployment
    if ext_cdn_hits:
        add(
            severity="P1",
            dimension="zero_basic_errors",
            title="前端依赖外部公网 CDN 资源",
            detail=f"发现 {len(ext_cdn_hits)} 处公网资源链接，断网离线部署环境下会加载失败或样式错乱。",
            deduction=5,
            repro="断网环境下打开首页检查 Network 面板",
            evidence="; ".join(ext_cdn_hits[:5]),
            root_cause="scaffold_runtime",
        )

    # 6. Plaintext test password rendered in login UI
    if pw_hits:
        add(
            severity="P2",
            dimension="no_critical_bugs",
            title="登录页面明文展示测试密码",
            detail="前端代码直接把登录密码明文渲染在登录页，正式生产部署前必须移除。",
            deduction=2,
            repro="打开登录页底部查看账号提示区",
            evidence=", ".join(pw_hits[:4]),
            root_cause="model_impl",
        )

    ms = int((time.monotonic() - t0) * 1000)
    return findings, ProbeSummary(
        name="static_source",
        status="ok",
        duration_ms=ms,
        detail=f"扫描 {len(files)} 个前端文件，发现 {len(findings)} 项静态异味",
        stats={
            "files_scanned": len(files),
            "raw_action_calls": len(raw_action_hits),
            "generated_client_imported": generated_client_imported,
        },
    )
