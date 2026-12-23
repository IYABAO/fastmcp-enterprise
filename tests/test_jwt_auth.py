"""JWT (HS256) 鉴权测试：编解码边界 + 真实 ASGI HTTP 200/401。"""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from enterprise_mcp.auth.jwt import (
    JWTExpiredError,
    JWTInvalidError,
    decode_hs256,
    encode_hs256,
)
from enterprise_mcp.auth.provider import JWTTokenAuthProvider
from enterprise_mcp.config import Settings
from enterprise_mcp.server import build_server

SECRET = "unit-test-secret"


def _claims(**overrides) -> dict:
    base = {"client_id": "tenant-a", "sub": "user-1", "iat": int(time.time())}
    base.update(overrides)
    return base


@asynccontextmanager
async def _jwt_client(mcp, token: str):
    """真实 ASGI HTTP 连接 MCP，保留 Authorization 头与 lifespan。"""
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


def _jwt_settings(**overrides) -> Settings:
    defaults = dict(
        auth_mode="jwt",
        auth_enabled=True,
        auth_jwt_secret=SECRET,
        rate_limit_enabled=False,
        desensitize_enabled=False,
        audit_enabled=False,
        session_isolate_enabled=False,
        metrics_enabled=False,
    )
    defaults.update(overrides)
    return Settings(**defaults)


# ---------------- 编解码与校验边界 ----------------


def test_encode_decode_roundtrip():
    token = encode_hs256(_claims(scope="read write"), secret=SECRET)
    assert token.count(".") == 2
    assert decode_hs256(token, secret=SECRET)["client_id"] == "tenant-a"


def test_tampered_payload_is_rejected():
    header, _, signature = encode_hs256(_claims(), secret=SECRET).split(".")
    forged_payload = (
        __import__("base64")
        .urlsafe_b64encode(json.dumps(_claims(client_id="tenant-evil")).encode())
        .rstrip(b"=")
        .decode()
    )
    with pytest.raises(JWTInvalidError):
        decode_hs256(f"{header}.{forged_payload}.{signature}", secret=SECRET)


def test_wrong_secret_is_rejected():
    token = encode_hs256(_claims(), secret="another-secret")
    with pytest.raises(JWTInvalidError):
        decode_hs256(token, secret=SECRET)


def test_expired_token_raises_expired():
    now = int(time.time())
    token = encode_hs256(_claims(exp=now - 5), secret=SECRET)
    with pytest.raises(JWTExpiredError):
        decode_hs256(token, secret=SECRET, now=now)


def test_leeway_accepts_recently_expired():
    now = int(time.time())
    token = encode_hs256(_claims(exp=now - 5), secret=SECRET)
    assert decode_hs256(token, secret=SECRET, leeway_seconds=30, now=now)["sub"] == "user-1"


def test_alg_none_is_rejected():
    header = __import__("base64").urlsafe_b64encode(
        json.dumps({"alg": "none", "typ": "JWT"}).encode()
    ).rstrip(b"=").decode()
    payload = __import__("base64").urlsafe_b64encode(
        json.dumps(_claims()).encode()
    ).rstrip(b"=").decode()
    with pytest.raises(JWTInvalidError, match="alg"):
        decode_hs256(f"{header}.{payload}.", secret=SECRET)


def test_alg_hs512_is_rejected():
    header = __import__("base64").urlsafe_b64encode(
        json.dumps({"alg": "HS512", "typ": "JWT"}).encode()
    ).rstrip(b"=").decode()
    payload = __import__("base64").urlsafe_b64encode(
        json.dumps(_claims()).encode()
    ).rstrip(b"=").decode()
    with pytest.raises(JWTInvalidError, match="alg"):
        decode_hs256(f"{header}.{payload}.c2ln", secret=SECRET)


def test_issuer_and_audience_mismatch_rejected():
    token = encode_hs256(_claims(iss="other-issuer", aud="other-aud"), secret=SECRET)
    with pytest.raises(JWTInvalidError, match="iss"):
        decode_hs256(token, secret=SECRET, issuer="https://idp.example.com")
    with pytest.raises(JWTInvalidError, match="aud"):
        decode_hs256(token, secret=SECRET, audience="mcp-api")


def test_declared_issuer_and_audience_pass():
    token = encode_hs256(
        _claims(iss="https://idp.example.com", aud=["mcp-api", "other"]), secret=SECRET
    )
    claims = decode_hs256(token, secret=SECRET, issuer="https://idp.example.com", audience="mcp-api")
    assert claims["client_id"] == "tenant-a"


def test_provider_enforces_required_scopes():
    provider = JWTTokenAuthProvider(secret=SECRET, required_scopes=["read"])
    with_scope = encode_hs256(_claims(scope="read write"), secret=SECRET)
    without_scope = encode_hs256(_claims(scope="write"), secret=SECRET)

    import asyncio

    assert asyncio.run(provider.verify_token(with_scope)) is not None
    assert asyncio.run(provider.verify_token(without_scope)) is None


# ---------------- 真实 HTTP 鉴权链路 ----------------


async def _resume_search_client_id(mcp, token: str) -> str:
    async with _jwt_client(mcp, token) as client:
        result = await client.call_tool(
            "resume_search", {"query": {"keyword": "MCP", "min_years": 5, "limit": 5}}
        )
    return json.loads(result.content[0].text)["client_id"]


@pytest.mark.asyncio
async def test_jwt_auth_http_call_returns_claim_client_id():
    mcp = build_server(_jwt_settings())
    token = encode_hs256(_claims(client_id="tenant-alpha"), secret=SECRET)
    assert await _resume_search_client_id(mcp, token) == "tenant-alpha"


@pytest.mark.asyncio
async def test_jwt_auth_falls_back_to_sub_claim():
    mcp = build_server(_jwt_settings())
    token = encode_hs256({"sub": "user-42", "iat": int(time.time())}, secret=SECRET)
    assert await _resume_search_client_id(mcp, token) == "user-42"


@pytest.mark.asyncio
async def test_jwt_auth_rejects_bad_signature_with_401():
    mcp = build_server(_jwt_settings())
    token = encode_hs256(_claims(), secret="wrong-secret")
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
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    app = mcp.http_app()
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/mcp", headers=headers, json=payload)
    assert response.status_code == 401
    assert "www-authenticate" in response.headers


@pytest.mark.asyncio
async def test_static_mode_rejects_jwt_token():
    mcp = build_server(
        _jwt_settings(auth_mode="static", auth_jwt_secret="", api_tokens=["dev-token-123"])
    )
    payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    }
    headers = {
        "Authorization": f"Bearer {encode_hs256(_claims(), secret=SECRET)}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    app = mcp.http_app()
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/mcp", headers=headers, json=payload)
    assert response.status_code == 401


# ---------------- fail-closed 配置校验 ----------------


def test_jwt_mode_without_secret_fails_fast():
    with pytest.raises(ValueError, match="AUTH_JWT_SECRET"):
        build_server(_jwt_settings(auth_jwt_secret=""))


def test_unknown_auth_mode_fails_fast():
    with pytest.raises(ValueError, match="AUTH_MODE"):
        build_server(_jwt_settings(auth_mode="mtls"))


def test_settings_read_jwt_env(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("AUTH_JWT_SECRET", "env-secret")
    monkeypatch.setenv("AUTH_JWT_ISSUER", "https://idp.example.com")
    monkeypatch.setenv("AUTH_JWT_AUDIENCE", "mcp-api")
    monkeypatch.setenv("AUTH_JWT_LEEWAY_SECONDS", "45")
    monkeypatch.setenv("AUTH_JWT_REQUIRED_SCOPES", "read,write")
    s = Settings.from_env()
    assert s.auth_mode == "jwt"
    assert s.auth_jwt_secret == "env-secret"
    assert s.auth_jwt_issuer == "https://idp.example.com"
    assert s.auth_jwt_audience == "mcp-api"
    assert s.auth_jwt_leeway_seconds == 45
    assert s.auth_jwt_required_scopes == ["read", "write"]
