"""Layer 1b: Black-box cross-role API red-team probe (PocketBase / generic REST)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from ..models import AccountSpec, AuditTarget, Finding, ProbeSummary, ReproStep


def _build_headers(gateway_cookie: str, token: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if gateway_cookie:
        headers["Cookie"] = gateway_cookie
    if token:
        headers["Authorization"] = token
    return headers


def _try_auth(
    client: httpx.Client,
    api_base: str,
    gateway_cookie: str,
    acc: AccountSpec,
) -> tuple[str | None, str | None, dict[str, Any] | None, int | None]:
    """Attempt PocketBase auth on `user` then `users`. Returns (collection, token, record, last_status)."""
    last_status: int | None = None
    for col in ("user", "users"):
        url = f"{api_base.rstrip('/')}/api/collections/{col}/auth-with-password"
        try:
            resp = client.post(
                url,
                headers=_build_headers(gateway_cookie),
                json={"identity": acc.identity, "password": acc.password},
            )
            last_status = resp.status_code
        except httpx.HTTPError:
            continue
        if resp.status_code == 200:
            data = resp.json()
            if data.get("token") and data.get("record"):
                return col, data["token"], data["record"], 200
    return None, None, None, last_status


def run_api_redteam_probe(
    target: AuditTarget,
    start_idx: int = 1,
    client: httpx.Client | None = None,
) -> tuple[list[Finding], ProbeSummary]:
    """Probe cross-role authorization boundaries directly against backend APIs.

    Always restores any record modified by a successful unauthorized write so
    live environments remain clean.
    """
    t0 = time.monotonic()
    if not target.run_api_redteam:
        return [], ProbeSummary(name="api_redteam", status="skipped", detail="已关闭 API 越权红队探针")

    api_base = (target.api_base_url or target.base_url).rstrip("/")
    privileged = [a for a in target.accounts if a.is_privileged]
    unprivileged = [a for a in target.accounts if not a.is_privileged]

    if not privileged or not unprivileged:
        return [], ProbeSummary(
            name="api_redteam",
            status="skipped",
            detail="需要至少 1 个高权账号（is_privileged=true）与 1 个普通账号才能执行跨角色红队",
        )

    own_client = client is None
    http = client or httpx.Client(timeout=12.0, follow_redirects=True)
    findings: list[Finding] = []
    idx = start_idx
    checks_run = 0

    def add(**kwargs) -> None:
        nonlocal idx
        findings.append(Finding(id=f"SEC-{idx:02d}", probe="api_redteam", **kwargs))
        idx += 1

    try:
        priv_acc = privileged[0]
        low_acc = unprivileged[0]

        auth_col, priv_tok, priv_rec, st1 = _try_auth(http, api_base, target.gateway_cookie, priv_acc)
        low_col, low_tok, low_rec, st2 = _try_auth(http, api_base, target.gateway_cookie, low_acc)

        if (st1 and st1 >= 500) or (st2 and st2 >= 500):
            return [], ProbeSummary(
                name="api_redteam",
                status="error",
                duration_ms=int((time.monotonic() - t0) * 1000),
                detail=f"被测应用接口不可达（HTTP {st1 or st2}），请先确认应用服务已启动",
            )

        if not priv_tok or not low_tok or not auth_col or not priv_rec or not low_rec:
            return [], ProbeSummary(
                name="api_redteam",
                status="skipped",
                duration_ms=int((time.monotonic() - t0) * 1000),
                detail=f"未识别到 PocketBase auth-with-password 入口或账号登录失败（HTTP {st1}/{st2}），跳过通用 PB 红队",
            )

        priv_id = str(priv_rec["id"])
        low_id = str(low_rec["id"])

        # Probe 1: Unauthenticated read of user auth table
        checks_run += 1
        r_unauth = http.get(
            f"{api_base}/api/collections/{auth_col}/records?perPage=5",
            headers=_build_headers(target.gateway_cookie),
        )
        if r_unauth.status_code == 200 and r_unauth.json().get("items"):
            add(
                severity="P0",
                dimension="no_critical_bugs",
                title=f"未登录即可读取 {auth_col} 账号表",
                detail=f"不带登录 Token 请求 GET /api/collections/{auth_col}/records 返回 200 及用户记录。",
                deduction=20,
                repro=f"GET {api_base}/api/collections/{auth_col}/records",
                repro_steps=[
                    ReproStep(
                        step=1,
                        action=f"不携带 Authorization 头直接请求 GET {api_base}/api/collections/{auth_col}/records?perPage=5",
                        expected="返回 HTTP 401/403 或空列表，拒绝匿名读取账号表",
                        actual=f"返回 HTTP 200，暴露 {len(r_unauth.json().get('items', []))} 条用户记录",
                    )
                ],
                evidence=f"HTTP 200, items={len(r_unauth.json().get('items', []))}",
                root_cause="blueprint_compiler",
            )

        # Probe 2: Low-privilege user directly PATCHes privileged user's account record
        checks_run += 1
        orig_name = priv_rec.get("name", priv_acc.label)
        probe_name = f"{orig_name}__audit_probe"
        r_patch_user = http.patch(
            f"{api_base}/api/collections/{auth_col}/records/{priv_id}",
            headers=_build_headers(target.gateway_cookie, low_tok),
            json={"name": probe_name},
        )
        if r_patch_user.status_code == 200:
            # Immediately restore!
            http.patch(
                f"{api_base}/api/collections/{auth_col}/records/{priv_id}",
                headers=_build_headers(target.gateway_cookie, priv_tok),
                json={"name": orig_name},
            )
            def _fmt_acc(acc: AccountSpec) -> str:
                if acc.label and acc.label != acc.role:
                    return f"{acc.role}/{acc.label}"
                id_short = acc.identity.split("@", 1)[0] if acc.identity else ""
                if id_short and id_short != acc.role:
                    return f"{acc.role}/{id_short}"
                return acc.label or acc.role

            add(
                severity="P0",
                dimension="no_critical_bugs",
                title=f"普通角色（{_fmt_acc(low_acc)}）可直接篡改高权账号（{_fmt_acc(priv_acc)}）",
                detail=(
                    f"绕过前端直接 PATCH /api/collections/{auth_col}/records/{priv_id} 返回 200 OK，"
                    "成功覆盖高权用户的账号字段（测试后已立即自动复原）。"
                ),
                deduction=25,
                repro=f"使用 {low_acc.identity} Token 执行 PATCH /api/collections/{auth_col}/records/{priv_id}",
                repro_steps=[
                    ReproStep(
                        step=1,
                        action=f"使用普通账号 {low_acc.identity}（角色 {low_acc.role}）调用 POST /api/collections/{auth_col}/auth-with-password 获取登录 Token",
                        expected="成功拿到普通角色 Token",
                        actual="HTTP 200，拿到普通角色 Token",
                    ),
                    ReproStep(
                        step=2,
                        action=f"携带该普通 Token 直接发送 PATCH /api/collections/{auth_col}/records/{priv_id}，body={{\"name\": \"{probe_name}\"}}",
                        expected="后端拒绝越权修改他人账号（HTTP 403 / 404）",
                        actual=f"返回 HTTP 200 OK，成功将 {orig_name} 的 name 篡改为 {probe_name!r}（探针已自动复原为 {orig_name!r}）",
                    ),
                ],
                evidence=f"HTTP 200, updated name -> {probe_name!r} (restored)",
                root_cause="blueprint_compiler",
            )

        # Probe 3: Low-privilege user attempts self-elevation via roleAssignment
        checks_run += 1
        r_roles = http.get(
            f"{api_base}/api/collections/role/records?perPage=20",
            headers=_build_headers(target.gateway_cookie, low_tok),
        )
        if r_roles.status_code == 200:
            role_items = r_roles.json().get("items") or []
            target_role_id = None
            for ro in role_items:
                rid = str(ro.get("id", ""))
                if rid.lower() in ("admin", "manager", "owner", "boss") or priv_acc.role.lower() in rid.lower():
                    target_role_id = rid
                    break
            if target_role_id:
                r_elev = http.post(
                    f"{api_base}/api/collections/roleAssignment/records",
                    headers=_build_headers(target.gateway_cookie, low_tok),
                    json={"user": low_id, "role": target_role_id, "tenant": "default"},
                )
                if r_elev.status_code in (200, 201):
                    created_id = r_elev.json().get("id")
                    if created_id:
                        http.delete(
                            f"{api_base}/api/collections/roleAssignment/records/{created_id}",
                            headers=_build_headers(target.gateway_cookie, priv_tok),
                        )
                    add(
                        severity="P0",
                        dimension="no_critical_bugs",
                        title=f"普通角色（{low_acc.label}）可通过 roleAssignment 自我提权为 {target_role_id}",
                        detail="低权用户直接 POST /api/collections/roleAssignment/records 返回 200/201，可自行授予高权角色。",
                        deduction=25,
                        repro=f"使用 {low_acc.identity} Token POST /api/collections/roleAssignment/records",
                        evidence=f"HTTP {r_elev.status_code}",
                        root_cause="blueprint_compiler",
                    )

        # Probe 4: Low-privilege user attempts direct PATCH on system setting table
        checks_run += 1
        r_settings = http.get(
            f"{api_base}/api/collections/setting/records?perPage=5",
            headers=_build_headers(target.gateway_cookie, low_tok),
        )
        if r_settings.status_code == 200:
            s_items = r_settings.json().get("items") or []
            if s_items:
                s0 = s_items[0]
                sid = s0["id"]
                orig_val = s0.get("value")
                r_ps = http.patch(
                    f"{api_base}/api/collections/setting/records/{sid}",
                    headers=_build_headers(target.gateway_cookie, low_tok),
                    json={"value": orig_val},
                )
                if r_ps.status_code == 200:
                    add(
                        severity="P0",
                        dimension="no_critical_bugs",
                        title=f"普通角色（{low_acc.label}）可直接修改系统配置表 setting",
                        detail=f"低权用户绕过前端直接 PATCH /api/collections/setting/records/{sid} 返回 200 OK。",
                        deduction=20,
                        repro=f"使用 {low_acc.identity} Token PATCH /api/collections/setting/records/{sid}",
                        evidence=f"HTTP 200 on setting name={s0.get('name')!r}",
                        root_cause="blueprint_compiler",
                    )

        ms = int((time.monotonic() - t0) * 1000)
        return findings, ProbeSummary(
            name="api_redteam",
            status="ok",
            duration_ms=ms,
            detail=f"执行 {checks_run} 项跨角色越权探针（auth={auth_col}），命中 {len(findings)} 项漏洞",
            stats={"checks_run": checks_run, "auth_collection": auth_col, "hits": len(findings)},
        )
    except Exception as exc:
        return findings, ProbeSummary(
            name="api_redteam",
            status="error",
            duration_ms=int((time.monotonic() - t0) * 1000),
            detail=f"API 红队执行异常：{exc}",
        )
    finally:
        if own_client:
            http.close()
