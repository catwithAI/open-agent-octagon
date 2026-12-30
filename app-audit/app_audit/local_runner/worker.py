"""Layer 2 worker pipeline: preflight, Leader planning, Playwright vision workers, Leader review."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .adapters import extract_json_object, invoke_agent_json

DEFAULT_DEDUCTION = {"P0": 15, "P1": 6, "P2": 2}
VALID_SEVERITIES = ("P0", "P1", "P2")
VALID_DIMENSIONS = (
    "core_flow",
    "zero_basic_errors",
    "no_critical_bugs",
    "zero_invented_friction",
    "no_overbuilding",
)
VALID_ROOT_CAUSES = (
    "model_impl",
    "blueprint_compiler",
    "scaffold_runtime",
    "self_test_gap",
    "unknown",
)


def _cfg(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, dict):
        value = config.get(key, default)
    else:
        value = getattr(config, key, default)
    return default if value is None else value


def _config_dict(config: Any) -> dict[str, Any]:
    if config is None:
        return {}
    if isinstance(config, dict):
        return dict(config)
    if hasattr(config, "model_dump"):
        try:
            return dict(config.model_dump(mode="json"))
        except Exception:
            pass
    keys = (
        "enabled",
        "runner_id",
        "leader_agent",
        "leader_model",
        "worker_agent",
        "worker_model",
        "worker_concurrency",
        "max_steps_per_mission",
    )
    return {k: getattr(config, k) for k in keys if hasattr(config, k)}


def _sanitize_target_for_prompt(target: dict[str, Any]) -> dict[str, Any]:
    """Strip gateway_cookie and bulky secrets before sending target context to LLM prompts."""
    if not isinstance(target, dict):
        return {}
    return {
        k: v
        for k, v in target.items()
        if k not in ("gateway_cookie", "auth", "cookie", "token")
    }


def _invoke(
    invoke_fn: Callable[..., Any] | None,
    agent: str,
    prompt: str,
    *,
    model: str = "",
    images: list[str] | None = None,
    add_dir: str | Path | None = None,
    timeout: int = 180,
) -> dict[str, Any]:
    if invoke_fn is None:
        return invoke_agent_json(
            agent,
            prompt,
            model=model,
            images=images,
            add_dir=add_dir,
            timeout=timeout,
        )
    kwargs: dict[str, Any] = {
        "model": model,
        "images": images,
        "add_dir": add_dir,
    }
    try:
        sig = inspect.signature(invoke_fn)
        accepts_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        if not accepts_var_kw:
            kwargs = {
                k: v
                for k, v in kwargs.items()
                if k in sig.parameters
            }
    except (TypeError, ValueError):
        pass
    result = invoke_fn(agent, prompt, **kwargs)
    if isinstance(result, str):
        return extract_json_object(result)
    if isinstance(result, dict):
        # Unwrap envelopes if an injected fake returns {"result": "..."}.
        if "result" in result and isinstance(result.get("result"), str):
            try:
                inner = extract_json_object(result)
                if inner is not result:
                    return inner
            except ValueError:
                pass
        return result
    raise TypeError(f"invoke_fn must return dict or str, got {type(result)!r}")


# ---------------------------------------------------------------------------
# Phase 0: preflight
# ---------------------------------------------------------------------------
def preflight_reachability(
    base_url: str,
    gateway_cookie: str = "",
    client: Any = None,
) -> tuple[bool, str]:
    """1-second-class lightweight reachability check before spending any LLM tokens."""
    url = (base_url or "").strip()
    if not url:
        return False, "预检失败：目标地址 base_url 为空，请检查体检配置"
    headers: dict[str, str] = {}
    if gateway_cookie and gateway_cookie.strip():
        cookie = gateway_cookie.strip()
        headers["Cookie"] = cookie
    timeout = 5.0
    own_client = False
    try:
        if client is not None:
            http = client
        else:
            try:
                import httpx

                http = httpx.Client(timeout=timeout, follow_redirects=True)
                own_client = True
            except ImportError:
                http = None
        if http is not None:
            try:
                resp = http.get(url, headers=headers, timeout=timeout, follow_redirects=True)
            except TypeError:
                # Minimal fake clients may not accept timeout/follow_redirects kwargs.
                try:
                    resp = http.get(url, headers=headers, timeout=timeout)
                except TypeError:
                    resp = http.get(url, headers=headers)
            status = int(getattr(resp, "status_code", 200))
            if status >= 500:
                return (
                    False,
                    f"预检失败：被测地址返回 HTTP {status}（服务未就绪或已休眠），"
                    "请检查本机网络与制品地址后重试",
                )
            final_url = str(getattr(resp, "url", "") or "")
            orig_host = (urlparse(url).hostname or "").lower()
            final_host = (urlparse(final_url).hostname or "").lower() if final_url else ""
            if final_host and orig_host and final_host != orig_host and any(
                kw in final_host for kw in ("oauth", "auth", "sso", "login")
            ):
                return (
                    False,
                    f"预检失败：访问被网关重定向至统一认证页（{final_host}），"
                    "请检查 gateway_cookie / blade_token 是否有效或已过期",
                )
            body_text = ""
            try:
                raw_text = getattr(resp, "text", "")
                if isinstance(raw_text, str):
                    body_text = raw_text[:4000]
            except Exception:
                body_text = ""
            if "Blade Auth" in body_text and "统一身份认证" in body_text:
                return (
                    False,
                    "预检失败：被测地址被 Blade Auth 网关拦截，请检查 gateway_cookie / blade_token 是否有效或已过期",
                )
            return True, f"预检通过：目标地址可达（HTTP {status}）"
        # Stdlib fallback for portable installs without httpx.
        import urllib.error
        import urllib.request

        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                return True, f"预检通过：目标地址可达（HTTP {resp.status}）"
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                return (
                    False,
                    f"预检失败：被测地址返回 HTTP {exc.code}（服务未就绪或已休眠），"
                    "请检查本机网络与制品地址后重试",
                )
            return True, f"预检通过：目标地址可达（HTTP {exc.code}）"
        except TimeoutError:
            return False, "预检失败：连接被测地址超时，请确认本机网络可访问被测制品地址"
    except Exception as exc:
        name = type(exc).__name__
        if "Timeout" in name or "timeout" in str(exc).lower():
            return False, f"预检失败：连接被测地址超时（{exc}），请确认本机网络可访问被测制品地址"
        return False, f"预检失败：无法连接被测地址（{name}: {exc}），请确认本机网络可访问 Hub 与被测制品地址"
    finally:
        if own_client and http is not None:
            try:
                http.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Phase 1: Leader planning
# ---------------------------------------------------------------------------
def _safe_json(data: Any, limit: int = 12000) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if len(text) > limit:
        return text[:limit] + "\n...(truncated)"
    return text


def build_leader_plan_prompt(target: dict[str, Any], layer1_summary: dict[str, Any]) -> str:
    """Build the Leader planning prompt for 3-6 targeted exploratory test missions."""
    return f"""你是软件质量审计的 Leader（强模型）。请基于下面的 Layer 1 基础地图，规划 3~6 张互不冲突、可在浏览器中真实执行的 TestMission 任务卡。

必须显式覆盖以下高风险场景（结合被测系统的实际业务改写具体任务）：
1. 业务主流程写入与刷新后的持久化验证（真实提交写入，不只是浏览页面）。
2. 余额/次数/状态边界值与算账一致性：例如「储值卡剩 ¥12，输入 12 点确认应正好扣完归零」，以及仅剩赠送余额、余额不足超额拦截、恰好等于上限等边界。
3. 跨页汇总与明细对账核平：明细列表笔数与金额 vs 顶部汇总/统计数字必须一致。
4. 撤销/回滚操作与跨角色权限隔离（例如普通角色不能越权操作或查看他人数据）。
5. 需求减法与凭空卡点审查：对照原始需求，检查未要求的模块/假功能、违背原始需求的必填项或多余确认卡点（prompt-vs-UI overbuilding / invented friction）。

被测目标信息：
{_safe_json(_sanitize_target_for_prompt(target), 6000)}

Layer 1 巡检摘要（账号、页面、已有发现、原始需求）：
{_safe_json(layer1_summary, 8000)}

只输出一个严格 JSON 对象，不要输出解释或 Markdown。格式：
{{
  "missions": [
    {{
      "mission_id": "M1",
      "title": "简短任务标题",
      "role": "执行该任务的账号角色",
      "goal": "具体要完成的真实业务操作与验证目标",
      "boundary_checks": ["要核对的边界条件/算账规则", "..."],
      "expected": "符合原始需求的预期结果"
    }}
  ]
}}
共 3~6 张任务卡，mission_id 从 M1 开始。"""


def _normalize_mission(raw: Any, idx: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    goal = str(raw.get("goal") or "").strip()
    if not title and not goal:
        return None
    checks = raw.get("boundary_checks")
    if isinstance(checks, str):
        checks = [checks]
    if not isinstance(checks, list):
        checks = []
    return {
        "mission_id": str(raw.get("mission_id") or f"M{idx}").strip() or f"M{idx}",
        "title": title or f"探索任务 {idx}",
        "role": str(raw.get("role") or "").strip(),
        "goal": goal,
        "boundary_checks": [str(c) for c in checks if str(c).strip()],
        "expected": str(raw.get("expected") or "").strip(),
        "status": "pending",
        "steps_taken": 0,
        "findings_count": 0,
        "error": "",
    }


def run_leader_plan(
    target: dict[str, Any],
    layer1_summary: dict[str, Any],
    config: Any,
    *,
    invoke_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    leader_agent = str(_cfg(config, "leader_agent", "claude"))
    leader_model = str(_cfg(config, "leader_model", "") or "")
    prompt = build_leader_plan_prompt(target, layer1_summary)
    result = _invoke(
        invoke_fn,
        leader_agent,
        prompt,
        model=leader_model,
    )
    raw_missions = result.get("missions") if isinstance(result, dict) else None
    if raw_missions is None and isinstance(result, dict):
        raw_missions = result.get("plan") or result.get("test_missions")
    if not isinstance(raw_missions, list):
        raise ValueError("Leader plan response missing 'missions' list")
    missions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for i, raw in enumerate(raw_missions, 1):
        mission = _normalize_mission(raw, i)
        if not mission:
            continue
        base_id = mission["mission_id"]
        if base_id in seen_ids:
            mission["mission_id"] = f"M{i}"
        seen_ids.add(mission["mission_id"])
        missions.append(mission)
        if len(missions) >= 6:
            break
    return missions


# ---------------------------------------------------------------------------
# Phase 2: Vision worker Playwright loop
# ---------------------------------------------------------------------------
def _dismiss_banner(page: Any) -> None:
    try:
        btn = page.locator("button:has-text('我知道了')").first
        if btn.count() > 0 and btn.is_visible():
            btn.click()
            page.wait_for_timeout(200)
    except Exception:
        pass


def _parse_cookies(cookie_header: str, base_url: str) -> list[dict[str, Any]]:
    if not (cookie_header or "").strip():
        return []
    host = urlparse(base_url).hostname or ""
    cookies: list[dict[str, Any]] = []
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


def _find_account(target: dict[str, Any], role: str) -> dict[str, Any] | None:
    accounts = target.get("accounts") or []
    if not isinstance(accounts, list):
        return None
    role_norm = (role or "").strip().lower()
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        if role_norm and (
            str(acc.get("role") or "").strip().lower() == role_norm
            or role_norm in str(acc.get("role") or "").lower()
            or role_norm == str(acc.get("label") or "").strip().lower()
        ):
            return acc
    for acc in accounts:
        if isinstance(acc, dict):
            return acc
    return None


_DOM_SUMMARY_JS = r"""
() => {
  const selector = 'button, a, input, select, textarea, [role="button"], [role="tab"]';
  const all = Array.from(document.querySelectorAll(selector));
  const out = [];
  let idx = 0;
  for (const el of all) {
    if (idx >= 60) break;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    let text = '';
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      text = el.getAttribute('placeholder') || el.getAttribute('aria-label') || '';
    } else {
      text = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    }
    text = text.replace(/\s+/g, ' ').slice(0, 90);
    let value = '';
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      if (type !== 'password') value = String(el.value || '').slice(0, 60);
    }
    if (!text && !value && tag === 'a' && !el.getAttribute('href')) continue;
    el.setAttribute('data-audit-idx', String(idx));
    out.push({
      index: idx,
      tag: tag,
      type: type,
      text: text,
      placeholder: el.getAttribute('placeholder') || '',
      value: value,
      disabled: Boolean(el.disabled),
    });
    idx += 1;
  }
  return out;
}
"""


def _worker_step_prompt(
    mission: dict[str, Any],
    step: int,
    max_steps: int,
    body_text: str,
    elements: list[dict[str, Any]],
    http_errors: list[dict[str, Any]],
    screenshot_path: str,
    stuck_hint: str = "",
) -> str:
    stuck_block = f"\n⚠ 防卡死提醒：{stuck_hint}\n" if stuck_hint else ""
    return f"""你是视觉测试 Worker，正在用 Playwright 真实操作被测 Web 应用完成一张 TestMission 任务卡。

任务卡：
{_safe_json(mission, 3000)}

当前步骤：第 {step} / {max_steps} 步{stuck_block}
当前页面可见文字摘要：
{(body_text or '')[:1800]}

当前页面可交互元素索引（target_index 请使用 index 字段）：
{_safe_json(elements, 5000)}

上一步触发的 HTTP >= 400 响应日志（含 content_type 与 body 摘要）：
{_safe_json(http_errors, 2500)}

现场截图文件：{screenshot_path}

请严格输出一个 JSON 对象（不要 Markdown fence），字段如下：
{{
  "thought": "这一步的思考",
  "action": "click | fill | select | press | goto | wait | finish 之一",
  "target_index": 0,
  "value": "填写内容/按键/URL（无则空字符串）",
  "observation": "对当前页面和算账/边界结果的观察",
  "bug_suspected": false,
  "bug_detail": "若疑似缺陷，描述实际现象与预期差异",
  "highlight_texts": ["若发现问题或重点核对项，填页面上最关键的 1~3 段可见短文字（如 '储值余额不足'、'0 台车'），用于自动画红框标注；无则 []"]
}}

规则：
- 每次只执行一个动作；任务完成或已确认缺陷时 action 使用 "finish"。
- 真实执行主流程写入与边界/对账检查（例如剩 12 元就输入 12 确认，观察是否报余额不足）。
- 若页面出现与预期矛盾的报错、算账不一致或凭空卡点，将 bug_suspected 设为 true，在 bug_detail 写明，并在 highlight_texts 列出页面上直接可见的问题文字片段（越精确越好，便于自动红框标注）。
- 若同一操作连续无变化或已被错误弹窗阻断，请不要重复点击同一按钮，应换路径或使用 action="finish" 结束本任务。"""


def _normalize_worker_action(raw: dict[str, Any]) -> dict[str, Any]:
    action = str(raw.get("action") or "finish").strip().lower()
    if action not in {"click", "fill", "select", "press", "goto", "wait", "finish", "done", "stop"}:
        action = "finish" if action in ("", "none") else "click"
    target_index = raw.get("target_index")
    try:
        target_index_int = int(target_index) if target_index not in (None, "") else None
    except (TypeError, ValueError):
        target_index_int = None
    bug = raw.get("bug_suspected")
    if isinstance(bug, str):
        bug = bug.strip().lower() in ("true", "1", "yes")
    raw_hl = raw.get("highlight_texts")
    highlight_texts: list[str] = []
    if isinstance(raw_hl, list):
        highlight_texts = [str(x).strip() for x in raw_hl if str(x or "").strip()][:4]
    elif isinstance(raw_hl, str) and raw_hl.strip():
        highlight_texts = [raw_hl.strip()]
    return {
        "thought": str(raw.get("thought") or ""),
        "action": action,
        "target_index": target_index_int,
        "value": str(raw.get("value") or ""),
        "observation": str(raw.get("observation") or ""),
        "bug_suspected": bool(bug),
        "bug_detail": str(raw.get("bug_detail") or ""),
        "highlight_texts": highlight_texts,
    }


_ANNOTATE_OVERLAY_JS = """
(opts) => {
  const texts = Array.isArray(opts.highlight_texts) ? opts.highlight_texts.filter(Boolean) : [];
  const targetIdx = opts.target_index;
  const isBug = Boolean(opts.is_bug);
  const actionLabel = opts.action_label || '';

  const boxes = [];
  const seen = new Set();

  function addEl(el, label, primary) {
    if (!el || seen.has(el)) return;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    seen.add(el);
    boxes.push({ el, label, primary });
  }

  function findByText(needle) {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (!node.nodeValue || !node.nodeValue.includes(needle)) continue;
      const el = node.parentElement;
      if (!el) continue;
      const tag = (el.tagName || '').toUpperCase();
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'OPTION') continue;
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) continue;
      return el;
    }
    return null;
  }

  for (const t of texts) {
    const el = findByText(t);
    if (el) addEl(el, isBug ? '问题点' : '核对项', true);
  }

  if (isBug && boxes.length === 0) {
    const errNodes = document.querySelectorAll('.notice.err, [role="alert"], .error, .alert-danger, .text-red-600');
    for (const el of errNodes) {
      if (boxes.length >= 2) break;
      addEl(el, '报错位置', true);
    }
  }

  if (targetIdx !== null && targetIdx !== undefined) {
    const targetEl = document.querySelector(`[data-audit-idx="${targetIdx}"]`);
    if (targetEl) addEl(targetEl, actionLabel || '操作目标', boxes.length === 0);
  }

  if (boxes.length === 0) return false;

  // Scroll the primary focus box into the viewport before measuring overlay coordinates.
  try {
    boxes[0].el.scrollIntoView({ block: 'center', inline: 'nearest' });
  } catch (e) {}

  const container = document.createElement('div');
  container.id = '__audit_redbox_overlay';
  container.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;';

  for (const item of boxes.slice(0, 4)) {
    const r = item.el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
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
      'background:rgba(239,68,68,0.08)',
      'box-shadow:0 0 0 2px rgba(255,255,255,0.85), 0 4px 12px rgba(239,68,68,0.28)',
      'box-sizing:border-box',
    ].join(';');

    if (item.label) {
      const badge = document.createElement('div');
      badge.textContent = '▲ ' + item.label;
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
    }
    container.appendChild(frame);
  }

  document.body.appendChild(container);
  return true;
}
"""


def _capture_annotated_step_shot(
    page: Any,
    shot_path: str,
    *,
    highlight_texts: list[str],
    target_index: int | None,
    is_bug: bool,
    action_label: str,
) -> bool:
    """Draw non-invasive red highlight boxes over key DOM elements, overwrite shot_path, then clean up."""
    if not shot_path:
        return False
    if not highlight_texts and target_index is None and not is_bug:
        return False
    try:
        drawn = page.evaluate(
            _ANNOTATE_OVERLAY_JS,
            {
                "highlight_texts": highlight_texts,
                "target_index": target_index,
                "is_bug": is_bug,
                "action_label": action_label,
            },
        )
        if not drawn:
            return False
        page.wait_for_timeout(100)
        page.screenshot(path=shot_path)
        return True
    except Exception:
        return False
    finally:
        try:
            page.evaluate(
                "() => { const n = document.getElementById('__audit_redbox_overlay'); if (n) n.remove(); }"
            )
        except Exception:
            pass


_OFFLINE_HTTP_STATUSES = {502, 503, 504}
_OFFLINE_BODY_MARKERS = (
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway time-out",
    "504 gateway timeout",
    "bad gateway",
    "service temporarily unavailable",
)


def _detect_service_offline(
    nav_status: int | None,
    body_text: str,
    elements: list[dict[str, Any]],
    http_errors: list[dict[str, Any]],
) -> str | None:
    """Detect mid-run target service outage (502/503/504 or completely blank page) to abort immediately."""
    if nav_status in _OFFLINE_HTTP_STATUSES:
        return f"被测服务离线（主页面返回 HTTP {nav_status}），已中止执行"
    for err in http_errors:
        st = int(err.get("status") or 0)
        if st in _OFFLINE_HTTP_STATUSES:
            path = str(err.get("path") or "/")
            return f"被测服务离线（{path} 返回 HTTP {st}），已中止执行"
    clean_body = (body_text or "").strip()
    lower_body = clean_body.lower()
    for marker in _OFFLINE_BODY_MARKERS:
        if marker in lower_body and len(clean_body) < 800:
            return f"被测服务离线（页面显示 {marker}），已中止执行"
    if len(clean_body) < 5 and len(elements) == 0:
        return "被测服务离线或已休眠（页面白屏且无任何可交互元素），已中止执行"
    return None


def _compute_screen_fingerprint(
    body_text: str,
    elements: list[dict[str, Any]],
) -> str:
    """Build a lightweight page-state fingerprint to detect stuck loops."""
    el_sig = [
        (e.get("tag"), e.get("text"), e.get("value"), e.get("disabled"))
        for e in (elements or [])[:60]
        if isinstance(e, dict)
    ]
    payload = (body_text or "").strip()[:2000] + "\n" + json.dumps(el_sig, ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8", errors="ignore")).hexdigest()[:16]


def run_vision_worker_mission(
    mission: dict[str, Any],
    target: dict[str, Any],
    config: Any,
    screens_dir: str | Path,
    *,
    invoke_fn: Callable[..., Any] | None = None,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one mission with a Runner-managed Playwright loop driven by the Worker CLI."""
    mission_id = str(mission.get("mission_id") or "M1")
    title = str(mission.get("title") or mission_id)
    role = str(mission.get("role") or "")
    max_steps = max(1, int(_cfg(config, "max_steps_per_mission", 25) or 25))
    worker_agent = str(_cfg(config, "worker_agent", "agy"))
    worker_model = str(_cfg(config, "worker_model", "") or "")
    screens_path = Path(screens_dir)
    screens_path.mkdir(parents=True, exist_ok=True)
    base_url = str(target.get("base_url") or "").strip()
    gateway_cookie = str(target.get("gateway_cookie") or "")

    result: dict[str, Any] = {
        "mission_id": mission_id,
        "title": title,
        "status": "done",
        "steps_taken": 0,
        "findings": [],
        "repro_steps": [],
        "logs": [],
        "error": "",
        "env_offline": False,
    }
    if abort_event is not None and abort_event.is_set():
        result["status"] = "failed"
        result["env_offline"] = True
        result["error"] = "被测服务已离线，跳过该任务"
        return result
    if not base_url:
        result["status"] = "failed"
        result["error"] = "target.base_url 为空"
        return result

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        result["status"] = "failed"
        result["error"] = "本机未安装 Playwright（请运行 pip install playwright && playwright install chromium）"
        return result

    repro_steps: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    http_errors: list[dict[str, Any]] = []
    steps_taken = 0

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception:
                browser = p.chromium.launch(channel="chrome")
            context = browser.new_context(viewport={"width": 1366, "height": 860})
            cookies = _parse_cookies(gateway_cookie, base_url)
            if cookies:
                context.add_cookies(cookies)
            page = context.new_page()

            def on_response(resp: Any) -> None:
                try:
                    url = resp.url
                    if url.endswith("/favicon.ico"):
                        return
                    if resp.status >= 400:
                        path = urlparse(url).path
                        query = urlparse(url).query
                        ct = ""
                        try:
                            ct = str(resp.headers.get("content-type") or "").split(";")[0].strip()
                        except Exception:
                            pass
                        body_snippet = ""
                        try:
                            body_snippet = re.sub(r"\s+", " ", resp.text()[:240]).strip()
                        except Exception:
                            pass
                        http_errors.append(
                            {
                                "status": resp.status,
                                "method": resp.request.method,
                                "path": path + (("?" + query) if query else ""),
                                "content_type": ct,
                                "body": body_snippet[:200],
                            }
                        )
                except Exception:
                    pass

            page.on("response", on_response)
            try:
                nav_resp = page.goto(base_url, wait_until="networkidle", timeout=20000)
                nav_status = nav_resp.status if nav_resp is not None else None
            except Exception as nav_exc:
                err_txt = str(nav_exc)[:240]
                if any(k in err_txt for k in ("ERR_CONNECTION_REFUSED", "ERR_NAME_NOT_RESOLVED", "ERR_CONNECTION_RESET", "Timeout")):
                    if abort_event is not None:
                        abort_event.set()
                    result["status"] = "failed"
                    result["env_offline"] = True
                    result["error"] = f"被测服务离线或连接超时（{err_txt}），已中止执行"
                    try:
                        browser.close()
                    except Exception:
                        pass
                    return result
                raise

            page.wait_for_timeout(500)
            _dismiss_banner(page)

            # Check immediate outage / blank landing before login or LLM call.
            try:
                init_elements = page.evaluate(_DOM_SUMMARY_JS)
                if not isinstance(init_elements, list):
                    init_elements = []
            except Exception:
                init_elements = []
            try:
                init_body = (page.inner_text("body") or "").strip()
            except Exception:
                init_body = ""
            init_offline = _detect_service_offline(nav_status, init_body, init_elements, http_errors)
            if init_offline:
                if abort_event is not None:
                    abort_event.set()
                result["status"] = "failed"
                result["env_offline"] = True
                result["error"] = init_offline
                logs.append({"step": 0, "event": "env_offline", "detail": init_offline})
                try:
                    browser.close()
                except Exception:
                    pass
                result["logs"] = logs
                return result

            # Login as mission role when a login form is present.
            acc = _find_account(target, role)
            if acc and page.locator("input[type='password']").count() > 0:
                try:
                    id_input = page.locator(
                        "input[type='email'], input[placeholder*='邮箱'], input[placeholder*='账号'], input[type='text']"
                    ).first
                    if id_input.count() > 0:
                        id_input.fill(str(acc.get("identity") or ""))
                    page.locator("input[type='password']").first.fill(str(acc.get("password") or ""))
                    submit = page.locator("button[type='submit'], button:has-text('登录')").first
                    if submit.count() > 0:
                        submit.click()
                        page.wait_for_timeout(1200)
                    _dismiss_banner(page)
                except Exception:
                    pass

            login_shot = str(screens_path / f"{mission_id}-00-login.png")
            try:
                page.screenshot(path=login_shot)
            except Exception:
                login_shot = ""

            last_fingerprint = ""
            unchanged_streak = 0
            last_action_was_wait = False

            for step in range(1, max_steps + 1):
                if abort_event is not None and abort_event.is_set():
                    result["status"] = "failed"
                    result["env_offline"] = True
                    result["error"] = "其他任务检测到被测服务离线，已中止执行"
                    break

                steps_taken = step
                shot_path = str(screens_path / f"{mission_id}-step-{step}.png")
                try:
                    page.screenshot(path=shot_path)
                except Exception:
                    shot_path = ""

                try:
                    elements = page.evaluate(_DOM_SUMMARY_JS)
                except Exception:
                    elements = []
                if not isinstance(elements, list):
                    elements = []
                try:
                    body_text = (page.inner_text("body") or "").strip()
                except Exception:
                    body_text = ""

                step_http_errors = list(http_errors)
                http_errors.clear()

                offline_reason = _detect_service_offline(None, body_text, elements, step_http_errors)
                if offline_reason:
                    if abort_event is not None:
                        abort_event.set()
                    result["status"] = "failed"
                    result["env_offline"] = True
                    result["error"] = offline_reason
                    logs.append({"step": step, "event": "env_offline", "detail": offline_reason})
                    break

                cur_fingerprint = _compute_screen_fingerprint(body_text, elements)
                if last_fingerprint and cur_fingerprint == last_fingerprint and not last_action_was_wait:
                    unchanged_streak += 1
                else:
                    unchanged_streak = 0
                last_fingerprint = cur_fingerprint

                if unchanged_streak >= 3:
                    logs.append(
                        {
                            "step": step,
                            "event": "stuck_early_stop",
                            "detail": "连续 3 步页面状态无变化，触发防卡死早停",
                        }
                    )
                    break

                stuck_hint = (
                    "连续 2 步页面内容无任何变化！请立即换路径、关闭弹窗或用 action=\"finish\" 结束，切勿重复点击同一按钮。"
                    if unchanged_streak == 2
                    else ""
                )

                prompt = _worker_step_prompt(
                    mission,
                    step,
                    max_steps,
                    body_text,
                    elements,
                    step_http_errors,
                    shot_path,
                    stuck_hint=stuck_hint,
                )
                try:
                    raw = _invoke(
                        invoke_fn,
                        worker_agent,
                        prompt,
                        model=worker_model,
                        images=[shot_path] if shot_path else None,
                    )
                    act = _normalize_worker_action(raw)
                except Exception as exc:
                    logs.append({"step": step, "event": "worker_error", "detail": str(exc)[:300]})
                    break

                action_desc = act["action"]
                action_label_cn = ""
                if act["action"] in ("click", "fill", "select", "press") and act["target_index"] is not None:
                    action_desc = f"{act['action']} #{act['target_index']}"
                    if act["value"]:
                        action_desc += f" = {act['value'][:60]}"
                    cn_map = {"click": "点击", "fill": "填写", "select": "选择", "press": "按键"}
                    action_label_cn = cn_map.get(act["action"], act["action"])
                    if act["value"] and act["action"] in ("fill", "select"):
                        action_label_cn += f"：{act['value'][:16]}"

                # Annotate the saved repro screenshot with red focus boxes so humans can spot the bug/action immediately.
                if shot_path:
                    _capture_annotated_step_shot(
                        page,
                        shot_path,
                        highlight_texts=act.get("highlight_texts") or [],
                        target_index=act["target_index"] if act["action"] in ("click", "fill", "select", "press") else None,
                        is_bug=act["bug_suspected"],
                        action_label=action_label_cn,
                    )

                actual_parts = []
                if act["observation"]:
                    actual_parts.append(act["observation"])
                if step_http_errors:
                    actual_parts.append(
                        "HTTP 错误: "
                        + "; ".join(
                            f"{e['status']} {e['method']} {e['path']}"
                            + (f" ({e['content_type']}: {e['body'][:80]})" if e.get("body") else "")
                            for e in step_http_errors[:3]
                        )
                    )
                step_record = {
                    "step": len(repro_steps) + 1,
                    "action": action_desc,
                    "expected": str(mission.get("expected") or "符合原始业务需求，无异常"),
                    "actual": "；".join(actual_parts) or "已执行",
                    "screenshot": shot_path or None,
                }
                repro_steps.append(step_record)
                logs.append(
                    {
                        "step": step,
                        "thought": act["thought"][:300],
                        "action": act["action"],
                        "observation": act["observation"][:300],
                        "bug_suspected": act["bug_suspected"],
                    }
                )

                if act["bug_suspected"]:
                    detail = act["bug_detail"] or act["observation"] or "疑似业务异常"
                    findings.append(
                        {
                            "mission_id": mission_id,
                            "title": detail[:60],
                            "detail": detail,
                            "evidence": f"mission={mission_id} step={step} {json.dumps(step_http_errors[:3], ensure_ascii=False)}",
                            "repro": f"按任务「{title}」复现",
                            "repro_steps": [dict(s) for s in repro_steps],
                            "screenshot": shot_path or None,
                            "observed_at_step": step,
                        }
                    )

                if act["action"] in ("finish", "done", "stop"):
                    break

                last_action_was_wait = act["action"] == "wait"

                # Execute the selected action in Playwright.
                try:
                    if act["action"] == "goto" and act["value"]:
                        goto_resp = page.goto(act["value"], wait_until="networkidle", timeout=15000)
                        if goto_resp is not None and goto_resp.status in _OFFLINE_HTTP_STATUSES:
                            if abort_event is not None:
                                abort_event.set()
                            result["status"] = "failed"
                            result["env_offline"] = True
                            result["error"] = f"被测服务离线（跳转到 {act['value']} 返回 HTTP {goto_resp.status}），已中止执行"
                            break
                    elif act["action"] == "wait":
                        try:
                            wait_ms = int(act["value"] or "800")
                        except ValueError:
                            wait_ms = 800
                        page.wait_for_timeout(min(max(wait_ms, 100), 5000))
                    elif act["action"] == "press" and act["value"]:
                        if act["target_index"] is not None:
                            page.locator(
                                f"[data-audit-idx='{act['target_index']}']"
                            ).first.press(act["value"])
                        else:
                            page.keyboard.press(act["value"])
                    elif act["target_index"] is not None:
                        loc = page.locator(
                            f"[data-audit-idx='{act['target_index']}']"
                        ).first
                        if act["action"] == "click":
                            loc.click(timeout=5000)
                        elif act["action"] == "fill":
                            loc.fill(act["value"], timeout=5000)
                        elif act["action"] == "select":
                            loc.select_option(act["value"], timeout=5000)
                    page.wait_for_timeout(700)
                    _dismiss_banner(page)
                except Exception as exc:
                    logs.append({"step": step, "event": "action_error", "detail": str(exc)[:300]})
                    repro_steps[-1]["actual"] = (
                        (repro_steps[-1]["actual"] + "；" if repro_steps[-1]["actual"] else "")
                        + f"动作执行失败: {str(exc)[:160]}"
                    )

            try:
                browser.close()
            except Exception:
                pass
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = str(exc)[:500]

    result["steps_taken"] = steps_taken
    result["findings"] = findings
    result["repro_steps"] = repro_steps
    result["logs"] = logs
    return result


# ---------------------------------------------------------------------------
# Phase 3: Leader review
# ---------------------------------------------------------------------------
def _review_prompt(
    target: dict[str, Any],
    layer1_summary: dict[str, Any],
    mission_results: list[dict[str, Any]],
) -> str:
    compact_results = []
    for mr in mission_results:
        slim_findings = []
        for f in (mr.get("findings") or []):
            if not isinstance(f, dict):
                continue
            slim_findings.append(
                {
                    "mission_id": f.get("mission_id"),
                    "observed_at_step": f.get("observed_at_step"),
                    "title": str(f.get("title") or "")[:120],
                    "detail": str(f.get("detail") or "")[:400],
                    "evidence": str(f.get("evidence") or "")[:300],
                    "screenshot": f.get("screenshot"),
                }
            )
        slim_steps = []
        for st in (mr.get("repro_steps") or []):
            if not isinstance(st, dict):
                continue
            slim_steps.append(
                {
                    "step": st.get("step"),
                    "action": str(st.get("action") or "")[:120],
                    "actual": str(st.get("actual") or "")[:240],
                    "screenshot": st.get("screenshot"),
                }
            )
        err_logs = [
            lg for lg in (mr.get("logs") or [])
            if isinstance(lg, dict) and lg.get("event")
        ]
        compact_results.append(
            {
                "mission_id": mr.get("mission_id"),
                "title": mr.get("title"),
                "status": mr.get("status"),
                "steps_taken": mr.get("steps_taken"),
                "error": mr.get("error"),
                "findings": slim_findings,
                "steps": slim_steps,
                **({"events": err_logs} if err_logs else {}),
            }
        )
    safe_target = _sanitize_target_for_prompt(target)
    return f"""你是软件质量审计的 Leader（强模型），现在进行 Layer 2 终审定级。

请审查所有视觉 Worker 的任务卡轨迹、现场截图路径、HTTP 报错与疑似发现，完成：
1. 去重：同一根因/同一现象的发现合并为一条。
2. 剔除误报：证据不足、正常业务行为或与原始需求一致的，直接丢弃（不要输出）。
3. 为每条保留缺陷判定 severity（P0 恶性 / P1 严重 / P2 轻微）、dimension、root_cause、deduction（扣分）、完整可复现 repro_steps（包含截图路径，直接引用 steps 中的 screenshot 路径）。
4. dimension 只能是：core_flow、zero_basic_errors、no_critical_bugs、zero_invented_friction、no_overbuilding。
5. root_cause 只能是：model_impl、blueprint_compiler、scaffold_runtime、self_test_gap、unknown。
6. 重点识别：业务边界与算账自相矛盾、跨页对账不一致、需求减法与凭空卡点。
7. 必须结合 HTTP 日志中的 content_type 与 body 区分「应用业务权限/校验报错（如 JSON 错误响应）」与「网关/代理/基础设施返回的环境错误（如 HTML 403/502/503 或白屏离线）」——后者属于环境故障而非产品缺陷，必须剔除。

被测目标：
{_safe_json(safe_target, 4000)}

Layer 1 摘要：
{_safe_json(layer1_summary, 4000)}

Worker 任务轨迹与疑似发现：
{_safe_json(compact_results, 16000)}

只输出一个严格 JSON 对象（不要 Markdown fence），格式：
{{
  "findings": [
    {{
      "severity": "P1",
      "dimension": "core_flow",
      "title": "简短明确的问题标题",
      "detail": "问题详情与实际 vs 预期",
      "evidence": "证据或 HTTP 日志摘要",
      "repro": "一句话复现说明",
      "repro_steps": [
        {{"step": 1, "action": "操作步骤", "expected": "预期", "actual": "实际", "screenshot": "截图路径或 null"}}
      ],
      "root_cause": "model_impl",
      "deduction": 8
    }}
  ]
}}
如果没有确认的缺陷，输出 {{"findings": []}}。"""


def _normalize_finding(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("false_positive") or raw.get("is_false_positive") or raw.get("drop"):
        return None
    severity = str(raw.get("severity") or "P2").upper()
    if severity not in VALID_SEVERITIES:
        severity = "P2"
    dimension = str(raw.get("dimension") or "core_flow").strip()
    if dimension not in VALID_DIMENSIONS:
        dimension = "core_flow"
    root_cause = str(raw.get("root_cause") or "model_impl").strip()
    if root_cause not in VALID_ROOT_CAUSES:
        root_cause = "model_impl"
    title = str(raw.get("title") or "").strip()
    detail = str(raw.get("detail") or "").strip()
    if not title and not detail:
        return None
    if not title:
        title = detail[:60]
    deduction_raw = raw.get("deduction")
    try:
        deduction = int(deduction_raw)
    except (TypeError, ValueError):
        deduction = DEFAULT_DEDUCTION[severity]
    deduction = max(0, deduction)
    steps: list[dict[str, Any]] = []
    for i, st in enumerate(raw.get("repro_steps") or [], 1):
        if not isinstance(st, dict):
            continue
        steps.append(
            {
                "step": int(st.get("step") or i),
                "action": str(st.get("action") or ""),
                "expected": str(st.get("expected") or ""),
                "actual": str(st.get("actual") or ""),
                "screenshot": st.get("screenshot") or None,
            }
        )
    screenshot = raw.get("screenshot")
    if not screenshot and steps:
        for st in reversed(steps):
            if st.get("screenshot"):
                screenshot = st["screenshot"]
                break
    return {
        "severity": severity,
        "dimension": dimension,
        "title": title,
        "detail": detail or title,
        "evidence": str(raw.get("evidence") or ""),
        "repro": str(raw.get("repro") or ""),
        "repro_steps": steps,
        "root_cause": root_cause,
        "deduction": deduction,
        "screenshot": screenshot,
    }


def run_leader_review(
    target: dict[str, Any],
    layer1_summary: dict[str, Any],
    mission_results: list[dict[str, Any]],
    config: Any,
    *,
    invoke_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    leader_agent = str(_cfg(config, "leader_agent", "claude"))
    leader_model = str(_cfg(config, "leader_model", "") or "")
    prompt = _review_prompt(target, layer1_summary, mission_results)
    result = _invoke(invoke_fn, leader_agent, prompt, model=leader_model, timeout=360)
    raw_findings = result.get("findings") if isinstance(result, dict) else None
    if not isinstance(raw_findings, list):
        raw_findings = []
    findings: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for raw in raw_findings:
        normalized = _normalize_finding(raw)
        if not normalized:
            continue
        key = re.sub(r"\s+", "", normalized["title"]).lower()
        if key in seen_titles:
            continue
        seen_titles.add(key)
        findings.append(normalized)
    return findings


# ---------------------------------------------------------------------------
# Full local pipeline
# ---------------------------------------------------------------------------
def _emit_progress(progress_cb: Callable[..., Any] | None, event: dict[str, Any]) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(event)
    except TypeError:
        try:
            progress_cb(**event)
        except Exception:
            pass
    except Exception:
        pass


def execute_layer2_job_locally(
    job_payload: dict[str, Any],
    screens_dir: str | Path,
    *,
    progress_cb: Callable[..., Any] | None = None,
    invoke_fn: Callable[..., Any] | None = None,
    preflight_fn: Callable[..., Any] | None = None,
    worker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run preflight -> Leader plan -> parallel vision workers -> Leader review."""
    payload = job_payload or {}
    job = payload.get("job") if isinstance(payload.get("job"), dict) else payload
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    layer1_summary = (
        payload.get("layer1_summary")
        if isinstance(payload.get("layer1_summary"), dict)
        else {}
    )
    config = job.get("config") if isinstance(job, dict) else {}
    if not isinstance(config, dict):
        config = _config_dict(config)

    screens_path = Path(screens_dir)
    screens_path.mkdir(parents=True, exist_ok=True)
    logs: list[dict[str, Any]] = []

    # Phase 0: preflight reachability (must abort before any LLM call).
    _emit_progress(progress_cb, {"phase": "preflight", "log_entry": {"phase": "preflight", "message": "开始连通性预检"}})
    base_url = str(target.get("base_url") or "")
    gateway_cookie = str(target.get("gateway_cookie") or "")
    if preflight_fn is None:
        ok, msg = preflight_reachability(base_url, gateway_cookie)
    else:
        try:
            res = preflight_fn(base_url, gateway_cookie)
        except TypeError:
            res = preflight_fn(base_url)
        if isinstance(res, tuple) and len(res) >= 2:
            ok, msg = bool(res[0]), str(res[1])
        else:
            ok, msg = bool(res), ("预检通过" if res else "预检失败")
    logs.append({"phase": "preflight", "ok": ok, "message": msg})
    if not ok:
        error_msg = msg or "预检失败"
        _emit_progress(
            progress_cb,
            {
                "phase": "failed",
                "error": error_msg,
                "log_entry": {"phase": "preflight", "level": "error", "message": error_msg},
            },
        )
        return {
            "status": "failed",
            "phase": "failed",
            "error": error_msg,
            "findings": [],
            "missions": [],
            "mission_results": [],
            "logs": logs,
            "steps_taken": 0,
        }

    # Phase 1: Leader planning.
    _emit_progress(progress_cb, {"phase": "planning", "log_entry": {"phase": "planning", "message": "Leader 正在规划测试任务"}})
    try:
        missions = run_leader_plan(
            target, layer1_summary, config, invoke_fn=invoke_fn
        )
    except Exception as exc:
        error_msg = f"Leader 规划失败：{exc}"
        logs.append({"phase": "planning", "level": "error", "message": error_msg})
        _emit_progress(
            progress_cb,
            {"phase": "failed", "error": error_msg, "log_entry": {"phase": "planning", "level": "error", "message": error_msg}},
        )
        return {
            "status": "failed",
            "phase": "failed",
            "error": error_msg,
            "findings": [],
            "missions": [],
            "mission_results": [],
            "logs": logs,
            "steps_taken": 0,
        }

    mission_cards: list[dict[str, Any]] = [
        {**m, "status": "pending", "steps_taken": 0, "findings_count": 0, "error": ""}
        for m in missions
    ]
    logs.append({"phase": "planning", "message": f"Leader 生成 {len(mission_cards)} 张任务卡"})
    _emit_progress(
        progress_cb,
        {
            "phase": "executing",
            "missions": mission_cards,
            "log_entry": {"phase": "executing", "message": f"开始并发执行 {len(mission_cards)} 张任务卡"},
        },
    )

    # Phase 2: Parallel vision workers.
    concurrency = max(1, int(_cfg(config, "worker_concurrency", 3) or 3))
    mission_results: list[dict[str, Any]] = []
    abort_event = threading.Event()
    offline_error = ""

    def _run_one(index: int, mission: dict[str, Any]) -> dict[str, Any]:
        if abort_event.is_set():
            return {
                "mission_id": mission.get("mission_id", f"M{index + 1}"),
                "title": mission.get("title", ""),
                "status": "failed",
                "steps_taken": 0,
                "findings": [],
                "repro_steps": [],
                "logs": [],
                "error": "被测服务已离线，跳过该任务",
                "env_offline": True,
            }
        try:
            if worker_fn is not None:
                res = worker_fn(mission, target, config, screens_path)
            else:
                res = run_vision_worker_mission(
                    mission,
                    target,
                    config,
                    screens_path,
                    invoke_fn=invoke_fn,
                    abort_event=abort_event,
                )
            if not isinstance(res, dict):
                res = {
                    "mission_id": mission.get("mission_id"),
                    "status": "failed",
                    "error": "worker returned non-dict result",
                    "findings": [],
                    "steps_taken": 0,
                }
            res.setdefault("mission_id", mission.get("mission_id", f"M{index + 1}"))
            res.setdefault("title", mission.get("title", ""))
            res.setdefault("findings", [])
            res.setdefault("steps_taken", 0)
            res.setdefault("status", "done")
            res.setdefault("error", "")
            if res.get("env_offline"):
                abort_event.set()
            return res
        except Exception as exc:
            return {
                "mission_id": mission.get("mission_id", f"M{index + 1}"),
                "title": mission.get("title", ""),
                "status": "failed",
                "steps_taken": 0,
                "findings": [],
                "repro_steps": [],
                "logs": [],
                "error": str(exc)[:500],
            }

    if mission_cards:
        max_workers = max(1, min(concurrency, len(mission_cards)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {
                pool.submit(_run_one, idx, mission): idx
                for idx, mission in enumerate(mission_cards)
            }
            for fut in as_completed(future_map):
                idx = future_map[fut]
                card = mission_cards[idx]
                try:
                    res = fut.result()
                except CancelledError:
                    card["status"] = "failed"
                    card["error"] = "被测服务已离线，任务已取消"
                    continue
                mission_results.append(res)
                findings_count = len(res.get("findings") or [])
                card["status"] = "done" if res.get("status") == "done" else "failed"
                card["steps_taken"] = int(res.get("steps_taken") or 0)
                card["findings_count"] = findings_count
                card["error"] = str(res.get("error") or "")
                if res.get("env_offline"):
                    abort_event.set()
                    if not offline_error:
                        offline_error = card["error"] or "被测服务中途离线，已中止深度试跑"
                    for pending_fut in future_map:
                        if not pending_fut.done():
                            pending_fut.cancel()
                logs.append(
                    {
                        "phase": "executing",
                        "mission_id": card.get("mission_id"),
                        "status": card.get("status"),
                        "steps_taken": card.get("steps_taken"),
                        "findings_count": findings_count,
                    }
                )
                _emit_progress(
                    progress_cb,
                    {
                        "phase": "executing",
                        "missions": mission_cards,
                        "log_entry": {
                            "phase": "executing",
                            "mission_id": card.get("mission_id"),
                            "message": f"任务 {card.get('mission_id')} {card.get('status')}",
                        },
                    },
                )

    # Mid-run service outage: abort immediately without Leader review or polluting findings.
    if offline_error or abort_event.is_set():
        final_err = offline_error or "被测服务中途离线，已中止深度试跑"
        logs.append({"phase": "executing", "level": "error", "message": final_err})
        _emit_progress(
            progress_cb,
            {
                "phase": "failed",
                "missions": mission_cards,
                "error": final_err,
                "log_entry": {"phase": "failed", "level": "error", "message": final_err},
            },
        )
        return {
            "status": "failed",
            "phase": "failed",
            "env_offline": True,
            "error": final_err,
            "findings": [],
            "missions": mission_cards,
            "mission_results": mission_results,
            "logs": logs,
            "steps_taken": sum(int(m.get("steps_taken") or 0) for m in mission_cards),
        }

    # Phase 3: Leader review.
    _emit_progress(progress_cb, {"phase": "reviewing", "missions": mission_cards, "log_entry": {"phase": "reviewing", "message": "Leader 正在终审定级"}})
    try:
        findings = run_leader_review(
            target,
            layer1_summary,
            mission_results,
            config,
            invoke_fn=invoke_fn,
        )
    except Exception as exc:
        error_msg = f"Leader 终审失败：{exc}"
        logs.append({"phase": "reviewing", "level": "error", "message": error_msg})
        _emit_progress(
            progress_cb,
            {"phase": "failed", "missions": mission_cards, "error": error_msg, "log_entry": {"phase": "reviewing", "level": "error", "message": error_msg}},
        )
        return {
            "status": "failed",
            "phase": "failed",
            "error": error_msg,
            "findings": [],
            "missions": mission_cards,
            "mission_results": mission_results,
            "logs": logs,
            "steps_taken": sum(int(m.get("steps_taken") or 0) for m in mission_cards),
        }

    logs.append({"phase": "reviewing", "message": f"Leader 终审确认 {len(findings)} 项缺陷"})
    return {
        "status": "ok",
        "phase": "completed",
        "error": "",
        "findings": findings,
        "missions": mission_cards,
        "mission_results": mission_results,
        "logs": logs,
        "steps_taken": sum(int(m.get("steps_taken") or 0) for m in mission_cards),
    }
