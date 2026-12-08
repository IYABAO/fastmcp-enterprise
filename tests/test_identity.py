"""鉴权身份贯通测试：真实 HTTP Bearer Token → client_id → 工具/审计/限流。"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from enterprise_mcp.auth import identity
from enterprise_mcp.auth.provider import BearerTokenAuthProvider
from enterprise_mcp.config import Settings
from enterprise_mcp.middleware.middleware import (
    AuditMiddleware,
    CustomRateLimitMiddleware,
)
from enterprise_mcp.server import build_server


def _settings(**overrides) -> Settings:
    defaults = dict(
        auth_enabled=True,
        rate_limit_enabled=False,
        desensitize_enabled=False,
        audit_enabled=False,
        session_isolate_enabled=False,
        metrics_enabled=False,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _bearer_client_id(token: str) -> str:
    return BearerTokenAuthProvider._derive_client_id(token)


@asynccontextmanager
async def _authenticated_client(mcp, token: str):
    """用真实 ASGI HTTP 层连接 MCP，保留 Authorization 头与 lifespan。"""
    app = mcp.http_app()

    def factory(headers=None, auth=None, follow_redirects=True, timeout=None):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers=headers,
            auth=auth,
            follow_redirects=follow_redirects,
            timeout=timeout or httpx2.Timeout(30.0, read=300.0),
        )

    transport = StreamableHttpTransport(
        "http://test/mcp", auth=token, httpx_client_factory=factory
    )
    async with app.router.lifespan_context(app):
        async with Client(transport) as client:
            yield client


async def _resume_search_client_id(mcp, token: str) -> str:
    async with _authenticated_client(mcp, token) as client:
        result = await client.call_tool(
            "resume_search",
            {"query": {"keyword": "MCP", "min_years": 5, "limit": 5}},
        )
    return json.loads(result.content[0].text)["client_id"]


def test_current_client_id_uses_access_token(monkeypatch):
    monkeypatch.setattr(
        identity, "get_access_token", lambda: SimpleNamespace(client_id="client-abc")
    )
    assert identity.current_client_id() == "client-abc"


def test_current_client_id_falls_back_when_unauthenticated(monkeypatch):
    monkeypatch.setattr(identity, "get_access_token", lambda: None)
    assert identity.current_client_id() == "anonymous"


@pytest.mark.asyncio
async def test_rate_limit_key_is_per_token(monkeypatch):
    middleware = CustomRateLimitMiddleware(per_minute=1)

    async def pass_through(_context):
        return "ok"

    context = SimpleNamespace(fastmcp_context=None)
    monkeypatch.setattr(
        identity, "get_access_token", lambda: SimpleNamespace(client_id="client-a")
    )
    assert await middleware.on_request(context, pass_through) == "ok"

    monkeypatch.setattr(
        identity, "get_access_token", lambda: SimpleNamespace(client_id="client-b")
    )
    assert await middleware.on_request(context, pass_through) == "ok"
    with pytest.raises(PermissionError, match="client-b"):
        await middleware.on_request(context, pass_through)


@pytest.mark.asyncio
async def test_audit_log_uses_authenticated_client_id(monkeypatch):
    records: list[dict] = []

    class RecordingAudit:
        def log(self, event, **kwargs):
            records.append({"event": event, **kwargs})

    middleware = AuditMiddleware(RecordingAudit())
    context = SimpleNamespace(
        fastmcp_context=None,
        message=SimpleNamespace(
            params=SimpleNamespace(name="health_check", arguments={})
        ),
    )
    monkeypatch.setattr(
        "enterprise_mcp.middleware.middleware.current_client_id",
        lambda default="anonymous": "client-audit",
    )

    async def call_next(_context):
        return "ok"

    await middleware.on_call_tool(context, call_next)
    assert records[0]["client_id"] == "client-audit"


@pytest.mark.asyncio
async def test_authenticated_http_call_returns_real_client_id():
    mcp = build_server(_settings())
    client_id = await _resume_search_client_id(mcp, "dev-token-123")
    assert client_id == _bearer_client_id("dev-token-123")
    assert client_id not in {"anonymous", "unknown"}


@pytest.mark.asyncio
async def test_two_tokens_get_distinct_client_ids():
    mcp = build_server(_settings())
    id_a = await _resume_search_client_id(mcp, "dev-token-123")
    id_b = await _resume_search_client_id(mcp, "dev-token-456")
    assert id_a != id_b
    assert id_a == _bearer_client_id("dev-token-123")
    assert id_b == _bearer_client_id("dev-token-456")


@pytest.mark.asyncio
async def test_default_middleware_stack_returns_real_client_id():
    mcp = build_server(Settings())
    client_id = await _resume_search_client_id(mcp, "dev-token-123")
    assert client_id == _bearer_client_id("dev-token-123")


@pytest.mark.asyncio
async def test_bad_token_is_rejected_with_401():
    mcp = build_server(_settings())
    app = mcp.http_app()
    headers = {
        "Authorization": "Bearer bad-token",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    }
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.post("/mcp", headers=headers, json=payload)

    assert response.status_code == 401
    assert "www-authenticate" in response.headers
