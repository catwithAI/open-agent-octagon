"""Layer 1a: Black-box Playwright multi-role UI crawl & health probe with step-by-step screenshot repros."""

from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

from ..models import AccountSpec, AuditTarget, Finding, ProbeSummary, ReproStep

ERROR_BANNER_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "PocketBase 请求自动取消红框",
        re.compile(r"autocancell|The request was aborted", re.IGNORECASE),
        "scaffold_runtime",
    ),
    (
        "PocketBase 后端通用报错文案暴露给用户",
        re.compile(r"Something went wrong while processing your request", re.IGNORECASE),
        "model_impl",
    ),
    (
        "界面渲染出现 NaN / undefined 异常值",
        re.compile(r"\bNaN\b|\bundefined\b"),
        "model_impl",
    ),
]

# PocketBase record IDs are 15-char lowercase alphanumeric strings (must contain both letters and digits)
RAW_PB_ID_RE = re.compile(r"\b(?=[a-z0-9]{15}\b)(?=.*[a-z])(?=.*[0-9])[a-z0-9]{15}\b")

DESTRUCTIVE_WORDS = (
    "退出",
    "登出",
    "删除",
    "清空",
    "注销",
    "停用",
    "下架",
    "重置",
    "确认丢单",
    "提交",
    "保存",
    "确认",
    "扣",
    "撤",
    "记这笔",
    "登录",
)

SAFE_OPEN_WORDS = (
    "查看",
    "详情",
    "的卡",
    "办卡",
    "充值",
    "新增",
    "新建",
    "编辑",
    "明细",
    "记录",
    "历史",
    "日志",
    "设置",
    "展开",
)


def _dismiss_preview_banner(page) -> None:
    """Dismiss Blade Agent preview environment floating notice if present."""
    try:
        btn = page.locator("button:has-text('我知道了')").first
        if btn.count() > 0 and btn.is_visible():
            btn.click()
            page.wait_for_timeout(200)
    except Exception:
        pass


def _parse_cookies(cookie_header: str, base_url: str) -> list[dict]:
    if not cookie_header.strip():
        return []
    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    cookies: list[dict] = []
    for part in cookie_header.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies.append(
            {
                "name": name.strip(),
                "value": value.strip(),
                "domain": host,
                "path": "/",
            }
        )
    return cookies


def _login_as(page, acc: AccountSpec) -> bool:
    pw = page.locator("input[type='password']").first
    if pw.count() == 0:
        return False
    id_input = page.locator(
        "input[type='email'], input[placeholder*='邮箱'], input[placeholder*='账号'], input[type='text']"
    ).first
    if id_input.count() == 0:
        return False
    id_input.fill(acc.identity)
    pw.fill(acc.password)
    submit = page.locator("button[type='submit'], button:has-text('登录')").first
    if submit.count() == 0:
        return False
    submit.click()
    page.wait_for_timeout(1200)
    return page.locator("input[type='password']").count() == 0


def _try_logout(page) -> None:
    btn = page.locator("button:has-text('退出'), button:has-text('登出')").first
    if btn.count() > 0:
        try:
            btn.click()
            page.wait_for_timeout(600)
        except Exception:
            pass


def _capture_match_evidence_shot(
    page,
    needle: str,
    screens_dir: Path,
    slug: str,
    fallback_shot: str,
    badge_label: str = "异常位置",
) -> str:
    """Scroll to the deepest visible DOM node containing ``needle``, draw a red callout box, and capture a screenshot."""
    if not needle:
        return fallback_shot
    evidence_shot = str(screens_dir / f"{slug}.png")
    try:
        found = page.evaluate(
            """(opts) => {
                const needle = opts.needle;
                const badgeLabel = opts.badgeLabel || '异常位置';
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                let targetEl = null;
                while (walker.nextNode()) {
                    const node = walker.currentNode;
                    if (!node.nodeValue || !node.nodeValue.includes(needle)) continue;
                    const el = node.parentElement;
                    if (!el) continue;
                    const tag = (el.tagName || '').toUpperCase();
                    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'OPTION') continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 && rect.height === 0) continue;
                    targetEl = el;
                    break;
                }
                if (!targetEl) return false;
                targetEl.scrollIntoView({ block: 'center', inline: 'nearest' });
                const r = targetEl.getBoundingClientRect();
                const container = document.createElement('div');
                container.id = '__audit_redbox_overlay';
                container.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;';
                const pad = 4;
                const frame = document.createElement('div');
                frame.style.cssText = [
                    'position:fixed',
                    `left:${Math.max(2, r.left - pad)}px`,
                    `top:${Math.max(2, r.top - pad)}px`,
                    `width:${Math.min(window.innerWidth - 4, r.width + pad * 2)}px`,
                    `height:${Math.min(window.innerHeight - 4, r.height + pad * 2)}px`,
                    'border:3px solid #ef4444',
                    'border-radius:6px',
                    'background:rgba(239,68,68,0.10)',
                    'box-shadow:0 0 0 2px rgba(255,255,255,0.85), 0 4px 12px rgba(239,68,68,0.30)',
                    'box-sizing:border-box',
                ].join(';');
                const badge = document.createElement('div');
                badge.textContent = '▲ ' + badgeLabel;
                badge.style.cssText = [
                    'position:absolute',
                    'left:-2px',
                    r.top > 28 ? 'top:-24px' : 'bottom:-24px',
                    'background:#ef4444',
                    'color:#ffffff',
                    'font:600 12px/1.2 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif',
                    'padding:3px 7px',
                    'border-radius:4px',
                    'white-space:nowrap',
                    'box-shadow:0 2px 6px rgba(0,0,0,0.25)',
                ].join(';');
                frame.appendChild(badge);
                container.appendChild(frame);
                document.body.appendChild(container);
                return true;
            }""",
            {"needle": needle, "badgeLabel": badge_label},
        )
        if found:
            page.wait_for_timeout(120)
            page.screenshot(path=evidence_shot)
            page.evaluate(
                "() => { const n = document.getElementById('__audit_redbox_overlay'); if (n) n.remove(); }"
            )
            return evidence_shot
        # Fallback: full-page capture so below-the-fold content is never clipped.
        page.screenshot(path=evidence_shot, full_page=True)
        return evidence_shot
    except Exception:
        try:
            page.evaluate(
                "() => { const n = document.getElementById('__audit_redbox_overlay'); if (n) n.remove(); }"
            )
        except Exception:
            pass
        return fallback_shot


def _clone_steps(steps: list[ReproStep], extra: ReproStep | None = None) -> list[ReproStep]:
    out = [
        ReproStep(
            step=i,
            action=s.action,
            expected=s.expected,
            actual=s.actual,
            screenshot=s.screenshot,
        )
        for i, s in enumerate(steps, 1)
    ]
    if extra is not None:
        out.append(
            ReproStep(
                step=len(out) + 1,
                action=extra.action,
                expected=extra.expected,
                actual=extra.actual,
                screenshot=extra.screenshot,
            )
        )
    return out


def run_browser_crawl_probe(
    target: AuditTarget,
    out_dir: Path,
    start_idx: int = 1,
) -> tuple[list[Finding], list[str], ProbeSummary]:
    """Visit the live web app across roles, crawl menus/safe triggers, capture step-by-step screenshots and errors."""
    t0 = time.monotonic()
    if not target.run_browser:
        return [], [], ProbeSummary(name="browser_crawl", status="skipped", detail="已关闭浏览器爬点探针")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], [], ProbeSummary(
            name="browser_crawl",
            status="skipped",
            detail="未安装 playwright（请运行 uv sync --extra browser）",
        )

    screens_dir = out_dir / "screens"
    screens_dir.mkdir(parents=True, exist_ok=True)

    findings: list[Finding] = []
    screenshots: list[str] = []
    idx = start_idx
    seen_fingerprints: set[str] = set()

    def add(fingerprint: str, **kwargs) -> None:
        nonlocal idx
        if fingerprint in seen_fingerprints:
            return
        seen_fingerprints.add(fingerprint)
        findings.append(Finding(id=f"UI-{idx:02d}", probe="browser_crawl", **kwargs))
        idx += 1

    base_host = urlparse(target.base_url).hostname or ""
    http_errors: list[dict] = []
    console_errors: list[dict] = []
    external_reqs: list[str] = []
    favicon_404_urls: set[str] = set()
    pages_visited = 0

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception:
                browser = p.chromium.launch(channel="chrome")
            context = browser.new_context(viewport={"width": 1366, "height": 860})
            cookies = _parse_cookies(target.gateway_cookie, target.base_url)
            if cookies:
                context.add_cookies(cookies)

            page = context.new_page()
            current_context_label = "登录/首页"
            current_trail: list[ReproStep] = []

            def on_response(resp):
                try:
                    url = resp.url
                    host = urlparse(url).hostname or ""
                    if host and host != base_host and not host.endswith(".bladeai.com.cn") and not host.endswith(".bladeai.site"):
                        external_reqs.append(url[:120])
                    if resp.status >= 400:
                        if url.endswith("/favicon.ico"):
                            favicon_404_urls.add(url)
                            return
                        body_snippet = ""
                        try:
                            body_snippet = resp.text()[:200].replace("\n", " ")
                        except Exception:
                            pass
                        http_errors.append(
                            {
                                "where": current_context_label,
                                "status": resp.status,
                                "method": resp.request.method,
                                "path": urlparse(url).path + (("?" + urlparse(url).query) if urlparse(url).query else ""),
                                "body": body_snippet,
                                "trail": _clone_steps(current_trail),
                            }
                        )
                except Exception:
                    pass

            def on_console(msg):
                if msg.type != "error":
                    return
                txt = msg.text or ""
                loc_url = ""
                try:
                    loc_url = (msg.location or {}).get("url", "") or ""
                except Exception:
                    pass
                if "favicon.ico" in txt or "favicon.ico" in loc_url:
                    return
                if "status of 404" in txt and favicon_404_urls and not any(e["status"] == 404 for e in http_errors):
                    return
                console_errors.append(
                    {
                        "where": current_context_label,
                        "text": f"[{current_context_label}] CONSOLE_ERR: {txt}",
                        "trail": _clone_steps(current_trail),
                    }
                )

            page.on("response", on_response)
            page.on(
                "pageerror",
                lambda e: console_errors.append(
                    {
                        "where": current_context_label,
                        "text": f"[{current_context_label}] PAGEERROR: {e}",
                        "trail": _clone_steps(current_trail),
                    }
                ),
            )
            page.on("console", on_console)

            # 1. Open landing / login page
            landing_resp = page.goto(target.base_url, wait_until="networkidle", timeout=20000)
            if landing_resp and landing_resp.status >= 500:
                browser.close()
                return findings, screenshots, ProbeSummary(
                    name="browser_crawl",
                    status="error",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    detail=f"入口地址返回 HTTP {landing_resp.status}，被测应用未就绪或已休眠",
                )
            page.wait_for_timeout(600)
            _dismiss_preview_banner(page)
            landing_shot = str(screens_dir / "00-landing.png")
            page.screenshot(path=landing_shot)
            screenshots.append(landing_shot)
            pages_visited += 1

            landing_step = ReproStep(
                step=1,
                action=f"打开应用入口 {target.base_url}",
                expected="正常渲染登录页或首页",
                actual="页面已加载",
                screenshot=landing_shot,
            )
            current_trail = [landing_step]
            for ce in console_errors:
                if not ce.get("trail"):
                    ce["trail"] = [landing_step]

            landing_text = (page.inner_text("body") or "").strip()
            if len(landing_text) < 5:
                add(
                    "blank_landing",
                    severity="P0",
                    dimension="core_flow",
                    title="首页白屏或无法正常渲染",
                    detail="访问入口地址后页面可见文字为空。",
                    deduction=30,
                    repro=f"打开 {target.base_url}",
                    repro_steps=[
                        ReproStep(
                            step=1,
                            action=f"打开 {target.base_url}",
                            expected="显示完整登录页或业务界面",
                            actual="页面白屏（可见文本长度 < 5）",
                            screenshot=landing_shot,
                        )
                    ],
                    evidence=f"body_len={len(landing_text)}",
                    screenshot=landing_shot,
                    root_cause="model_impl",
                )

            def inspect_current_screen(label: str, shot: str, trail: list[ReproStep]) -> None:
                body_text = page.inner_text("body") or ""
                base_stem = Path(shot).stem
                for title, pat, rc in ERROR_BANNER_PATTERNS:
                    m = pat.search(body_text)
                    if m:
                        ev_slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", f"{base_stem}-err-{title}")[:64]
                        ev_shot = _capture_match_evidence_shot(
                            page, m.group(0), screens_dir, ev_slug, shot, badge_label="异常报错"
                        )
                        if ev_shot != shot and ev_shot not in screenshots:
                            screenshots.append(ev_shot)
                        add(
                            f"banner:{title}",
                            severity="P1",
                            dimension="zero_basic_errors",
                            title=f"页面常驻报错：{title}",
                            detail=f"在「{label}」界面可见异常报错文字：{m.group(0)}",
                            deduction=8,
                            repro=f"进入「{label}」即可看到报错横幅",
                            repro_steps=_clone_steps(
                                trail,
                                ReproStep(
                                    step=0,
                                    action=f"观察「{label}」页面内容（滚动定位至报错处）",
                                    expected="无技术报错或异常英文提示",
                                    actual=f"页面直接展示异常文字：{m.group(0)}",
                                    screenshot=ev_shot,
                                ),
                            ),
                            evidence=m.group(0),
                            screenshot=ev_shot,
                            root_cause=rc,  # type: ignore[arg-type]
                        )
                raw_ids = RAW_PB_ID_RE.findall(body_text)
                if raw_ids:
                    ev_slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", f"{base_stem}-raw-id")[:64]
                    ev_shot = _capture_match_evidence_shot(
                        page, raw_ids[0], screens_dir, ev_slug, shot, badge_label="原始 ID"
                    )
                    if ev_shot != shot and ev_shot not in screenshots:
                        screenshots.append(ev_shot)
                    add(
                        "raw_pb_id",
                        severity="P2",
                        dimension="zero_basic_errors",
                        title="界面直接展示数据库原始 15 位记录 ID",
                        detail=f"在「{label}」界面直接渲染了未映射名称的原始记录 ID：{', '.join(raw_ids[:3])}",
                        deduction=3,
                        repro=f"进入「{label}」并向下滚动查看列表或明细列",
                        repro_steps=_clone_steps(
                            trail,
                            ReproStep(
                                step=0,
                                action=f"滚动查看「{label}」中的列表/明细列（已红框标注原始 ID 位置）",
                                expected="显示人类可读的姓名或业务名称",
                                actual=f"直接暴露原始记录 ID：{', '.join(raw_ids[:3])}",
                                screenshot=ev_shot,
                            ),
                        ),
                        evidence=", ".join(raw_ids[:5]),
                        screenshot=ev_shot,
                        root_cause="model_impl",
                    )

            inspect_current_screen("登录/首页", landing_shot, [landing_step])

            # 2. Visit with each account (up to 3 distinct roles)
            seen_roles: set[str] = set()
            accounts_to_test: list[AccountSpec] = []
            for a in target.accounts:
                if a.role not in seen_roles:
                    seen_roles.add(a.role)
                    accounts_to_test.append(a)

            for acc_i, acc in enumerate(accounts_to_test[:3], 1):
                current_context_label = f"{acc.role}({acc.label})/登录"
                if page.locator("input[type='password']").count() == 0:
                    _try_logout(page)

                login_ok = _login_as(page, acc)
                _dismiss_preview_banner(page)
                login_shot = str(screens_dir / f"{acc_i:02d}-{acc.role}-after-login.png")
                page.screenshot(path=login_shot)
                screenshots.append(login_shot)

                if not login_ok:
                    add(
                        f"login_fail:{acc.role}",
                        severity="P0",
                        dimension="core_flow",
                        title=f"角色「{acc.role} / {acc.label}」登录失败",
                        detail=f"使用 {acc.identity} 提交登录表单后仍停留在登录页。",
                        deduction=15,
                        repro=f"以 {acc.identity} 登录 {target.base_url}",
                        repro_steps=_clone_steps(
                            [landing_step],
                            ReproStep(
                                step=0,
                                action=f"输入账号 {acc.identity} 与密码并点击登录",
                                expected=f"成功进入 {acc.role}（{acc.label}）工作台",
                                actual="登录未跳转，仍停留在登录表单",
                                screenshot=login_shot,
                            ),
                        ),
                        evidence=f"role={acc.role}",
                        screenshot=login_shot,
                        root_cause="model_impl",
                    )
                    continue

                login_step = ReproStep(
                    step=2,
                    action=f"以角色「{acc.role} / {acc.label}」（账号 {acc.identity}）登录系统",
                    expected="登录成功并进入应用主界面",
                    actual="登录成功",
                    screenshot=login_shot,
                )
                role_base_trail = [landing_step, login_step]
                current_trail = role_base_trail

                # Check refresh persistence once for the first logged-in account
                if acc_i == 1:
                    page.reload(wait_until="networkidle", timeout=15000)
                    page.wait_for_timeout(800)
                    if page.locator("input[type='password']").count() > 0:
                        reload_shot = str(screens_dir / f"{acc_i:02d}-{acc.role}-reload-lost.png")
                        page.screenshot(path=reload_shot)
                        screenshots.append(reload_shot)
                        add(
                            "refresh_loses_auth",
                            severity="P1",
                            dimension="core_flow",
                            title="刷新页面后登录态丢失",
                            detail=f"「{acc.label}」登录后刷新浏览器被踢回登录页。",
                            deduction=8,
                            repro="登录成功后按浏览器刷新",
                            repro_steps=_clone_steps(
                                role_base_trail,
                                ReproStep(
                                    step=0,
                                    action="刷新浏览器页面（F5 / Reload）",
                                    expected="保持当前登录身份并停留在应用内",
                                    actual="登录态丢失，被踢回登录页",
                                    screenshot=reload_shot,
                                ),
                            ),
                            evidence="reload -> password input visible",
                            screenshot=reload_shot,
                            root_cause="model_impl",
                        )
                        _login_as(page, acc)

                nav_btns = page.locator("aside nav button, aside button, nav button, [role='tab']")
                nav_count = min(nav_btns.count(), 12)
                visited_labels: set[str] = set()

                for ni in range(nav_count):
                    btn = nav_btns.nth(ni)
                    try:
                        if not btn.is_visible():
                            continue
                        label_txt = (btn.inner_text() or "").strip().replace("\n", " ")
                    except Exception:
                        continue
                    if not label_txt or label_txt in visited_labels:
                        continue
                    if any(w in label_txt for w in ("退出", "登出")):
                        continue
                    visited_labels.add(label_txt)

                    current_context_label = f"{acc.role}({acc.label})/{label_txt}"
                    before_nav_errs = len(http_errors)
                    try:
                        btn.click()
                        page.wait_for_timeout(800)
                    except Exception:
                        continue
                    pages_visited += 1
                    safe_name = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", f"{acc_i:02d}-{acc.role}-{label_txt}")[:50]
                    shot = str(screens_dir / f"{safe_name}.png")
                    page.screenshot(path=shot)
                    screenshots.append(shot)

                    nav_step = ReproStep(
                        step=3,
                        action=f"点击左侧导航切换到「{label_txt}」页面",
                        expected=f"正常加载「{label_txt}」数据且无报错",
                        actual="页面已加载" if len(http_errors) == before_nav_errs else f"加载期间出现 {len(http_errors) - before_nav_errs} 个接口报错",
                        screenshot=shot,
                    )
                    nav_trail = [*role_base_trail, nav_step]
                    current_trail = nav_trail
                    # Backfill screenshot onto any http error triggered while navigating
                    for he in http_errors[before_nav_errs:]:
                        he["screenshot"] = shot
                        he["trail"] = _clone_steps(nav_trail)

                    inspect_current_screen(current_context_label, shot, nav_trail)

                    # Click up to 4 distinct safe detail/modal triggers on this page (both buttons and inline table links)
                    triggers = page.locator(
                        "main button, main a, table button, table a, [role='button']"
                    )
                    clicked_triggers = 0
                    seen_trigger_texts: set[str] = set()
                    for ti in range(min(triggers.count(), 40)):
                        if clicked_triggers >= 4:
                            break
                        tb = triggers.nth(ti)
                        try:
                            if not tb.is_visible():
                                continue
                            # Skip sidebar/nav items already crawled above
                            in_nav = tb.evaluate("el => Boolean(el.closest('aside, nav'))")
                            if in_nav:
                                continue
                            href = tb.get_attribute("href") or ""
                            if href.startswith("http://") or href.startswith("https://"):
                                continue
                            ttxt = (tb.inner_text() or "").strip().replace("\n", " ")
                        except Exception:
                            continue
                        if not ttxt or ttxt in seen_trigger_texts:
                            continue
                        if any(dw in ttxt for dw in DESTRUCTIVE_WORDS):
                            continue
                        if not any(sw in ttxt for sw in SAFE_OPEN_WORDS):
                            continue
                        seen_trigger_texts.add(ttxt)
                        clicked_triggers += 1
                        prev_ctx = current_context_label
                        current_context_label = f"{prev_ctx} -> 点击[{ttxt}]"
                        before_errs = len(http_errors)
                        try:
                            tb.click()
                            page.wait_for_timeout(900)
                            if len(http_errors) > before_errs:
                                err_shot = str(screens_dir / f"err-{safe_name}-{clicked_triggers}.png")
                                page.screenshot(path=err_shot)
                                screenshots.append(err_shot)
                                click_step = ReproStep(
                                    step=4,
                                    action=f"点击页面按钮/链接「{ttxt}」",
                                    expected="正常打开弹窗/抽屉并加载关联数据，无接口错误",
                                    actual=f"触发 HTTP {http_errors[-1]['status']} 接口报错",
                                    screenshot=err_shot,
                                )
                                click_trail = [*nav_trail, click_step]
                                for he in http_errors[before_errs:]:
                                    he["screenshot"] = err_shot
                                    he["trail"] = _clone_steps(click_trail)
                                inspect_current_screen(current_context_label, err_shot, click_trail)
                            close_btn = page.locator(
                                "button:has-text('关闭'), button:has-text('取消'), button:has-text('返回'), [aria-label='Close']"
                            ).first
                            if close_btn.count() > 0 and close_btn.is_visible():
                                close_btn.click()
                                page.wait_for_timeout(300)
                            else:
                                page.keyboard.press("Escape")
                                page.wait_for_timeout(200)
                        except Exception:
                            pass
                        current_context_label = prev_ctx
                        current_trail = nav_trail

                _try_logout(page)

            browser.close()
    except Exception as exc:
        return findings, screenshots, ProbeSummary(
            name="browser_crawl",
            status="error",
            duration_ms=int((time.monotonic() - t0) * 1000),
            detail=f"浏览器爬点异常：{exc}",
        )

    for he in http_errors:
        fp = f"http:{he['status']}:{he['method']}:{he['path'].split('?')[0]}"
        add(
            fp,
            severity="P1",
            dimension="zero_basic_errors",
            title=f"交互触发接口报错 HTTP {he['status']}（{he['where']}）",
            detail=f"{he['method']} {he['path']} 返回 {he['status']}：{he['body']}",
            deduction=5,
            repro=f"路径：{he['where']}",
            repro_steps=he.get("trail") or [],
            evidence=f"HTTP {he['status']} {he['method']} {he['path']} -> {he['body'][:140]}",
            screenshot=he.get("screenshot"),
            root_cause="model_impl",
        )

    if console_errors:
        first_ce = console_errors[0]
        add(
            "console_errors",
            severity="P1",
            dimension="zero_basic_errors",
            title=f"浏览器控制台出现 {len(console_errors)} 条运行时错误",
            detail="；".join(c["text"] for c in console_errors[:3]),
            deduction=6,
            repro=f"路径：{first_ce['where']}，打开浏览器 DevTools Console 查看报错",
            repro_steps=first_ce.get("trail") or [],
            evidence="\n".join(c["text"] for c in console_errors[:5]),
            screenshot=(first_ce.get("trail")[-1].screenshot if first_ce.get("trail") else None),
            root_cause="model_impl",
        )

    if external_reqs:
        uniq_ext = sorted(set(external_reqs))
        add(
            "external_cdn_runtime",
            severity="P1",
            dimension="zero_basic_errors",
            title=f"运行时加载了 {len(uniq_ext)} 个外部公网资源",
            detail="离线/内网环境下无法访问外部域名，可能导致字体/脚本加载失败。",
            deduction=5,
            repro="检查浏览器 Network 面板中的外部域名请求",
            repro_steps=[
                ReproStep(
                    step=1,
                    action=f"打开 {target.base_url} 并查看浏览器 Network 面板",
                    expected="所有静态资源均由同源本地提供，0 外部域名请求",
                    actual=f"请求了外部域名：{'; '.join(uniq_ext[:3])}",
                    screenshot=screenshots[0] if screenshots else None,
                )
            ],
            evidence="; ".join(uniq_ext[:5]),
            root_cause="scaffold_runtime",
        )

    ms = int((time.monotonic() - t0) * 1000)
    return findings, screenshots, ProbeSummary(
        name="browser_crawl",
        status="ok",
        duration_ms=ms,
        detail=f"遍历 {pages_visited} 个视图，采集 {len(screenshots)} 张截图，发现 {len(findings)} 项问题",
        stats={
            "pages_visited": pages_visited,
            "screenshots": len(screenshots),
            "http_4xx_5xx": len(http_errors),
            "console_errors": len(console_errors),
        },
    )
