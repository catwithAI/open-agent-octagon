"""Resolve a Blade Agent chat link into a complete AuditTarget without SSH access."""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx
from pydantic import BaseModel, Field

from ..models import AccountSpec, AuditTarget, TokenUsage

# ---------------------------------------------------------------------------
# Public result / auth models
# ---------------------------------------------------------------------------


class ResolveResult(BaseModel):
    target: AuditTarget
    host: str
    session_id: str
    candidate_urls: list[str] = Field(default_factory=list)
    snapshot_file_count: int = 0
    steps: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@dataclass
class NormalizedAuth:
    """HTTP headers for BA REST APIs plus a gateway cookie for preview domains."""

    headers: dict[str, str]
    gateway_cookie: str
    token: str = ""

    def __iter__(self):
        # Allows ``headers, gateway_cookie = normalize_auth(raw)`` style unpacking.
        yield self.headers
        yield self.gateway_cookie


# ---------------------------------------------------------------------------
# URL & auth parsing
# ---------------------------------------------------------------------------

_CHAT_PATH_RE = re.compile(r"^(?:/p/[^/]+)?/chat/([^/]+)$")
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._~%-]+$")


def parse_chat_url(chat_url: str) -> tuple[str, str]:
    """Parse ``https://<host>/p/<pid>/chat/<sid>`` or ``.../chat/<sid>``.

    Returns ``(origin, session_id)`` and raises ``ValueError`` on invalid input.
    """
    if not isinstance(chat_url, str) or not chat_url.strip():
        raise ValueError("chat_url is required")
    raw = chat_url.strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"invalid chat url: {chat_url!r}")
    path = parsed.path.rstrip("/")
    match = _CHAT_PATH_RE.match(path)
    if not match:
        raise ValueError(
            "chat url must look like https://<host>/p/<pid>/chat/<session_id> "
            "or https://<host>/chat/<session_id>"
        )
    session_id = unquote(match.group(1)).strip()
    if not session_id or not _SAFE_SESSION_ID_RE.match(session_id):
        raise ValueError(f"invalid session_id in chat url: {chat_url!r}")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin, session_id


# Alias with a more descriptive name for callers/tests.
parse_blade_chat_url = parse_chat_url


def normalize_auth(auth: str) -> NormalizedAuth:
    """Normalize Cookie / raw JWT / Bearer token input into REST headers + cookie."""
    raw = (auth or "").strip()
    if not raw:
        return NormalizedAuth(headers={}, gateway_cookie="", token="")

    if raw.lower().startswith("authorization:"):
        raw = raw.split(":", 1)[1].strip()
    if raw.lower().startswith("cookie:"):
        raw = raw.split(":", 1)[1].strip()

    token = ""
    if raw.lower().startswith("bearer "):
        token = raw[7:].strip()
    elif "blade_token" in raw.lower():
        for part in raw.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            if name.strip() == "blade_token":
                token = value.strip()
                break
        if not token:
            raise ValueError("Cookie 中未找到 blade_token")
    elif ";" in raw and "=" in raw:
        raise ValueError("Cookie 中未找到 blade_token")
    elif raw.startswith("eyJ"):
        token = raw
    else:
        # Accept either an opaque token or a single blade_token=... cookie pair.
        if "=" in raw and not raw.startswith("eyJ"):
            name, value = raw.split("=", 1)
            if name.strip() == "blade_token":
                token = value.strip()
            elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name.strip()):
                token = value.strip()
            else:
                token = raw
        else:
            token = raw

    token = token.strip().strip('"').strip("'")
    if not token or any(ch.isspace() for ch in token):
        raise ValueError("无法识别的鉴权输入，请提供 Cookie / blade_token / Bearer token")

    gateway_cookie = f"blade_token={token}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Cookie": gateway_cookie,
    }
    return NormalizedAuth(headers=headers, gateway_cookie=gateway_cookie, token=token)


# ---------------------------------------------------------------------------
# Account extraction
# ---------------------------------------------------------------------------

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PASSWORD_TOKEN = r"[A-Za-z0-9!@#$%^&*()_+\-=\[\]{};:,.?/@~]{3,64}"
PASSWORD_TOKEN_RE = re.compile(PASSWORD_TOKEN)
PRIVILEGED_RE = re.compile(
    r"manager|admin|owner|boss|director|superuser|root|店长|主管|管理员|老板|负责人|总经理",
    re.IGNORECASE,
)
ROLE_WORD_RE = re.compile(
    r"(?:\b(?:manager|admin|owner|boss|director|clerk|staff|sales|user|guest|member|operator|cashier|employee)\b"
    r"|店长|主管|管理员|老板|店员|员工|销售|收银员|操作员|财务|客服|普通用户|用户)",
    re.IGNORECASE,
)

_UNIFIED_PW_RES = [
    re.compile(
        r"(?:统一|共用|共享|通用|相同|默认)\s*(?:测试)?(?:密码|口令|password)\s*[:：=为是]?\s*"
        + rf"([`'\"]?)({PASSWORD_TOKEN})\1",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:所有|全部)(?:测试)?(?:账号|用户|角色)?(?:的)?\s*(?:密码|口令|password)"
        r"\s*(?:均|都)?(?:为|是|相同|一致|统一|[:：=])\s*"
        + rf"([`'\"]?)({PASSWORD_TOKEN})\1",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:密码|口令|password)\s*(?:统一|均|都|全部)\s*(?:为|是|[:：=])?\s*"
        + rf"([`'\"]?)({PASSWORD_TOKEN})\1",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:DEFAULT_PASSWORD|TEST_PASSWORD|COMMON_PASSWORD|SHARED_PASSWORD)\b\s*[:=]\s*"
        + rf"([`'\"]?)({PASSWORD_TOKEN})\1",
        re.IGNORECASE,
    ),
]


def _extract_unified_password(text: str) -> str:
    for pat in _UNIFIED_PW_RES:
        m = pat.search(text or "")
        if m:
            return _clean_password(m.group(2))
    return ""


def _clean_cell(value: str) -> str:
    s = (value or "").strip()
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = s.strip(" \t\"'“”‘’")
    s = re.sub(r"^[·•\-–—]+", "", s).strip()
    return s


def _clean_password(value: str) -> str:
    s = _clean_cell(value)
    if not s:
        return ""
    # If the cell has trailing notes (e.g. "Abc@123（统一密码）"), take the password token.
    m = PASSWORD_TOKEN_RE.search(s)
    return m.group(0) if m else ""


def _clean_identity(value: str) -> str:
    s = _clean_cell(value)
    if not s:
        return ""
    m = EMAIL_RE.search(s)
    if m:
        return m.group(0)
    # Explicit "账号：xxx" style cell or plain username.
    m = re.search(r"([A-Za-z0-9._\-]{2,64})", s)
    return m.group(1) if m else ""


def _is_separator_row(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.fullmatch(r":?-{1,}:?", c.strip()) for c in cells if c.strip() != "") and any(
        c.strip() for c in cells
    )


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _find_col(header: list[str], keywords: list[str], exclude: set[int] | None = None) -> int | None:
    excluded = exclude or set()
    lower = [c.lower() for c in header]
    for kw in keywords:
        k = kw.lower()
        for idx, cell in enumerate(lower):
            if idx in excluded:
                continue
            if k in cell:
                return idx
    return None


def _make_accounts(
    existing: list[AccountSpec],
    *,
    identity: str,
    password: str,
    role: str = "",
    label: str = "",
) -> None:
    identity = (identity or "").strip()
    password = (password or "").strip()
    if not identity or not password:
        return
    if identity.lower() in {"account", "username", "email", "账号", "邮箱", "用户名", "identity"}:
        return
    if password.lower() in {"password", "pwd", "密码", "口令"}:
        return
    # Avoid matching obvious placeholder text.
    if identity.lower() in {"example", "example.com"} or identity in {"...", "…"}:
        return
    role = (role or "").strip() or "user"
    label = (label or "").strip() or role
    is_priv = bool(PRIVILEGED_RE.search(f"{role} {label}"))
    for idx, acc in enumerate(existing):
        if acc.identity.lower() == identity.lower():
            if not acc.password and password:
                existing[idx] = acc.model_copy(update={"password": password})
            if role.lower() not in {"", "user"} and acc.role.lower() in {"", "user"}:
                existing[idx] = existing[idx].model_copy(
                    update={
                        "role": role,
                        "is_privileged": acc.is_privileged
                        or bool(PRIVILEGED_RE.search(f"{role} {label}")),
                    }
                )
            return
    existing.append(
        AccountSpec(
            label=label,
            role=role,
            identity=identity,
            password=password,
            is_privileged=is_priv,
        )
    )


def _infer_role_label(segment: str, identity: str, password: str = "") -> tuple[str, str]:
    source = segment
    if identity:
        source = source.replace(identity, " ")
    if password:
        source = source.replace(password, " ")

    role = ""
    label = ""
    m = re.search(
        r"(?:角色|role|身份|权限|职位)\s*[:：=]?\s*([^\s，,；;|/（）()]+)",
        source,
        re.IGNORECASE,
    )
    if m:
        role = _clean_cell(m.group(1))
    m = re.search(
        r"(?:姓名|名称|label|备注|昵称)\s*[:：=]?\s*([^\s，,；;|/（）()]+)",
        source,
        re.IGNORECASE,
    )
    if m:
        label = _clean_cell(m.group(1))

    if not role:
        rm = ROLE_WORD_RE.search(source)
        if rm:
            role = rm.group(0)

    # Parenthetical labels such as "店长（老陈）".
    for pm in re.finditer(r"[（(]([^()（）]{1,12})[)）]", source):
        p = _clean_cell(pm.group(1))
        if not p or p in {"高权", "管理员", "统一密码", "密码", "测试账号"}:
            continue
        if ROLE_WORD_RE.fullmatch(p) or PRIVILEGED_RE.fullmatch(p):
            if not role:
                role = p
            continue
        if not label:
            label = p
            break

    # Prefix before the first colon is usually a label or role description.
    if not label:
        prefix = re.split(r"[:：]", segment, maxsplit=1)[0].strip()
        if prefix and not EMAIL_RE.search(prefix):
            candidate = ROLE_WORD_RE.sub("", prefix)
            candidate = re.sub(r"[（(]\s*[)）]", "", candidate)
            candidate = re.sub(
                r"(?:测试)?(?:账号|邮箱|用户名|密码|口令|role|label|account|user|password)",
                "",
                candidate,
                flags=re.IGNORECASE,
            )
            candidate = _clean_cell(candidate)
            candidate = candidate.strip(" ·:：-—|/[]【】{}()（）\"'")
            if (
                1 <= len(candidate) <= 20
                and re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff _.-]+", candidate)
                and not any(
                    kw in candidate.lower()
                    for kw in ("email", "password", "role", "const", "return", "function", "pwd")
                )
            ):
                label = candidate

    if not role:
        role = "user"
    if not label:
        label = role
    return role, label


def _extract_identity_and_password_from_cell(cell: str) -> tuple[str, str, str]:
    """Parse a table cell that may combine identity and password (e.g. ``user@a.com / pass123（张阿姨）``).

    Returns ``(identity, password, note_label)``.
    """
    raw = _clean_cell(cell)
    if not raw:
        return "", "", ""

    note_label = ""
    for pm in re.finditer(r"[（(]([^()（）]{1,16})[)）]", raw):
        candidate = _clean_cell(pm.group(1))
        if candidate and candidate not in {
            "高权",
            "管理员",
            "统一密码",
            "默认密码",
            "密码",
            "测试账号",
            "默认",
            "必填",
            "可选",
        }:
            note_label = candidate
            break

    # Strip parenthetical notes when splitting identity/password so notes never pollute password tokens.
    stripped_notes = re.sub(r"[（(][^()（）]{1,32}[)）]", " ", raw).strip()

    # Pattern 1: explicit keyword form in a single cell ("账号: foo 密码: bar").
    kw_id = re.search(
        r"(?:账号|邮箱|用户名|账户|登录名|email|username|account|identity)\s*[:：=]\s*"
        r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|[A-Za-z0-9._\-]{2,64})",
        stripped_notes,
        re.IGNORECASE,
    )
    kw_pw = re.search(
        rf"(?:密码|口令|password|pwd)\s*[:：=]\s*({PASSWORD_TOKEN})",
        stripped_notes,
        re.IGNORECASE,
    )
    if kw_id and kw_pw:
        return kw_id.group(1).strip(), kw_pw.group(1).strip(), note_label

    # Pattern 2: delimiter form ("`admin@yizhan.local` / `admin123`" or "admin/admin123").
    parts = re.split(r"\s*[/｜]\s*|\s+[—–-]\s+", stripped_notes, maxsplit=1)
    if len(parts) == 2:
        left_id = _clean_identity(parts[0])
        right_pw = _clean_password(parts[1])
        if left_id and right_pw:
            return left_id, right_pw, note_label

    return _clean_identity(stripped_notes), "", note_label


def _parse_markdown_tables(text: str, existing: list[AccountSpec], unified_pw: str) -> None:
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if "|" not in lines[i] or lines[i].count("|") < 2:
            i += 1
            continue
        block: list[str] = []
        while i < len(lines) and "|" in lines[i] and lines[i].count("|") >= 2:
            block.append(lines[i])
            i += 1
        if len(block) < 2:
            continue
        rows = [_split_table_row(line) for line in block]
        header_idx = None
        for idx, cells in enumerate(rows):
            if _is_separator_row(cells):
                continue
            header_idx = idx
            break
        if header_idx is None:
            continue
        header = rows[header_idx]
        role_idx = _find_col(header, ["角色", "role", "身份", "职位", "权限", "岗位", "类型"])
        label_idx = _find_col(
            header,
            ["姓名", "label", "名称", "name", "备注", "说明", "昵称", "名字", "谁", "人员", "成员", "who"],
            exclude={role_idx} if role_idx is not None else None,
        )
        identity_idx = _find_col(
            header,
            ["账号", "邮箱", "email", "username", "用户名", "账户", "登录名", "手机", "account", "identity"],
            exclude={i for i in (role_idx, label_idx) if i is not None},
        )
        # If only the generic "用户" column exists, use it as identity fallback.
        if identity_idx is None:
            identity_idx = _find_col(header, ["用户", "user"])
        if identity_idx is None:
            continue
        # Look for a dedicated password column first; combined "账号 / 密码" cells are split below.
        password_idx = _find_col(
            header,
            ["密码", "password", "口令", "pwd", "pass"],
            exclude={identity_idx},
        )

        for cells in rows[header_idx + 1 :]:
            if _is_separator_row(cells):
                continue
            if len(cells) <= identity_idx:
                continue
            identity, cell_pw, cell_note = _extract_identity_and_password_from_cell(
                cells[identity_idx]
            )
            if not identity:
                continue
            password = ""
            if password_idx is not None and password_idx < len(cells):
                password = _clean_password(cells[password_idx])
            if not password and cell_pw:
                password = cell_pw
            if not password:
                password = unified_pw
            if not password:
                continue
            role = ""
            label = ""
            if role_idx is not None and role_idx < len(cells):
                role = _clean_cell(cells[role_idx])
            if label_idx is not None and label_idx < len(cells):
                label = _clean_cell(cells[label_idx])
            if not label and cell_note:
                label = cell_note
            if not role and not label:
                role, label = _infer_role_label(" | ".join(cells), identity, password)
            elif not label:
                inferred_role, inferred_label = _infer_role_label(role, identity, password)
                if inferred_role != "user" and inferred_label != inferred_role:
                    role, label = inferred_role, inferred_label
                else:
                    label = role
            elif not role:
                inferred_role, inferred_label = _infer_role_label(label, identity, password)
                role = inferred_role
                if inferred_label and inferred_label != inferred_role:
                    label = inferred_label
            _make_accounts(
                existing,
                identity=identity,
                password=password,
                role=role,
                label=label,
            )


def _parse_line_accounts(line: str, existing: list[AccountSpec], unified_pw: str) -> None:
    stripped = line.strip()
    if not stripped or "|" in stripped:
        return
    stripped = re.sub(r"^\s*(?:[-*•+]|\d+[.)、])\s*", "", stripped)
    if not stripped:
        return

    # Handle multiple accounts on one bullet separated by semicolons.
    segments = [stripped]
    if len(EMAIL_RE.findall(stripped)) > 1:
        parts = [p.strip() for p in re.split(r"[；;]", stripped) if p.strip()]
        if len(parts) > 1:
            segments = parts

    for seg in segments:
        identity = ""
        m = re.search(
            r"(?:账号|邮箱|用户名|账户|登录名|email|username|account|identity)\s*[:：=]?\s*[`'\"]?"
            r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|[A-Za-z0-9._\-]{2,64})",
            seg,
            re.IGNORECASE,
        )
        if m:
            identity = m.group(1)
        else:
            em = EMAIL_RE.search(seg)
            if em:
                identity = em.group(0)
        if not identity:
            continue

        password = ""
        pm = re.search(
            r"(?:密码|口令|password|pwd)\s*[:：=]?\s*[`'\"]?([A-Za-z0-9!@#$%^&*()_+\-=\[\]{};:,.?/@~]{3,64})",
            seg,
            re.IGNORECASE,
        )
        if pm:
            password = pm.group(1)
        else:
            # Style: "admin@shop.local / Pass@123"
            sm = re.search(
                re.escape(identity)
                + rf"\s*(?:[/|｜]|—|–|-)\s*[`'\"]?({PASSWORD_TOKEN})",
                seg,
            )
            if sm:
                password = sm.group(1)
        if not password:
            password = unified_pw
        if not password:
            continue

        role, label = _infer_role_label(seg, identity, password)
        _make_accounts(
            existing,
            identity=identity,
            password=password,
            role=role,
            label=label,
        )


def extract_accounts_from_text(text: str) -> list[AccountSpec]:
    """Extract multi-role test accounts from Markdown tables, bullets, or prose."""
    accounts: list[AccountSpec] = []
    if not text:
        return accounts
    unified_pw = _extract_unified_password(text)

    _parse_markdown_tables(text, accounts, unified_pw)
    for line in text.splitlines():
        _parse_line_accounts(line, accounts, unified_pw)

    # Generic fallback: email ... 密码：xxx on the same paragraph/line.
    for m in re.finditer(
        rf"({EMAIL_RE.pattern})[^\n]{{0,100}}?(?:密码|口令|password|pwd)\s*[:：=]?\s*[`'\"]?({PASSWORD_TOKEN})",
        text,
        re.IGNORECASE,
    ):
        identity = m.group(1)
        password = m.group(2)
        line_start = text.rfind("\n", 0, m.start()) + 1
        line_end = text.find("\n", m.end())
        if line_end == -1:
            line_end = len(text)
        role, label = _infer_role_label(text[line_start:line_end], identity, password)
        _make_accounts(
            accounts,
            identity=identity,
            password=password,
            role=role,
            label=label,
        )

    return accounts


def _unwrap_ba_log_message(msg: Any) -> tuple[bool, Any]:
    """Unwrap BA persisted log entries (``{kind: 'message', message: {...}}``).

    Returns ``(should_keep, payload)``. Non-message log events (``context``,
    ``turn_timing``, ``plan_update``, ``tool_ui``, etc.) and subagent-notify
    synthetic user prompts are filtered out.
    """
    if not isinstance(msg, dict):
        return True, msg
    if "kind" in msg:
        if msg.get("kind") != "message":
            return False, None
        inner = msg.get("message")
        if not isinstance(inner, dict):
            return False, None
        req_id = str(inner.get("client_request_id") or "")
        if req_id.startswith("subagent-notify:"):
            return False, None
        return True, inner
    return True, msg


def _message_role(msg: Any) -> str:
    keep, payload = _unwrap_ba_log_message(msg)
    if not keep or not isinstance(payload, dict):
        return ""
    for key in ("role", "sender", "author", "type", "from", "speaker"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
        if isinstance(val, dict):
            inner = val.get("role") or val.get("type") or val.get("name")
            if isinstance(inner, str) and inner.strip():
                return inner.strip().lower()
    return ""


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [_extract_message_text(p) for p in content]
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        block_type = str(content.get("type") or "").lower()
        if block_type in {"tool_call", "tool_use", "tool_result", "thinking", "reasoning"}:
            return ""
        for key in ("content", "text", "message", "body", "value", "output", "_blocks"):
            if key in content and content[key] not in (None, "", []):
                text = _extract_message_text(content[key])
                if text:
                    return text
        return ""
    return ""


def _message_text(msg: Any) -> str:
    keep, payload = _unwrap_ba_log_message(msg)
    if not keep:
        return ""
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, dict):
        return ""
    for key in ("content", "_blocks", "text", "message", "body"):
        if key in payload and payload[key] not in (None, "", []):
            text = _extract_message_text(payload[key])
            if text:
                return text
    return ""


def _is_user_role(role: str) -> bool:
    return any(k in role for k in ("user", "human", "用户", "customer")) and "assistant" not in role


def _is_assistant_role(role: str) -> bool:
    return any(k in role for k in ("assistant", "ai", "bot", "model", "agent", "blade", "助手"))


def _role_from_message_list(messages: list[Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for msg in messages:
        keep, payload = _unwrap_ba_log_message(msg)
        if not keep:
            continue
        role = _message_role(payload)
        text = _message_text(payload)
        if not text:
            continue
        if not role and isinstance(payload, dict):
            if payload.get("is_user") is True:
                role = "user"
            elif payload.get("is_assistant") is True:
                role = "assistant"
        out.append((role, text))
    return out


def _extract_artifact_label_from_messages(messages: list[Any]) -> str:
    """Extract the latest delivery link label from BA ``post_chat_followup`` entries."""
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("kind") != "post_chat_followup":
            continue
        data = msg.get("data")
        if not isinstance(data, dict):
            continue
        artifacts = data.get("final_artifacts")
        if not isinstance(artifacts, list):
            continue
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            if item.get("kind") == "link":
                label = str(item.get("label") or "").strip()
                if label and len(label) <= 60:
                    return label
    return ""


def extract_accounts_from_messages(messages: list[Any], *, max_assistant_messages: int = 24) -> list[AccountSpec]:
    """Extract accounts from assistant messages, prioritizing the latest delivery notes."""
    pairs = _role_from_message_list(messages)
    assistant_texts = [text for role, text in pairs if _is_assistant_role(role) and text.strip()]
    if not assistant_texts:
        # Some BA endpoints omit roles; scan the latest messages as a graceful fallback.
        assistant_texts = [text for _, text in pairs[-4:] if text.strip()]
    recent = assistant_texts[-max_assistant_messages:]
    accounts: list[AccountSpec] = []
    # Scan newest delivery messages first so the latest password/roles win.
    for text in reversed(recent):
        for acc in extract_accounts_from_text(text):
            _make_accounts(
                accounts,
                identity=acc.identity,
                password=acc.password,
                role=acc.role,
                label=acc.label,
            )
    return accounts


def extract_accounts_from_source(text: str, filename: str = "") -> list[AccountSpec]:
    """Fallback account extraction from Login/seed/README source files."""
    accounts: list[AccountSpec] = []
    if not text:
        return accounts
    unified_pw = _extract_unified_password(text)

    # First reuse normal markdown/text parsing for README/Login comments.
    for acc in extract_accounts_from_text(text):
        _make_accounts(
            accounts,
            identity=acc.identity,
            password=acc.password,
            role=acc.role,
            label=acc.label,
        )

    # JS/TS/Python-style object literals: { email: 'a@b.c', password: '123456', role: '店长' }
    pair_patterns = [
        re.compile(
            r"""(?:email|identity|username|account|账号|邮箱)\s*[:=]\s*['"`]([^'"`\s]+)['"`]"""
            r"""[^{}]{0,220}?(?:password|pwd|密码)\s*[:=]\s*['"`]([^'"`\s]+)['"`]""",
            re.IGNORECASE,
        ),
        re.compile(
            r"""(?:password|pwd|密码)\s*[:=]\s*['"`]([^'"`\s]+)['"`]"""
            r"""[^{}]{0,220}?(?:email|identity|username|account|账号|邮箱)\s*[:=]\s*['"`]([^'"`\s]+)['"`]""",
            re.IGNORECASE,
        ),
    ]
    for idx, pat in enumerate(pair_patterns):
        for m in pat.finditer(text):
            if idx == 0:
                identity, password = m.group(1), m.group(2)
            else:
                password, identity = m.group(1), m.group(2)
            if not EMAIL_RE.fullmatch(identity) and "@" in identity and not _clean_identity(identity):
                continue
            if len(password) < 3:
                continue
            obj_start = text.rfind("{", 0, m.start())
            if obj_start == -1 or m.start() - obj_start > 200:
                obj_start = max(0, m.start() - 24)
            obj_end = text.find("}", m.end())
            if obj_end == -1 or obj_end - m.end() > 220:
                obj_end = min(len(text), m.end() + 220)
            window = text[obj_start : obj_end + 1]
            role_m = re.search(
                r"""(?:role|label|name|角色|身份)\s*[:=]\s*['"`]([^'"`]{1,24})['"`]""",
                window,
                re.IGNORECASE,
            )
            role = _clean_cell(role_m.group(1)) if role_m else ""
            label = ""
            if not role:
                rm = ROLE_WORD_RE.search(window.replace(identity, " "))
                if rm:
                    role = rm.group(0)
            if not role:
                role = "user"
            if not label:
                label = role
            _make_accounts(
                accounts,
                identity=identity,
                password=password,
                role=role,
                label=label,
            )

    if unified_pw:
        # Pair unified password with explicit account identities found in source strings.
        for m in re.finditer(
            r"""(?:email|identity|username|account|账号|邮箱)\s*[:=]\s*['"`]([^'"`\s]+)['"`]""",
            text,
            re.IGNORECASE,
        ):
            identity = m.group(1)
            if not (EMAIL_RE.search(identity) or re.fullmatch(r"[A-Za-z0-9._\-]{2,64}", identity)):
                continue
            obj_start = text.rfind("{", 0, m.start())
            if obj_start == -1 or m.start() - obj_start > 200:
                obj_start = max(0, m.start() - 24)
            obj_end = text.find("}", m.end())
            if obj_end == -1 or obj_end - m.end() > 220:
                obj_end = min(len(text), m.end() + 220)
            window = text[obj_start : obj_end + 1]
            role_m = re.search(
                r"""(?:role|label|name|角色|身份)\s*[:=]\s*['"`]([^'"`]{1,24})['"`]""",
                window,
                re.IGNORECASE,
            )
            role = _clean_cell(role_m.group(1)) if role_m else ""
            if not role:
                rm = ROLE_WORD_RE.search(window.replace(identity, " "))
                role = rm.group(0) if rm else "user"
            _make_accounts(
                accounts,
                identity=identity,
                password=unified_pw,
                role=role,
                label=role,
            )
    return accounts


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------


def _unwrap_dict(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        for key in ("data", "session", "result", "item"):
            inner = data.get(key)
            if isinstance(inner, dict):
                return inner
        return data
    return {}


def _pick_str(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = data.get(key)
        if isinstance(val, (str, int, float)) and str(val).strip():
            return str(val).strip()
        if isinstance(val, dict):
            for inner_key in ("name", "id", "title", "code"):
                inner = val.get(inner_key)
                if isinstance(inner, (str, int, float)) and str(inner).strip():
                    return str(inner).strip()
    return ""


def _extract_messages(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("messages", "history", "items", "records", "entries", "conversation"):
            val = data.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                nested = _extract_messages(val)
                if nested:
                    return nested
        if "data" in data:
            return _extract_messages(data["data"])
    return []


def _extract_ports(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("ports", "items", "list"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        for key in ("data", "result"):
            if key in data:
                nested = _extract_ports(data[key])
                if nested:
                    return nested
        if any(k in data for k in ("port", "preview_url", "access_url", "url")):
            return [data]
    return []


def _port_number(item: dict[str, Any], url: str = "") -> int | None:
    val = item.get("port")
    try:
        if val is not None and str(val).strip():
            return int(str(val).strip())
    except (TypeError, ValueError):
        pass
    if url:
        try:
            parsed = urlparse(url)
            if parsed.port:
                return int(parsed.port)
            host = parsed.hostname or ""
            m = re.match(r"^(\d{2,5})-", host)
            if m:
                return int(m.group(1))
        except ValueError:
            pass
    return None


def _score_candidate(url: str, port: int | None, listening: bool | None) -> tuple[int, int]:
    score = 0
    if listening is True:
        score += 100
    elif listening is False:
        score -= 100
    if port == 21000:
        score += 60
    elif port == 5173:
        score += 50
    elif port == 3000:
        score += 40
    elif port == 8080:
        score += 30
    elif port == 8090:
        score -= 80
    elif port is not None:
        score += 10
    if url.startswith("https://"):
        score += 5
    if url.startswith("http://127.0.0.1") or url.startswith("http://localhost"):
        score -= 2
    return score, -(port or 99999)


_PREVIEW_URL_RE = re.compile(r"https?://[^\s<>\"'`\)\]\}，。；、]+")


def _extract_urls_from_text(text: str) -> list[str]:
    urls: list[str] = []
    for m in _PREVIEW_URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?，。；：！？")
        if url:
            urls.append(url)
    return urls


_SKIPPED_DIRS = {
    "node_modules",
    "dist",
    ".git",
    ".next",
    "build",
    "coverage",
    "pb_data",
    ".blade",
    ".venv",
    "__pycache__",
    ".cache",
}
_SOURCE_DIRS = {"src", "generated", "blueprint"}


def _parse_ls_response(
    data: Any, prefix: str = ""
) -> tuple[list[str], list[str], dict[str, int]]:
    """Parse a BA /ls response into (file_paths, dir_paths, sizes).

    Handles both real BA flat ``ListEntry`` arrays (``{name, path, is_dir}``)
    and nested tree fixtures (``{path, type, children}``).
    """
    files: list[str] = []
    dirs: list[str] = []
    sizes: dict[str, int] = {}

    def _join(base: str, raw: str) -> str:
        raw_clean = raw.replace("\\", "/").lstrip("./").lstrip("/")
        if not raw_clean:
            return ""
        base_clean = base.replace("\\", "/").strip("/")
        if not base_clean:
            return raw_clean
        if raw_clean == base_clean or raw_clean.startswith(base_clean + "/"):
            return raw_clean
        return f"{base_clean}/{raw_clean}"

    def walk(obj: Any, cur_prefix: str = "") -> None:
        if isinstance(obj, str):
            full = _join(cur_prefix, obj.strip())
            if full:
                files.append(full)
            return
        if isinstance(obj, list):
            for item in obj:
                walk(item, cur_prefix)
            return
        if not isinstance(obj, dict):
            return
        if not any(k in obj for k in ("path", "name")):
            for key in ("files", "entries", "items", "children", "tree", "paths", "data", "result"):
                if key in obj:
                    walk(obj[key], cur_prefix)
            return
        raw_name = str(obj.get("name") or "").strip()
        raw_path_field = str(obj.get("path") or "").strip()
        # Real BA /ls returns sandbox absolute paths (e.g. "/root/projects/proj-1/src")
        # alongside workspace-relative entry names ("src"), whereas /ls/{rel} and
        # /files/{rel} expect workspace-relative paths. Prefer cur_prefix + name when
        # path is absolute and name is a single segment.
        if raw_name and "/" not in raw_name and raw_path_field.startswith("/"):
            raw_path = raw_name
        else:
            raw_path = raw_path_field or raw_name
        full = _join(cur_prefix, raw_path)
        children = obj.get("children") or obj.get("files") or obj.get("entries")
        entry_type = str(obj.get("type") or "").lower()
        is_dir = bool(obj.get("is_dir") or obj.get("isDirectory")) or entry_type in (
            "dir",
            "directory",
            "folder",
        )
        if children and (is_dir or entry_type == "" or isinstance(children, (list, dict))):
            walk(children, full or cur_prefix)
            return
        if is_dir:
            if full:
                dirs.append(full)
            return
        if full:
            files.append(full)
            size_val = obj.get("size")
            if isinstance(size_val, (int, float)):
                sizes[full] = int(size_val)

    walk(data, prefix)

    def _dedupe(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for p in items:
            norm = p.replace("\\", "/").lstrip("./").lstrip("/").rstrip("/")
            if not norm or norm in seen:
                continue
            seen.add(norm)
            out.append(norm)
        return out

    return _dedupe(files), _dedupe(dirs), sizes


def _collect_ls_paths(data: Any) -> list[str]:
    files, _dirs, sizes = _parse_ls_response(data)
    _collect_ls_paths.last_sizes = sizes  # type: ignore[attr-defined]
    return files


def _should_descend_dir(dir_path: str) -> bool:
    parts = PurePosixPath(dir_path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    if any(part in _SKIPPED_DIRS or part.startswith(".") for part in parts):
        return False
    return len(parts) <= 5


def _discover_ls_files(
    http: httpx.Client,
    origin: str,
    session_id: str,
    headers: dict[str, str],
) -> tuple[bool, int, list[str], dict[str, int]]:
    """List workspace files via BA /ls, recursively descending into project & source dirs."""
    root_resp = http.get(f"{origin}/api/sessions/{session_id}/ls", headers=headers)
    if root_resp.status_code != 200:
        return False, root_resp.status_code, [], {}

    files, dirs, sizes = _parse_ls_response(root_resp.json())
    all_files: list[str] = list(files)
    all_sizes: dict[str, int] = dict(sizes)
    seen_files: set[str] = set(all_files)
    queue: list[str] = [d for d in dirs if _should_descend_dir(d)]
    visited_dirs: set[str] = set(queue)
    ls_calls = 1

    while queue and ls_calls < 40 and len(all_files) < 200:
        cur_dir = queue.pop(0)
        ls_calls += 1
        try:
            sub_resp = http.get(
                f"{origin}/api/sessions/{session_id}/ls/{quote(cur_dir, safe='/')}",
                headers=headers,
            )
            if sub_resp.status_code != 200:
                continue
            sub_files, sub_dirs, sub_sizes = _parse_ls_response(sub_resp.json(), prefix=cur_dir)
        except Exception:  # noqa: BLE001
            continue
        all_sizes.update(sub_sizes)
        for fp in sub_files:
            if fp not in seen_files:
                seen_files.add(fp)
                all_files.append(fp)
        for sd in sub_dirs:
            if sd not in visited_dirs and _should_descend_dir(sd):
                visited_dirs.add(sd)
                queue.append(sd)

    return True, 200, all_files, all_sizes


def _snapshot_candidate(path: str) -> bool:
    p = PurePosixPath(path)
    parts = p.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    if any(part in _SKIPPED_DIRS or part.startswith(".") for part in parts):
        return False
    if any(part in _SOURCE_DIRS for part in parts[:-1]):
        return True
    if len(parts) <= 4:
        name = parts[-1]
        lower = name.lower()
        if name in {"index.html", "package.json"} or lower == "readme.md" or lower.startswith("seed"):
            return True
    return False


def _strip_single_project_prefix(paths: list[str]) -> str:
    """Find a common leading project folder prefix (e.g. 'project-abc' or 'root/project-abc') to strip."""
    anchors: set[str] = set()
    for path in paths:
        parts = PurePosixPath(path).parts
        anchor = ""
        for idx, part in enumerate(parts[:-1]):
            if part in _SOURCE_DIRS:
                anchor = "/".join(parts[:idx])
                break
        else:
            if len(parts) >= 2:
                anchor = "/".join(parts[:-1])
        anchors.add(anchor)
    non_empty = {a for a in anchors if a}
    if len(anchors) == 1 and len(non_empty) == 1:
        return next(iter(non_empty))
    # If all non-empty anchors share the same single directory prefix and there are no root-level files
    if "" not in anchors and len(non_empty) == 1:
        return next(iter(non_empty))
    return ""


_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_GENERIC_TITLES = {"vite + react", "vite + react + ts", "vite app", "react app", "document", "app"}


def _infer_name_from_snapshot(downloaded_texts: dict[str, str]) -> str:
    for rel, text in downloaded_texts.items():
        if PurePosixPath(rel).name.lower() == "index.html":
            m = _HTML_TITLE_RE.search(text)
            if m:
                title = re.sub(r"\s+", " ", m.group(1)).strip()
                if title and title.lower() not in _GENERIC_TITLES and len(title) <= 60:
                    return title
    return ""


def _looks_binary(content: bytes) -> bool:
    if not content:
        return False
    sample = content[:4096]
    if b"\x00" in sample:
        return True
    try:
        content.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


# ---------------------------------------------------------------------------
# Session token stats parsing
# ---------------------------------------------------------------------------


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _stat_total(section: dict[str, Any], key: str) -> float | None:
    """Extract a numeric ``total`` from a BA stats metric block."""
    block = section.get(key)
    if isinstance(block, dict):
        val = block.get("total")
        if val is None and "value" in block:
            val = block.get("value")
    else:
        val = block
    if val is None:
        return None
    return _as_float(val)


def _section_token_total(section: dict[str, Any]) -> int | None:
    block = section.get("total_tokens")
    if isinstance(block, dict):
        if block.get("total") is not None:
            return int(round(_as_float(block.get("total"))))
        if block.get("partial_total") is not None:
            return int(round(_as_float(block.get("partial_total"))))
        prompt = _stat_total(section, "prompt_tokens") or 0.0
        completion = _stat_total(section, "completion_tokens") or 0.0
        if prompt or completion:
            return int(round(prompt + completion))
        return None
    if block is not None:
        return int(round(_as_float(block)))
    return None


def parse_session_stats(data: dict) -> TokenUsage | None:
    """Parse BA's ``GET /api/sessions/{id}/stats`` payload into ``TokenUsage``."""
    if not isinstance(data, dict):
        return None
    if "total" not in data and "main" not in data:
        nested = data.get("data")
        if isinstance(nested, dict):
            data = nested

    total_block = data.get("total")
    if not isinstance(total_block, dict):
        total_block = data.get("main") if isinstance(data.get("main"), dict) else {}

    prompt_tokens = int(round(_stat_total(total_block, "prompt_tokens") or 0.0))
    completion_tokens = int(round(_stat_total(total_block, "completion_tokens") or 0.0))

    tt_block = total_block.get("total_tokens")
    if isinstance(tt_block, dict):
        raw_total = tt_block.get("total")
        partial_total = tt_block.get("partial_total")
        if raw_total is not None:
            total_tokens = int(round(_as_float(raw_total)))
        elif partial_total is not None:
            total_tokens = int(round(_as_float(partial_total)))
        else:
            total_tokens = prompt_tokens + completion_tokens
        complete = bool(
            tt_block.get("complete")
            if "complete" in tt_block
            else raw_total is not None
        )
    elif tt_block is not None:
        total_tokens = int(round(_as_float(tt_block)))
        complete = True
    else:
        total_tokens = prompt_tokens + completion_tokens
        complete = False

    cache_block = total_block.get("cache_hit_ratio")
    cache_val = (
        cache_block.get("value") if isinstance(cache_block, dict) else cache_block
    )
    cache_hit_ratio = float(cache_val) if cache_val is not None else None

    mreq_block = total_block.get("model_requests")
    if isinstance(mreq_block, dict):
        model_requests = int(
            mreq_block.get("sample_count") or mreq_block.get("value") or 0
        )
    else:
        model_requests = int(mreq_block or 0)

    subagent_runs = int(total_block.get("subagent_run_count") or 0)

    chat_duration = _stat_total(total_block, "chat_turn_duration_ms") or 0.0
    if chat_duration > 0:
        duration_ms = int(round(chat_duration))
    else:
        model_duration = _stat_total(total_block, "model_duration_ms") or 0.0
        tool_duration = _stat_total(total_block, "tool_duration_ms") or 0.0
        duration_ms = int(round(model_duration + tool_duration))

    if total_tokens == 0 and model_requests == 0:
        return None

    main_block = data.get("main") if isinstance(data.get("main"), dict) else {}
    subagents_block = (
        data.get("subagents") if isinstance(data.get("subagents"), dict) else {}
    )

    return TokenUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        complete=complete,
        cache_hit_ratio=cache_hit_ratio,
        model_requests=model_requests,
        subagent_runs=subagent_runs,
        duration_ms=duration_ms,
        main_total_tokens=_section_token_total(main_block) if main_block else None,
        subagent_total_tokens=(
            _section_token_total(subagents_block) if subagents_block else None
        ),
    )


def _format_token_usage_summary(usage: TokenUsage) -> str:
    extra: list[str] = []
    if usage.main_total_tokens is not None or usage.subagent_total_tokens is not None:
        split: list[str] = []
        if usage.main_total_tokens is not None:
            split.append(f"主 {usage.main_total_tokens:,}")
        if usage.subagent_total_tokens is not None:
            split.append(f"子 {usage.subagent_total_tokens:,}")
        extra.append(" + ".join(split))
    if usage.cache_hit_ratio is not None:
        extra.append(f"缓存命中 {round(usage.cache_hit_ratio * 100)}%")
    detail = f"总 Token {usage.total_tokens:,}"
    if extra:
        detail += f"（{'，'.join(extra)}）"
    if not usage.complete:
        detail += "（部分统计）"
    return detail


# ---------------------------------------------------------------------------
# Main resolver
# ---------------------------------------------------------------------------


def resolve_blade_agent_chat(
    chat_url: str,
    auth: str = "",
    client: httpx.Client | None = None,
    snapshots_root: str | Path = "data/snapshots",
) -> ResolveResult:
    """Resolve a Blade Agent chat URL into an AuditTarget using BA REST APIs."""
    origin, session_id = parse_chat_url(chat_url)
    parsed_origin = urlparse(origin)
    host = parsed_origin.netloc.lower()
    normalized_auth = normalize_auth(auth)
    headers = normalized_auth.headers

    steps: list[dict[str, str]] = []
    warnings: list[str] = []

    def add_step(name: str, status: str, detail: str) -> None:
        steps.append({"name": name, "status": status, "detail": detail})

    add_step("parse_url", "ok", f"解析会话 {session_id} @ {origin}")

    own_client = client is None
    http = client or httpx.Client(timeout=15.0, follow_redirects=True)

    name = ""
    model = "unknown"
    mode = "unknown"
    user_prompt = ""
    accounts: list[AccountSpec] = []
    candidate_urls: list[str] = []
    candidate_scores: dict[str, tuple[int, int]] = {}
    snapshot_count = 0
    snapshot_dir = Path(snapshots_root) / session_id
    downloaded_texts: dict[str, str] = {}
    session_payload: dict[str, Any] = {}
    messages_raw: list[Any] = []
    token_usage: TokenUsage | None = None

    def add_candidate(
        url: str,
        *,
        port: int | None = None,
        listening: bool | None = None,
    ) -> None:
        clean = (url or "").strip()
        if not clean:
            return
        if clean not in candidate_urls:
            candidate_urls.append(clean)
            candidate_scores[clean] = _score_candidate(clean, port, listening)

    try:
        # 1. Session metadata
        try:
            resp = http.get(f"{origin}/api/sessions/{session_id}", headers=headers)
            if resp.status_code == 200:
                session_payload = _unwrap_dict(resp.json())
                name = _pick_str(
                    session_payload,
                    ("title", "name", "target_name", "session_name", "project_name", "topic"),
                )
                model = _pick_str(
                    session_payload,
                    ("model", "model_id", "model_name", "llm_model", "llm"),
                ) or "unknown"
                mode = _pick_str(
                    session_payload,
                    ("mode", "solution_id", "solution_name", "solution", "template", "template_id"),
                ) or "unknown"
                add_step(
                    "session",
                    "ok",
                    f"识别制品「{name or session_id}」· model={model} · mode={mode}",
                )
            else:
                detail = f"GET /api/sessions/{session_id} 返回 HTTP {resp.status_code}"
                warnings.append(detail)
                add_step("session", "error", detail)
        except Exception as exc:  # noqa: BLE001 - resolver must degrade gracefully
            detail = f"读取会话信息失败：{exc}"
            warnings.append(detail)
            add_step("session", "error", detail)

        if not name:
            name = _pick_str(
                session_payload,
                ("title", "name", "target_name", "session_name", "topic"),
            ) or f"Blade Agent {session_id[:12]}"

        # 1b. Session token stats (graceful: 404/error never fails resolution)
        try:
            resp = http.get(f"{origin}/api/sessions/{session_id}/stats", headers=headers)
            if resp.status_code == 200:
                try:
                    stats_data = resp.json()
                except ValueError:
                    stats_data = None
                token_usage = (
                    parse_session_stats(stats_data)
                    if isinstance(stats_data, dict)
                    else None
                )
                if token_usage is not None:
                    add_step("stats", "ok", _format_token_usage_summary(token_usage))
                else:
                    add_step("stats", "warn", "stats 接口未返回可统计的 Token 样本")
            elif resp.status_code == 404:
                detail = f"GET /api/sessions/{session_id}/stats 返回 HTTP 404"
                warnings.append(detail)
                add_step("stats", "warn", detail)
            else:
                detail = f"GET /api/sessions/{session_id}/stats 返回 HTTP {resp.status_code}"
                warnings.append(detail)
                add_step("stats", "warn", detail)
        except Exception as exc:  # noqa: BLE001 - resolver must degrade gracefully
            detail = f"读取会话 Token 统计失败：{exc}"
            warnings.append(detail)
            add_step("stats", "warn", detail)

        # 2. Preview ports
        port_urls: list[str] = []
        try:
            resp = http.get(f"{origin}/api/sessions/{session_id}/ports", headers=headers)
            if resp.status_code == 200:
                ports = _extract_ports(resp.json())
                for item in ports:
                    if isinstance(item, str):
                        url = item.strip()
                        if url:
                            port_urls.append(url)
                            add_candidate(url)
                        continue
                    if not isinstance(item, dict):
                        continue
                    nested_preview = item.get("preview")
                    nested_url = ""
                    if isinstance(nested_preview, dict):
                        nested_url = _pick_str(
                            nested_preview, ("url", "preview_url", "access_url", "uri")
                        )
                    url = _pick_str(
                        item,
                        ("preview_url", "access_url", "url", "proxy_url", "uri"),
                    ) or nested_url
                    port = _port_number(item, url)
                    listening_val = item.get("listening")
                    if listening_val is None and "is_listening" in item:
                        listening_val = item.get("is_listening")
                    listening: bool | None
                    if isinstance(listening_val, bool):
                        listening = listening_val
                    elif isinstance(listening_val, (int, float)):
                        listening = bool(listening_val)
                    elif isinstance(listening_val, str):
                        listening = listening_val.strip().lower() in {"true", "1", "yes", "listening"}
                    else:
                        listening = None
                    if not url and port is not None:
                        url = f"http://127.0.0.1:{port}"
                    if url:
                        port_urls.append(url)
                        add_candidate(url, port=port, listening=listening)
                if port_urls:
                    add_step(
                        "ports",
                        "ok",
                        f"发现 {len(port_urls)} 个预览端口候选",
                    )
                else:
                    warnings.append("ports 接口返回空列表，尝试从助手消息中提取预览 URL")
                    add_step("ports", "skipped", "端口列表为空，将回退消息中的预览链接")
            else:
                detail = f"GET /api/sessions/{session_id}/ports 返回 HTTP {resp.status_code}"
                warnings.append(detail)
                add_step("ports", "error", detail)
        except Exception as exc:  # noqa: BLE001
            detail = f"读取预览端口失败：{exc}"
            warnings.append(detail)
            add_step("ports", "error", detail)

        # 3. Messages (/history fallback)
        msg_resp_ok = False
        msg_endpoint = "messages"
        try:
            resp = http.get(f"{origin}/api/sessions/{session_id}/messages", headers=headers)
            if resp.status_code == 200:
                messages_raw = _extract_messages(resp.json())
                msg_resp_ok = True
            elif resp.status_code == 404:
                warnings.append("/messages 返回 404，尝试 /history")
            else:
                warnings.append(f"/messages 返回 HTTP {resp.status_code}，尝试 /history")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"读取 /messages 失败：{exc}")

        if not msg_resp_ok or not messages_raw:
            try:
                resp = http.get(f"{origin}/api/sessions/{session_id}/history", headers=headers)
                if resp.status_code == 200:
                    history_messages = _extract_messages(resp.json())
                    if history_messages:
                        messages_raw = history_messages
                        msg_endpoint = "history"
                        msg_resp_ok = True
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"读取 /history 失败：{exc}")

        if msg_resp_ok and messages_raw:
            pairs = _role_from_message_list(messages_raw)
            for role, text in pairs:
                if _is_user_role(role) and text.strip():
                    user_prompt = text.strip()
                    break
            accounts = extract_accounts_from_messages(messages_raw)
            add_step(
                "messages",
                "ok",
                f"从 /{msg_endpoint} 读取 {len(messages_raw)} 条消息，抽取 {len(accounts)} 个测试账号",
            )
        else:
            detail = "无法读取会话消息"
            warnings.append(detail)
            add_step("messages", "error", detail)

        # Fallback preview URLs from assistant messages when /ports is empty/unavailable.
        if not port_urls:
            for role, text in _role_from_message_list(messages_raw):
                if not _is_assistant_role(role):
                    continue
                for url in _extract_urls_from_text(text):
                    if origin in url:
                        continue
                    parsed_url = urlparse(url)
                    if parsed_url.scheme == "https" or "bladeai" in (parsed_url.hostname or ""):
                        port = _port_number({}, url)
                        add_candidate(url, port=port)
            if candidate_urls:
                add_step(
                    "ports_fallback",
                    "ok",
                    f"从助手消息中提取 {len(candidate_urls)} 个预览 URL",
                )
            else:
                warnings.append("未发现可用预览 URL")

        # 4. Source snapshot (/ls recursive + /files/{path})
        try:
            ls_ok, ls_status, all_paths, sizes = _discover_ls_files(
                http, origin, session_id, headers
            )
            if ls_ok:
                candidates = [p for p in all_paths if _snapshot_candidate(p)]
                project_prefix = _strip_single_project_prefix(candidates)

                def _rel_path(path: str) -> str:
                    if project_prefix and path.startswith(project_prefix + "/"):
                        return path[len(project_prefix) + 1 :]
                    return path

                # Prioritize files most useful for static_source and account fallback.
                def priority(path: str) -> tuple[int, str]:
                    rel = _rel_path(path)
                    lower = rel.lower()
                    if rel == "index.html":
                        return (0, rel)
                    if rel == "generated/client.ts":
                        return (1, rel)
                    if rel == "package.json":
                        return (2, rel)
                    if lower == "readme.md" or PurePosixPath(rel).name.lower().startswith("seed"):
                        return (3, rel)
                    if lower.startswith("src/"):
                        return (4, rel)
                    if lower.startswith("generated/"):
                        return (5, rel)
                    return (6, rel)

                candidates.sort(key=priority)
                if snapshot_dir.exists():
                    shutil.rmtree(snapshot_dir, ignore_errors=True)
                snapshot_dir.mkdir(parents=True, exist_ok=True)
                failed_downloads = 0
                for path in candidates:
                    if snapshot_count >= 60:
                        break
                    if sizes.get(path, 0) > 200_000:
                        continue
                    try:
                        fresp = http.get(
                            f"{origin}/api/sessions/{session_id}/files/{quote(path, safe='/')}",
                            headers=headers,
                        )
                    except Exception:  # noqa: BLE001
                        failed_downloads += 1
                        continue
                    if fresp.status_code != 200:
                        failed_downloads += 1
                        continue
                    content = fresp.content
                    if len(content) > 200_000 or _looks_binary(content):
                        continue
                    try:
                        text_content = content.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
                    rel_dest = _rel_path(path)
                    dest = snapshot_dir / rel_dest
                    # Guard against path traversal from a malicious /ls response.
                    try:
                        dest.resolve().relative_to(snapshot_dir.resolve())
                    except ValueError:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(text_content, encoding="utf-8")
                    downloaded_texts[rel_dest] = text_content
                    snapshot_count += 1
                prefix_note = f"（已自动识别子项目目录 {project_prefix}/）" if project_prefix else ""
                detail = f"下载 {snapshot_count} 个源码/蓝图文本文件到 {snapshot_dir}{prefix_note}"
                if failed_downloads:
                    detail += f"（{failed_downloads} 个文件拉取失败）"
                    warnings.append(f"源码快照有 {failed_downloads} 个文件拉取失败")
                if snapshot_count == 0:
                    warnings.append("源码快照为空，Layer 1c 静态扫描将跳过")
                add_step("snapshot", "ok" if snapshot_count else "skipped", detail)
            else:
                detail = f"GET /api/sessions/{session_id}/ls 返回 HTTP {ls_status}"
                warnings.append(detail)
                add_step("snapshot", "error", detail)
        except Exception as exc:  # noqa: BLE001
            detail = f"拉取源码快照失败：{exc}"
            warnings.append(detail)
            add_step("snapshot", "error", detail)

        # Improve generic fallback name (e.g. "Blade Agent 2026-1229-09") using index.html <title>
        # or BA post_chat_followup final_artifacts link label.
        if name.startswith("Blade Agent ") or name == session_id:
            inferred_name = _infer_name_from_snapshot(downloaded_texts) or _extract_artifact_label_from_messages(
                messages_raw
            )
            if inferred_name:
                name = inferred_name

        # Fallback account extraction from Login / seed / README files.
        if len(accounts) < 2:
            fallback_accounts: list[AccountSpec] = []
            for path, text_content in downloaded_texts.items():
                lower_name = PurePosixPath(path).name.lower()
                if (
                    "login" in lower_name
                    or lower_name.startswith("seed")
                    or lower_name == "readme.md"
                    or "login" in path.lower()
                ):
                    for acc in extract_accounts_from_source(text_content, path):
                        _make_accounts(
                            fallback_accounts,
                            identity=acc.identity,
                            password=acc.password,
                            role=acc.role,
                            label=acc.label,
                        )
            if fallback_accounts:
                for acc in fallback_accounts:
                    _make_accounts(
                        accounts,
                        identity=acc.identity,
                        password=acc.password,
                        role=acc.role,
                        label=acc.label,
                    )
                add_step(
                    "accounts_fallback",
                    "ok",
                    f"从源码快照补全 {len(fallback_accounts)} 个测试账号",
                )
        if len(accounts) < 2:
            warnings.append(f"仅识别到 {len(accounts)} 个测试账号，建议人工确认补全")

        # 5. Choose the best preview URL.
        best_url = ""
        if candidate_urls:
            best_url = max(
                candidate_urls,
                key=lambda u: (
                    candidate_scores.get(u, (0, 0))[0],
                    candidate_scores.get(u, (0, 0))[1],
                    -candidate_urls.index(u),
                ),
            )
        if not best_url:
            best_url = origin
            warnings.append("未发现活体预览地址，暂用 BA origin 作为 base_url")

        add_step("finalize", "ok", f"目标地址 {best_url} · 账号 {len(accounts)} 个 · 快照 {snapshot_count} 个文件")

        target = AuditTarget(
            name=name,
            base_url=best_url,
            user_prompt=user_prompt,
            accounts=accounts,
            gateway_cookie=normalized_auth.gateway_cookie,
            source_dir=str(snapshot_dir) if snapshot_count > 0 else None,
            agent="blade-agent",
            model=model,
            mode=mode,
            session_id=session_id,
            token_usage=token_usage,
        )
        return ResolveResult(
            target=target,
            host=host,
            session_id=session_id,
            candidate_urls=candidate_urls,
            snapshot_file_count=snapshot_count,
            steps=steps,
            warnings=warnings,
        )
    finally:
        if own_client:
            http.close()
