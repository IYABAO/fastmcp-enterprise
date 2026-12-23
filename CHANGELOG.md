# Changelog

## 2026-12-23

### Added

- 新增 `AUTH_MODE=jwt`：`JWTTokenAuthProvider` 校验 IdP 签发的 HS256 JWT，`client_id` 取 `client_id` 声明（缺省回退 `sub`），作用域读 `scope`/`scp`。
- 新增 `auth/jwt.py`（仅标准库）：`encode_hs256` / `decode_hs256`，校验签名、`exp`/`nbf`（带 leeway）与可选 `iss`/`aud`；只接受 `alg=HS256`，`none`/`HS512` 等一律拒绝。
- 新增配置：`AUTH_MODE`、`AUTH_JWT_SECRET`、`AUTH_JWT_ISSUER`、`AUTH_JWT_AUDIENCE`、`AUTH_JWT_LEEWAY_SECONDS`、`AUTH_JWT_REQUIRED_SCOPES`，并同步 `.env.example` 与 README。
- fail-closed：`AUTH_MODE=jwt` 未配 `AUTH_JWT_SECRET`、或 `AUTH_MODE` 非法时，`build_server` 直接抛错，避免鉴权静默失效。

### Tests

- 新增 `tests/test_jwt_auth.py` 17 个用例：编解码往返、payload 篡改、错密钥、过期与 leeway、`alg=none`/`HS512` 拒绝、iss/aud 不匹配、作用域要求、真实 ASGI HTTP 200（client_id 来自声明）与 401、模式隔离、fail-closed 配置校验、环境变量解析。
- 测试用例从 27 个增加到 44 个。

## 2026-12-08

### Fixed

- 鉴权身份贯通：`resume_search` 返回的 `client_id` 改为从 Bearer Token 派生，不再固定为 `"unknown"`；不同 token 得到不同 client_id。
- 审计中间件与限流中间件统一使用同一身份来源（`fastmcp.server.dependencies.get_access_token()`），修复 `Context.request_state` 被误当 dict 使用的问题；FastMCP 4.2.5 中该属性是 InputRequiredResult 的 opaque 字符串。
- `SessionIsolationMiddleware` 改为请求级绑定 client_id，避免身份在请求间泄漏。

### Tests

- 新增 8 个测试：真实 ASGI HTTP 鉴权调用、双 token 身份区分、错误 token 401、默认中间件栈、审计 client_id、按 token 限流分桶、未鉴权回退。
- 测试用例从 19 个增加到 27 个。

## 2026-11-25

### Added

- 新增 Prometheus `/metrics` 端点，输出工具调用数、异常数、耗时总和/次数、限流放行与拒绝数，可直接接入 Prometheus/Grafana。
- 新增 `METRICS_ENABLED` 配置（默认 `true`），关闭后 `/metrics` 返回 404。
- 指标只保留聚合计数与耗时，不记录入参、出参、token 或 client_id。

### Fixed

- 审计中间件按 FastMCP `CallToolRequestParams` 读取工具名与参数，修复审计日志中 `tool`/`params` 为空的问题。

### Tests

- 新增 5 个指标测试，覆盖文本渲染、工具调用计数、异常计数、限流拒绝计数、端点开关。
- 测试用例从 14 个增加到 19 个。

## 2026-11-12

### Added

- 新增 `GET /health` HTTP 路由，返回 `status/server/version`，与 `deploy/k8s/deployment.yaml` 中 readiness/liveness 探针的 `/health` 路径对齐。
- 新增 ASGI 级测试，实际请求 `/health` 并校验 200 与响应字段，避免 K8s 探针配置存在但服务端没有对应路由。

### Tests

- 测试用例从 13 个增加到 14 个。
