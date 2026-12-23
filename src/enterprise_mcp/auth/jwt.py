"""Enterprise MCP - 无第三方依赖的 HS256 JWT 校验。

企业环境里，客户端凭证通常由 IdP（Keycloak / Auth0 / 自研 SSO）签发成 JWT，
服务端只需要验证签名与声明，不该为此引入额外依赖。这里用标准库
`base64` + `hmac` + `json` 实现最小可用子集：

- 只接受 `alg=HS256`：`none`、`HS512`、`RS256` 一律拒绝（防 alg 混淆攻击）
- 校验 `exp` / `nbf`（带 leeway），可选校验 `iss` / `aud`
- 先验签再读声明：签名不过不解析业务字段

不实现签发流程（生产应由 IdP 签发）；`encode_hs256` 只作为本地调试与测试助手。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Any, Mapping

ALGORITHM = "HS256"
_HEADER_TYP = "JWT"


class JWTError(Exception):
    """JWT 校验失败的基类。"""


class JWTInvalidError(JWTError):
    """结构、算法或声明非法。"""


class JWTExpiredError(JWTError):
    """token 已过期或尚未生效。"""


def _b64url_encode(raw: bytes) -> str:
    """按 JWT 规范做 base64url 编码（无填充）。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    """解码 base64url 段，非法字符或长度抛 JWTInvalidError。"""
    padded = segment + "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError) as exc:  # pragma: no cover - 防御分支
        raise JWTInvalidError("base64url 段无法解码") from exc


def _sign(signing_input: bytes, secret: str) -> bytes:
    """计算 HS256 签名。"""
    return hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()


def encode_hs256(claims: Mapping[str, Any], *, secret: str) -> str:
    """签发一个 HS256 JWT（仅用于本地调试与测试）。"""
    if not secret:
        raise ValueError("JWT secret 不能为空")
    header = {"alg": ALGORITHM, "typ": _HEADER_TYP}
    header_seg = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_seg = _b64url_encode(
        json.dumps(dict(claims), separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    signature_seg = _b64url_encode(_sign(signing_input, secret))
    return f"{header_seg}.{payload_seg}.{signature_seg}"


def _check_audience(claim_aud: Any, expected: str) -> None:
    """aud 声明可以是字符串或字符串数组。"""
    if isinstance(claim_aud, str):
        candidates = [claim_aud]
    elif isinstance(claim_aud, (list, tuple)):
        candidates = [item for item in claim_aud if isinstance(item, str)]
    else:
        raise JWTInvalidError("aud 声明类型非法")
    if expected not in candidates:
        raise JWTInvalidError(f"aud 不匹配：期望 {expected}")


def _numeric_claim(claims: Mapping[str, Any], name: str) -> float | None:
    """读取数值型时间声明，缺失返回 None，类型非法抛错。"""
    if name not in claims:
        return None
    value = claims[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JWTInvalidError(f"{name} 声明不是数字")
    return float(value)


def decode_hs256(
    token: str,
    *,
    secret: str,
    issuer: str | None = None,
    audience: str | None = None,
    leeway_seconds: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    """校验并返回 JWT 声明。

    :raises JWTExpiredError: exp 已过期或 nbf 尚未生效
    :raises JWTInvalidError: 结构、算法、签名或声明不合法
    """
    if not secret:
        raise ValueError("JWT secret 不能为空")
    if not isinstance(token, str) or token.count(".") != 2:
        raise JWTInvalidError("token 段数不是 3")
    header_seg, payload_seg, signature_seg = token.split(".")

    try:
        header = json.loads(_b64url_decode(header_seg))
    except json.JSONDecodeError as exc:
        raise JWTInvalidError("header 不是合法 JSON") from exc
    if not isinstance(header, dict):
        raise JWTInvalidError("header 不是对象")
    alg = header.get("alg")
    if alg != ALGORITHM:
        raise JWTInvalidError(f"不支持的 alg：{alg}（仅接受 {ALGORITHM}）")

    # 先验签：签名不过就不信任 payload
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    try:
        provided_sig = _b64url_decode(signature_seg)
    except JWTInvalidError:
        raise
    if not hmac.compare_digest(provided_sig, _sign(signing_input, secret)):
        raise JWTInvalidError("签名校验失败")

    try:
        claims = json.loads(_b64url_decode(payload_seg))
    except json.JSONDecodeError as exc:
        raise JWTInvalidError("payload 不是合法 JSON") from exc
    if not isinstance(claims, dict):
        raise JWTInvalidError("payload 不是对象")

    current = time.time() if now is None else float(now)
    exp = _numeric_claim(claims, "exp")
    if exp is not None and current > exp + leeway_seconds:
        raise JWTExpiredError("token 已过期")
    nbf = _numeric_claim(claims, "nbf")
    if nbf is not None and current + leeway_seconds < nbf:
        raise JWTExpiredError("token 尚未生效")

    if issuer is not None:
        if claims.get("iss") != issuer:
            raise JWTInvalidError(f"iss 不匹配：期望 {issuer}")
    if audience is not None:
        _check_audience(claims.get("aud"), audience)

    return claims
