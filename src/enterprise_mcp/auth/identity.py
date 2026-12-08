"""Enterprise MCP - Authenticated Client Identity.

FastMCP 4.x 将鉴权结果放在 `fastmcp.server.dependencies.get_access_token()`，
而不是 `Context.request_state`（后者是 InputRequiredResult 的 opaque 状态字符串）。
所有需要 client_id 的横切能力统一从这里取值，避免各中间件各写一套。
"""

from __future__ import annotations

from contextvars import ContextVar, Token

from fastmcp.server.dependencies import get_access_token

# 请求级缓存：中间件提前绑定后，工具、审计与限流读取同一身份。
_current_client_id: ContextVar[str | None] = ContextVar(
    "enterprise_mcp_client_id", default=None
)


def current_client_id(default: str | None = "anonymous") -> str | None:
    """返回当前请求的鉴权 client_id。

    优先使用请求级 ContextVar（由 SessionIsolationMiddleware 绑定），
    其次读取 FastMCP 当前 HTTP 请求的 AccessToken；都没有时返回 default。
    """
    bound = _current_client_id.get()
    if bound:
        return bound

    token = get_access_token()
    client_id = getattr(token, "client_id", None) if token is not None else None
    if client_id:
        return str(client_id)
    return default


def bind_client_id(client_id: str | None) -> Token[str | None]:
    """绑定当前请求的 client_id，返回可用于 reset 的 token。"""
    return _current_client_id.set(client_id)


def reset_client_id(token: Token[str | None]) -> None:
    """恢复上一个请求的 client_id，避免跨请求泄漏。"""
    _current_client_id.reset(token)
