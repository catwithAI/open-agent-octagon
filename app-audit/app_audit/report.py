"""Generate JSON, Markdown, standalone offline HTML reports, and step-screenshot Bug Lists."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path

from .models import AuditReport, Finding, ReproStep, TokenUsage
from .scoring import report_to_verdict

ROOT_CAUSE_LABELS = {
    "model_impl": "模型实现缺陷",
    "blueprint_compiler": "蓝图编译器缺陷",
    "scaffold_runtime": "脚手架/底座缺陷",
    "self_test_gap": "自测门禁漏检",
    "unknown": "待归因",
}

GRADE_COLORS = {
    "A": ("#15803d", "#dcfce7", "一次生产可用"),
    "B": ("#0369a1", "#e0f2fe", "准生产 / 可小范围试用"),
    "C": ("#b45309", "#fef3c7", "仅可演示 / 需返工"),
    "D": ("#b91c1c", "#fee2e2", "不可用 / 禁止交付"),
    "ERR": ("#4b5563", "#e5e7eb", "体检未完成 / 设施异常"),
}


def _img_to_data_uri(path_str: str | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    mime = "image/png"
    ext = p.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        mime = "image/jpeg"
    elif ext == ".webp":
        mime = "image/webp"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _relative_img_path(path_str: str | None, base_dir: Path | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    if base_dir is not None:
        try:
            return str(p.resolve().relative_to(base_dir.resolve()))
        except ValueError:
            pass
    return p.name if p.parent.name != "screens" else f"screens/{p.name}"


def _token_usage_line(usage: TokenUsage) -> str:
    parts = [
        f"生成 Token：总 {usage.total_tokens:,}",
        f"prompt {usage.prompt_tokens:,} / completion {usage.completion_tokens:,}",
    ]
    if usage.cache_hit_ratio is not None:
        parts.append(f"缓存命中 {round(usage.cache_hit_ratio * 100)}%")
    if not usage.complete:
        parts.append("部分统计")
    parts.append("口径：BA 会话统计")
    return " ｜ ".join(parts)


def _effective_steps(f: Finding) -> list[ReproStep]:
    if f.repro_steps:
        return f.repro_steps
    return [
        ReproStep(
            step=1,
            action=f.repro or f"复现 {f.title}",
            expected="无异常且符合业务预期",
            actual=f.evidence or f.detail,
            screenshot=f.screenshot,
        )
    ]


def render_markdown(report: AuditReport) -> str:
    """Render concise, paste-ready Chinese Markdown scorecard & issue list."""
    _, _, grade_zh = GRADE_COLORS[report.grade]
    lines: list[str] = [
        f"# 制品生产可用度体检报告：{report.target_name}",
        "",
        f"- **定级**：**Grade {report.grade}**（{grade_zh}）｜ **总分**：**{report.total_score} / 100**",
        f"- **判定依据**：{report.grade_reason}",
        f"- **被测地址**：{report.base_url}",
        f"- **元信息**：agent=`{report.agent}` ｜ model=`{report.model}` ｜ mode=`{report.mode}` ｜ session=`{report.session_id or '-'}`",
        f"- **问题汇总**：P0={report.counts.get('P0', 0)} ｜ P1={report.counts.get('P1', 0)} ｜ P2={report.counts.get('P2', 0)} ｜ 总计={report.counts.get('total', 0)}",
        "- **详细复现 Bug 清单**：见同目录 [`bug-list.html`](./bug-list.html) / [`bug-list.md`](./bug-list.md)",
    ]
    if report.token_usage is not None:
        lines.append(f"- **{_token_usage_line(report.token_usage)}**")
    lines.extend([
        "",
        "## 一、五维底线得分（满分 100，犯错扣分）",
        "",
        "| 维度 | 得分 | 满分 | 扣分 | 问题数 |",
        "|---|---:|---:|---:|---:|",
    ])
    for d in report.dimensions:
        lines.append(f"| {d.label} | **{d.score}** | {d.max_score} | -{d.deductions} | {d.finding_count} |")

    lines.extend(["", "## 二、结构化问题列表", ""])
    if not report.findings:
        lines.append("本次探针未发现违规问题。")
    else:
        lines.extend(
            [
                "| ID | 严重度 | 扣分 | 维度 | 问题 | 归因 | 证据/复现 |",
                "|---|---|---:|---|---|---|---|",
            ]
        )
        dim_map = {d.key: d.label for d in report.dimensions}
        for f in report.findings:
            ev = (f.evidence or f.repro or "—").replace("\n", " ").replace("|", "\\|")[:140]
            title = f.title.replace("|", "\\|")
            rc = ROOT_CAUSE_LABELS.get(f.root_cause, f.root_cause)
            lines.append(
                f"| `{f.id}` | **{f.severity}** | -{f.deduction} | {dim_map.get(f.dimension, f.dimension)} | {title} | {rc} | {ev} |"
            )

    if report.probes:
        lines.extend(["", "## 三、探针执行记录", ""])
        for p in report.probes:
            lines.append(f"- `{p.name}` [{p.status}] ({p.duration_ms}ms): {p.detail}")

    return "\n".join(lines) + "\n"


def render_bug_list_markdown(report: AuditReport, base_dir: Path | None = None) -> str:
    """Render developer-ready Bug List in Markdown with numbered reproducible steps and step screenshots."""
    dim_map = {d.key: d.label for d in report.dimensions}
    lines: list[str] = [
        f"# Bug 清单（含可复现步骤截图）：{report.target_name}",
        "",
        f"- **定级 / 总分**：Grade {report.grade}（{report.total_score} / 100）",
        f"- **被测地址**：{report.base_url}",
        f"- **问题统计**：共 {len(report.findings)} 个（P0={report.counts.get('P0', 0)} · P1={report.counts.get('P1', 0)} · P2={report.counts.get('P2', 0)}）",
        "",
    ]
    if not report.findings:
        lines.append("本次体检未发现 Bug。")
        return "\n".join(lines) + "\n"

    for f in report.findings:
        rc = ROOT_CAUSE_LABELS.get(f.root_cause, f.root_cause)
        lines.extend(
            [
                f"## [{f.severity}] `{f.id}` {f.title}",
                "",
                f"- **扣分维度**：{dim_map.get(f.dimension, f.dimension)}（-{f.deduction} 分）｜ **根因归类**：{rc} ｜ **来源探针**：`{f.probe}`",
                f"- **问题描述**：{f.detail}",
            ]
        )
        if f.evidence:
            lines.append(f"- **原始证据**：`{f.evidence.replace(chr(10), ' ')[:240]}`")
        lines.extend(["", "### 复现步骤", ""])
        for st in _effective_steps(f):
            lines.append(f"{st.step}. **操作**：{st.action}")
            if st.expected:
                lines.append(f"   - 预期：{st.expected}")
            if st.actual:
                lines.append(f"   - 实际：{st.actual}")
            rel_img = _relative_img_path(st.screenshot, base_dir)
            if rel_img:
                lines.append(f"   - ![{f.id} 步骤 {st.step} 截图]({rel_img})")
        lines.extend(["", "---", ""])

    return "\n".join(lines)


def render_bug_list_html(report: AuditReport) -> str:
    """Render a standalone single-file HTML Bug List with inline base64 step screenshots & lightbox."""
    fg, bg, grade_zh = GRADE_COLORS[report.grade]
    dim_map = {d.key: d.label for d in report.dimensions}

    bug_cards: list[str] = []
    for f in report.findings:
        sev_cls = f.severity.lower()
        rc = ROOT_CAUSE_LABELS.get(f.root_cause, f.root_cause)
        steps_html: list[str] = []
        for st in _effective_steps(f):
            data_uri = _img_to_data_uri(st.screenshot)
            img_block = (
                f'<div class="step-img-wrap"><img class="step-img" src="{data_uri}" alt="{html.escape(f.id)} step {st.step}" onclick="openZoom(this.src)" /></div>'
                if data_uri
                else ""
            )
            exp_row = f'<div class="kv"><span class="k">预期</span><span>{html.escape(st.expected)}</span></div>' if st.expected else ""
            act_row = f'<div class="kv"><span class="k">实际</span><span class="act">{html.escape(st.actual)}</span></div>' if st.actual else ""
            steps_html.append(
                f"""
                <div class="step">
                  <div class="step-no">步骤 {st.step}</div>
                  <div class="step-body">
                    <div class="step-act">{html.escape(st.action)}</div>
                    {exp_row}
                    {act_row}
                    {img_block}
                  </div>
                </div>
                """
            )
        ev_block = f'<div class="ev-box"><b>原始证据：</b><code>{html.escape(f.evidence)}</code></div>' if f.evidence else ""
        bug_cards.append(
            f"""
            <article class="bug-card" data-sev="{html.escape(f.severity)}">
              <div class="bug-head">
                <div class="bug-title-row">
                  <span class="sev {sev_cls}">{html.escape(f.severity)}</span>
                  <code class="bug-id">{html.escape(f.id)}</code>
                  <h3>{html.escape(f.title)}</h3>
                </div>
                <div class="bug-tags">
                  <span>{html.escape(dim_map.get(f.dimension, f.dimension))}（-{f.deduction} 分）</span>
                  <span>{html.escape(rc)}</span>
                  <span>探针：{html.escape(f.probe)}</span>
                </div>
              </div>
              <p class="bug-desc">{html.escape(f.detail)}</p>
              {ev_block}
              <div class="steps-title">可复现步骤与现场截图</div>
              <div class="steps">{''.join(steps_html)}</div>
            </article>
            """
        )

    cards_section = "".join(bug_cards) if bug_cards else '<div class="empty">本次体检未发现 Bug。</div>'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Bug 清单（含步骤截图）· {html.escape(report.target_name)}</title>
<style>
  * {{ box-sizing:border-box; }}
  body {{ font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; background:#f5f6f8; color:#1f2937; margin:0; padding:24px; }}
  .wrap {{ max-width:1100px; margin:0 auto; }}
  .top {{ background:#fff; border:1px solid #e5e7eb; border-radius:14px; padding:20px 24px; display:flex; justify-content:space-between; align-items:center; gap:16px; flex-wrap:wrap; }}
  .top h1 {{ margin:0; font-size:21px; }}
  .meta {{ font-size:13px; color:#6b7280; margin-top:6px; }}
  .pill {{ background:{bg}; color:{fg}; border:1px solid {fg}33; border-radius:10px; padding:10px 16px; font-weight:700; font-size:14px; }}
  .filters {{ margin:16px 0; display:flex; gap:8px; flex-wrap:wrap; }}
  .filters button {{ border:1px solid #d1d5db; background:#fff; padding:6px 14px; border-radius:999px; cursor:pointer; font-size:13px; font-weight:600; color:#374151; }}
  .filters button.on {{ background:#111827; color:#fff; border-color:#111827; }}
  .bug-card {{ background:#fff; border:1px solid #e5e7eb; border-radius:14px; padding:20px 24px; margin-bottom:16px; }}
  .bug-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; }}
  .bug-title-row {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
  .bug-title-row h3 {{ margin:0; font-size:16px; }}
  .bug-id {{ background:#f3f4f6; padding:2px 7px; border-radius:6px; font-size:12px; color:#374151; }}
  .bug-tags {{ display:flex; gap:8px; font-size:12px; color:#6b7280; flex-wrap:wrap; }}
  .bug-tags span {{ background:#f9fafb; border:1px solid #e5e7eb; border-radius:6px; padding:2px 8px; }}
  .bug-desc {{ margin:10px 0 8px 0; font-size:14px; line-height:1.6; color:#374151; }}
  .ev-box {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:8px 12px; font-size:12px; color:#334155; word-break:break-all; margin-bottom:12px; }}
  .steps-title {{ font-size:13px; font-weight:700; color:#4b5563; margin:12px 0 8px 0; }}
  .steps {{ display:flex; flex-direction:column; gap:10px; }}
  .step {{ display:flex; gap:12px; background:#fafafa; border:1px solid #eceef2; border-radius:10px; padding:12px 14px; }}
  .step-no {{ flex-shrink:0; font-size:12px; font-weight:700; color:#2563eb; background:#eff6ff; border-radius:6px; padding:3px 9px; height:fit-content; }}
  .step-body {{ flex:1; min-width:0; }}
  .step-act {{ font-size:14px; font-weight:600; color:#111827; }}
  .kv {{ font-size:13px; margin-top:4px; display:flex; gap:6px; }}
  .kv .k {{ color:#6b7280; font-weight:600; flex-shrink:0; }}
  .kv .act {{ color:#b91c1c; }}
  .step-img-wrap {{ margin-top:10px; }}
  .step-img {{ max-width:100%; max-height:360px; border:1px solid #d1d5db; border-radius:8px; cursor:zoom-in; display:block; background:#fff; }}
  .sev {{ display:inline-block; padding:2px 9px; border-radius:999px; font-weight:700; font-size:12px; }}
  .sev.p0 {{ background:#fee2e2; color:#b91c1c; }}
  .sev.p1 {{ background:#fef3c7; color:#b45309; }}
  .sev.p2 {{ background:#e0f2fe; color:#0369a1; }}
  .empty {{ background:#fff; border:1px solid #e5e7eb; border-radius:14px; padding:28px; text-align:center; color:#15803d; font-weight:600; }}
  #zoom {{ display:none; position:fixed; inset:0; background:rgba(0,0,0,.82); z-index:999; align-items:center; justify-content:center; padding:24px; cursor:zoom-out; }}
  #zoom img {{ max-width:95vw; max-height:92vh; border-radius:8px; box-shadow:0 20px 60px rgba(0,0,0,.5); }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>Bug 清单（可复现步骤 + 截图）· {html.escape(report.target_name)}</h1>
      <div class="meta">被测地址：{html.escape(report.base_url)} · 模型：{html.escape(report.model)} · 共 {len(report.findings)} 个问题（点击图片可放大）</div>
    </div>
    <div class="pill">Grade {html.escape(report.grade)} · {report.total_score}/100 · {html.escape(grade_zh)}</div>
  </div>

  <div class="filters">
    <button class="on" onclick="filterSev('ALL', this)">全部 ({len(report.findings)})</button>
    <button onclick="filterSev('P0', this)">P0 恶性 ({report.counts.get('P0', 0)})</button>
    <button onclick="filterSev('P1', this)">P1 严重 ({report.counts.get('P1', 0)})</button>
    <button onclick="filterSev('P2', this)">P2 轻微 ({report.counts.get('P2', 0)})</button>
  </div>

  {cards_section}
</div>
<div id="zoom" onclick="this.style.display='none'"><img id="zoom-img" src="" alt="zoom" /></div>
<script>
function openZoom(src) {{
  document.getElementById('zoom-img').src = src;
  document.getElementById('zoom').style.display = 'flex';
}}
function filterSev(sev, btn) {{
  document.querySelectorAll('.filters button').forEach(b => b.classList.remove('on'));
  btn.classList.add('on');
  document.querySelectorAll('.bug-card').forEach(c => {{
    c.style.display = (sev === 'ALL' || c.dataset.sev === sev) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""


def render_html(report: AuditReport) -> str:
    """Render a self-contained, zero-CDN offline HTML audit report."""
    fg, bg, grade_zh = GRADE_COLORS[report.grade]
    dim_map = {d.key: d.label for d in report.dimensions}

    dim_rows = []
    for d in report.dimensions:
        pct = int((d.score / d.max_score) * 100) if d.max_score else 0
        bar_color = "#16a34a" if pct >= 80 else "#d97706" if pct >= 50 else "#dc2626"
        dim_rows.append(
            f"""
            <div class="dim-row">
              <div class="dim-head"><span>{html.escape(d.label)}</span><span><b>{d.score}</b> / {d.max_score}（扣 {d.deductions}，{d.finding_count} 项）</span></div>
              <div class="bar-bg"><div class="bar-fg" style="width:{pct}%;background:{bar_color}"></div></div>
            </div>
            """
        )

    finding_rows = []
    for f in report.findings:
        sev_cls = f.severity.lower()
        rc = ROOT_CAUSE_LABELS.get(f.root_cause, f.root_cause)
        thumb_uri = _img_to_data_uri(f.screenshot)
        thumb_html = f'<div style="margin-top:6px"><img src="{thumb_uri}" style="max-width:180px;border:1px solid #d1d5db;border-radius:6px" /></div>' if thumb_uri else ""
        finding_rows.append(
            f"""
            <tr>
              <td><code>{html.escape(f.id)}</code></td>
              <td><span class="sev {sev_cls}">{html.escape(f.severity)}</span></td>
              <td class="num">-{f.deduction}</td>
              <td>{html.escape(dim_map.get(f.dimension, f.dimension))}</td>
              <td><b>{html.escape(f.title)}</b><div class="sub">{html.escape(f.detail)}</div>{thumb_html}</td>
              <td>{html.escape(rc)}</td>
              <td class="ev">{html.escape((f.evidence or f.repro or '—')[:200])}</td>
            </tr>
            """
        )

    findings_html = (
        f"""<table><thead><tr><th>ID</th><th>级别</th><th>扣分</th><th>维度</th><th>问题描述</th><th>归因</th><th>证据/复现</th></tr></thead><tbody>{''.join(finding_rows)}</tbody></table>"""
        if finding_rows
        else "<p class='empty'>本次体检未发现问题。</p>"
    )

    probes_html = "".join(
        f"<li><code>{html.escape(p.name)}</code> <b>[{html.escape(p.status)}]</b> ({p.duration_ms}ms) — {html.escape(p.detail)}</li>"
        for p in report.probes
    )
    token_html = (
        f'<div class="meta">{html.escape(_token_usage_line(report.token_usage))}</div>'
        if report.token_usage is not None
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>制品体检报告 · {html.escape(report.target_name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; background:#f6f7f9; color:#1f2937; margin:0; padding:28px; }}
  .wrap {{ max-width:1120px; margin:0 auto; }}
  .hero {{ background:#fff; border:1px solid #e5e7eb; border-radius:14px; padding:24px; display:flex; justify-content:space-between; align-items:center; gap:20px; }}
  .badge {{ background:{bg}; color:{fg}; border:1px solid {fg}33; border-radius:12px; padding:14px 22px; text-align:center; min-width:150px; }}
  .badge .g {{ font-size:34px; font-weight:800; line-height:1.1; }}
  .badge .s {{ font-size:13px; margin-top:4px; font-weight:600; }}
  .meta {{ font-size:13px; color:#6b7280; margin-top:8px; }}
  .reason {{ margin-top:10px; font-size:14px; color:#374151; }}
  .links {{ margin-top:10px; font-size:13px; }}
  .links a {{ color:#2563eb; text-decoration:none; font-weight:600; }}
  .card {{ background:#fff; border:1px solid #e5e7eb; border-radius:14px; padding:20px 24px; margin-top:16px; }}
  h1 {{ margin:0; font-size:22px; }}
  h2 {{ margin:0 0 14px 0; font-size:16px; }}
  .dim-row {{ margin-bottom:12px; }}
  .dim-head {{ display:flex; justify-content:space-between; font-size:13.5px; margin-bottom:5px; }}
  .bar-bg {{ height:10px; background:#f3f4f6; border-radius:6px; overflow:hidden; }}
  .bar-fg {{ height:100%; border-radius:6px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ border-bottom:1px solid #f0f1f4; padding:10px 8px; text-align:left; vertical-align:top; }}
  th {{ color:#6b7280; font-weight:600; background:#fafafa; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .sub {{ color:#6b7280; font-size:12px; margin-top:4px; }}
  .ev {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11.5px; color:#4b5563; max-width:260px; word-break:break-all; }}
  .sev {{ display:inline-block; padding:2px 8px; border-radius:999px; font-weight:700; font-size:11.5px; }}
  .sev.p0 {{ background:#fee2e2; color:#b91c1c; }}
  .sev.p1 {{ background:#fef3c7; color:#b45309; }}
  .sev.p2 {{ background:#e0f2fe; color:#0369a1; }}
  .empty {{ color:#15803d; font-weight:600; }}
  ul {{ margin:0; padding-left:20px; font-size:13px; line-height:1.8; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div>
      <h1>{html.escape(report.target_name)}</h1>
      <div class="meta">URL: {html.escape(report.base_url)} · Agent: {html.escape(report.agent)} · Model: {html.escape(report.model)} · Mode: {html.escape(report.mode)}</div>
      {token_html}
      <div class="reason"><b>判定结论：</b>{html.escape(report.grade_reason)}</div>
      <div class="links">→ <a href="./bug-list.html">打开带完整可复现步骤截图的 Bug 清单（bug-list.html）</a></div>
    </div>
    <div class="badge">
      <div class="g">Grade {html.escape(report.grade)}</div>
      <div class="s">{report.total_score} / 100 · {html.escape(grade_zh)}</div>
    </div>
  </div>

  <div class="card">
    <h2>五维底线得分（P0={report.counts.get('P0', 0)} · P1={report.counts.get('P1', 0)} · P2={report.counts.get('P2', 0)}）</h2>
    {''.join(dim_rows)}
  </div>

  <div class="card">
    <h2>结构化问题列表（共 {len(report.findings)} 项）</h2>
    {findings_html}
  </div>

  <div class="card">
    <h2>探针执行记录</h2>
    <ul>{probes_html}</ul>
  </div>
</div>
</body>
</html>
"""


def write_report_bundle(report: AuditReport, out_dir: Path) -> dict[str, str]:
    """Write audit-report.{json,md,html}, bug-list.{md,html}, and octagon verdict.json into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "audit-report.json"
    md_path = out_dir / "audit-report.md"
    html_path = out_dir / "audit-report.html"
    bug_md_path = out_dir / "bug-list.md"
    bug_html_path = out_dir / "bug-list.html"
    verdict_path = out_dir / "verdict.json"

    json_path.write_text(
        json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_html(report), encoding="utf-8")
    bug_md_path.write_text(render_bug_list_markdown(report, base_dir=out_dir), encoding="utf-8")
    bug_html_path.write_text(render_bug_list_html(report), encoding="utf-8")

    verdict = report_to_verdict(report)
    verdict_path.write_text(
        json.dumps(verdict.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "html": str(html_path),
        "bug_list_md": str(bug_md_path),
        "bug_list_html": str(bug_html_path),
        "verdict": str(verdict_path),
    }
