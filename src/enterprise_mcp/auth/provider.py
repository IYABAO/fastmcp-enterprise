"""Enterprise MCP - AuthProvider 实现。

同一 `verify_token` 接口下提供两种企业常见凭证模式：

- `BearerTokenAuthProvider`：静态 API Token 列表（内网私有部署、快速试跑）
- `JWTTokenAuthProvider`：校验 IdP 签发的 HS256 JWT（企业 SSO 接入）

两者都只返回 client_id，不把原始凭证透出给业务工具；审计与限流共用这份身份。
"""

from __future__ import annotations

from fastmcp.server.auth import AccessToken, AuthProvider
from pydantic import AnyHttpUrl

from enterprise_mcp.auth.jwt import JWTError, decode_hs256


class BearerTokenAuthProvider(AuthProvider):
    """基于静态 API Token 的鉴权 Provider。

    使用方式：
        provider = BearerTokenAuthProvider(
            tokens=["sk-xxx"],
            base_url="http://localhost:8080",
        )
        mcp = FastMCP("server", auth=provider)
    """

    def __init__(
        self,
        tokens: list[str],
        base_url: AnyHttpUrl | str | None = None,
        required_scopes: list[str] | None = None,
    ):
        super().__init__(
            base_url=base_url,
            required_scopes=required_scopes,
        )
        self._tokens = set(tokens)

    async def verify_token(self, token: str) -> AccessToken | None:
        """校验 Bearer Token。

        :param token: 客户端传入的 access token（不含 Bearer 前缀）
        :return: 校验通过返回 AccessToken，否则返回 None
        """
        if token in self._tokens:
            return AccessToken(
                token=token,
                client_id=self._derive_client_id(token),
                scopes=self.required_scopes,
            )
        return None

    @staticmethod
    def _derive_client_id(token: str) -> str:
        """从 token 派生稳定的客户端标识（不暴露原始 token）。"""
        import hashlib

        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return f"client-{digest[:12]}"


class JWTTokenAuthProvider(AuthProvider):
    """校验 IdP 签发的 HS256 JWT。

    身份来源按 `client_id` → `sub` 顺序取第一个非空字符串；作用域读取
    `scope`（空格分隔）或 `scp`（数组）。签名、`exp`/`nbf`、可选的
    `iss`/`aud` 只要有一项不过就返回 None（调用方得到 401），不做降级。

    使用方式：
        provider = JWTTokenAuthProvider(
            secret=os.environ["AUTH_JWT_SECRET"],
            issuer="https://idp.example.com",
            audience="mcp-api",
            required_scopes=["read"],
        )
    """

    def __init__(
        self,
        secret: str,
        base_url: AnyHttpUrl | str | None = None,
        required_scopes: list[str] | None = None,
        issuer: str | None = None,
        audience: str | None = None,
        leeway_seconds: int = 0,
        client_id_claims: tuple[str, ...] = ("client_id", "sub"),
    ):
        super().__init__(
            base_url=base_url,
            required_scopes=required_scopes,
        )
        self._secret = secret
        self._issuer = issuer
        self._audience = audience
        self._leeway_seconds = max(0, int(leeway_seconds))
        self._client_id_claims = client_id_claims

    async def verify_token(self, token: str) -> AccessToken | None:
        """校验 JWT，通过则返回带 client_id 与 scopes 的 AccessToken。"""
        try:
            claims = decode_hs256(
                token,
                secret=self._secret,
                issuer=self._issuer,
                audience=self._audience,
                leeway_seconds=self._leeway_seconds,
            )
        except (JWTError, ValueError):
            return None

        client_id = self._extract_client_id(claims)
        if not client_id:
            return None

        scopes = self._extract_scopes(claims)
        if self.required_scopes and not set(self.required_scopes).issubset(scopes):
            return None

        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=sorted(scopes) if scopes else list(self.required_scopes),
            subject=client_id,
            claims=claims,
        )

    def _extract_client_id(self, claims: dict) -> str | None:
        """取第一个非空的身份声明。"""
        for name in self._client_id_claims:
            value = claims.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _extract_scopes(claims: dict) -> set[str]:
        """兼容 `scope` 空格分隔与 `scp` 数组两种常见写法。"""
        raw_scope = claims.get("scope")
        if isinstance(raw_scope, str):
            return {item for item in raw_scope.split() if item}
        scp = claims.get("scp")
        if isinstance(scp, (list, tuple)):
            return {item for item in scp if isinstance(item, str) and item}
        return set()
