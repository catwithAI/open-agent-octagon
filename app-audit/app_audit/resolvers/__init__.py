"""Target resolvers that turn agent-specific conversation links into AuditTarget specs."""

from .blade_agent import (
    NormalizedAuth,
    ResolveResult,
    extract_accounts_from_messages,
    extract_accounts_from_source,
    extract_accounts_from_text,
    normalize_auth,
    parse_blade_chat_url,
    parse_chat_url,
    resolve_blade_agent_chat,
)

__all__ = [
    "NormalizedAuth",
    "ResolveResult",
    "extract_accounts_from_messages",
    "extract_accounts_from_source",
    "extract_accounts_from_text",
    "normalize_auth",
    "parse_blade_chat_url",
    "parse_chat_url",
    "resolve_blade_agent_chat",
]
