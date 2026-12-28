# 04 · FastAPI 与接口

> 代码规范的一篇，总览见 [README](README.md)。

## FastAPI 模式

本项目使用已安装版本的 FastAPI 官方 skill。改代码前读 `.agents/skills/fastapi/SKILL.md`，升级时按同目录的 `references/upgrading.md` 检查。安装、修复链接和验证步骤见[本地开发](../02-本地开发.md#单独升级-fastapi)。

### 薄路由

```python
# ✅ Good - parse, delegate, respond; OpenAPI copy lives in the decorator
@router.post("/login", summary="User login", dependencies=[Depends(limit_auth_requests)])
async def login(response: Response, login_data: LoginRequest, auth_service: AuthServiceDep) -> TokenResponse:
    _user, tokens = await auth_service.login(
        username=login_data.username,
        password=login_data.password,
        totp_code=login_data.totp_code,
    )
    set_access_token_cookie(response, tokens["access_token"])
    set_refresh_token_cookie(response, tokens["refresh_token"])
    return TokenResponse(expires_in=tokens["expires_in"])


# ❌ Bad - SQLAlchemy queries, multi-repository orchestration,
# or exception-message matching inside the route body
```

### 响应契约

```python
# ✅ Good - app.core.responses utilities; fixed shapes
return page_response(items, total=total, page=params.page, page_size=params.page_size)  # paginated lists
return [ApiKeyResponse.model_validate(key) for key in keys]  # unpaginated lists: a bare array
# error shape, produced by APIException + global handler:
# {"error": {"code": <HTTP status>, "message": ..., "status": <canonical status>, "details": [<ErrorInfo>]}}

# ❌ Bad - ad-hoc wrappers invented per route
return {"code": 0, "data": {...}, "msg": "ok"}
```

错误体和 `GET /health` 的结构、通用 reason、Cookie 名、请求 ID 头和链路追踪头是后端和前端的共享契约（`docs/api/contract.yaml`）。
这份文件与 `dexter-full`、`dexter-go` 及两个前端脚手架里的副本逐字节相同。 <!-- scaffold-only -->
`tests/test_shared_contract.py` 会拿实际响应对照它：往这些响应体里加字段、改通用 reason 的含义或状态，都要先改契约。
改了契约还要同步到其它仓库。 <!-- scaffold-only -->

契约还固定了几件容易各写各的事：

- 请求没通过校验（请求体、查询参数、路径参数）是 **400 / reason `INVALID_REQUEST`**，`message` 写明字段和原因；不用 FastAPI 默认的 422。
- 分页的查询参数是 `page` / `page_size`（`PageParamsDep`），响应外壳是 `{"list", "total", "page", "page_size"}`（`page_response`）；`list` 没有数据时是 `[]`。
- 可选功能的路径：API Key 管理在 `/api/v1/api-keys`、Passkey 在 `/api/v1/passkeys` 与 `/api/v1/auth/passkey`、MCP 在 `/mcp`（连同它的 OAuth 端点 `/oauth/*` 和两个 `/.well-known/oauth-*` 文档），要么整组提供，要么不提供，不能挂到别的前缀下。
- 没有值的字段不出现：响应里的可选字段没有值时省略，不返回 `null`；列表没有元素时是 `[]`。

```python
# ✅ Good - routers come from the shared factory, so every route omits fields that are None
from app.http.routing import api_router

router = api_router()

# ❌ Bad - a plain router serializes None as null; tests/test_api_contract.py rejects it
router = APIRouter()
```

### 请求 ID

```python
# ✅ Good - read the ID the middleware assigned; logs written during the request carry it automatically
from app.core.request_id import get_request_id

logger.info("Payment confirmed")  # record.extra["request_id"] is already set
await notifier.send(order_id, request_id=get_request_id())

# ❌ Bad - inventing a second ID, or formatting the request ID into messages by hand
logger.info(f"[{uuid.uuid4()}] Payment confirmed")
```

`RequestIDMiddleware` 必须最后注册（最外层，`tests/test_architecture.py` 守着每个服务），这样 CORS 预检和 CSRF 拒绝的响应也带 `X-Request-ID`。
未预期错误的处理器运行在中间件栈之外，新增这一类处理器时要像 `internal_exception_handler` 一样自己补响应头。

### 链路追踪

```python
# ✅ Good - pass the trace on when calling another service
from app.core.tracing import TRACE_HEADER, get_traceparent

await client.post(url, json=payload, headers={TRACE_HEADER: get_traceparent()})

# ✅ Good - work that is not an HTTP request opens a span; a failure is recorded without its message
from app.core.tracing import record_exception, start_span

with start_span("sync orders", attributes={"shop.id": shop_id}) as span:
    try:
        await sync_orders(shop_id)
    except Exception as e:
        record_exception(span, e)
        raise

# ✅ Good - a consumer joins the trace its producer put into the message
with start_span("process orders", kind=SpanKind.CONSUMER, traceparent=message.data.get(TRACE_HEADER)):
    ...

# ❌ Bad - a home-made ID or header name: other services and tracing tools cannot join it
headers = {"X-Trace": str(uuid.uuid4())}

# ❌ Bad - values in span attributes or names: spans leave the process
span.set_attribute("user.email", user.email)
span.record_exception(e)  # carries the exception message
```

`request_id` 标识一个服务里的一次请求，`trace_id` 标识跨服务的一条业务；日志里的 `trace_id` / `span_id` 在写日志时从当前 span 读出，不用手工传。
HTTP 请求的 span 由 FastAPI 自带的遥测产生（`app.core.tracing.http_telemetry`），不要再给路由手工包一层 span；轮询、探针这类不该进 trace 的代码用 `untraced()` 包起来。
span 的名字用低基数的东西（方法 + 路由模板、job ID），属性里不放请求体、请求头、查询串、SQL 参数、Redis 的 key / value、异常消息。

### Schema

```python
# ✅ Good - concise English copy on every field
class LoginRequest(BaseModel):
    username: str = Field(description="Username")
    password: str = Field(description="Password")
    totp_code: str | None = Field(default=None, description="TOTP code; optional when 2FA is disabled")
```


### OpenAPI 文案

OpenAPI 文案用英文，写在装饰器参数（`summary=` / `description=`）和 schema 的 `Field(description=...)` 里，描述业务动作不写实现细节；路由函数不写 docstring（避免与 `summary` 重复并泄漏进 OpenAPI description）。`tests/test_architecture.py` 有守护测试。改了接口跑 `make openapi` 重新导出定义，见 [改接口](../04-改接口.md)。

### URL 与分页

资源导向 URL，路由挂在 `/api/v1/<domain>/...`（如 `/api/v1/auth/login`），前缀是 `app/http/dependencies.py` 的 `API_PREFIX`；认证服务之外的服务，路径都在 `/api/v1/<服务名>/` 下（如 `/api/v1/example/me`），反向代理按这个前缀分流，`tests/test_architecture.py` 检查；过滤、排序用查询参数；分页用 `page`（从 1 开始）和 `page_size`（默认 20），在路由里用 `PageParamsDep`（`app/http/dependencies.py`）接收。`/health` 和 `/.well-known/jwks.json` 在根路径，不带版本前缀。API Key 管理挂在 `/api/v1/api-keys`（契约固定的路径），不放在 `/auth` 下。

`GET /health` 由 `create_api()` 给每个服务装上，响应结构是共享契约的一部分：新增依赖时在 `app/http/health.py` 加探针，响应结构保持原样。

### 认证与限流的接入

- 新挂到 `/api/v1` 下的 router 必须带上 `API_ROUTER_OPTIONS`（`app/http/dependencies.py`）：它挂着 `api` 限流与 429 响应定义，`tests/test_architecture.py` 检查每个服务的所有 `/api/v1` 路由，`tests/test_rate_limit.py` 验证运行期行为。认证服务发令牌的接口在路由装饰器里另加 `dependencies=[Depends(limit_auth_requests)]`（`services/auth/api/dependencies.py`）。
- 需要登录的路由用依赖认人，路由不自己验令牌：认证服务里用 `CurrentUser` 等（`services/auth/api/dependencies.py`），别的服务用内核的 `CurrentUserId`（`app/http/auth.py`，只给用户 ID）。认证服务的 service 里用 `verify_token()` 得到 `TokenClaims`。签发只走 `services/auth/security/tokens.py`，验签只走 `app/core/security/jwt.py`，PyJWT 只在这两处调用。
- 新增登录方式必须走 `AuthService.start_session()` 签发令牌，不要直接调 `create_access_token()`：本服务自己签的令牌如果不指向一个存活的会话，认证时一律 401。机制见 [会话与令牌](../../features/认证/01-会话与令牌.md)。

### MCP 工具

加工具就在 `services/auth/api/mcp/server.py` 的 `_add_tools()` 里加一个带 `@server.tool` 的函数，docstring 就是 agent 看到的说明：

- 用 `CallerDep` 拿已认证的用户和 service，**绝不从参数里读用户**。
- 工具的依赖用 `fastmcp.dependencies.Depends`，不用 FastAPI 的：只写 FastAPI 的 `Depends()`，FastMCP 会把它当成让 agent 填的参数。FastAPI 的依赖（认证、限流）对 `app.mcp()` 也都不生效。
- 不用自己兜异常：没料到的失败统一只回一句通用的话，原因进日志。要让 agent 看到原因时抛 `ToolError`，写它能据此行动的话。
- 结果是 `_ToolOutput` 的子类，可选字段带 `exclude_if=_has_no_value`：没有值的字段不出现、空列表是 `[]`、永远不带 secret 或哈希。不要用自定义序列化器去掉空字段，那样 agent 拿到的 `outputSchema` 里字段也没了。
- 工具改名会让调用它的 agent 全部失效。

机制见 [MCP 工具接口](../../features/MCP/01-工具接口.md)。
