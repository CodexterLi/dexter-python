# api · 接口文档

按**调用方**分包：一个包是一类调用方，有自己的前缀和鉴权方式。

- 增、改、删任何接口，都要在同一次改动里更新这里：重新导出定义（`make openapi`），再改对应包里的 md。没更新算没做完。步骤见 [改接口](../dev/04-改接口.md)。
- 导出的 OpenAPI 定义是字段的唯一出处；md 只写它表达不了的：调用之后会发生什么、顺序、幂等、省略和 `null` 的区别、各种失败。字段表不手写。
- 通用约定只在下面写一次，各篇不重复。

## 通用约定

### 基本

- Base URL：每个服务一个进程，本地 `make dev` 起的 auth 在 `http://localhost:8000`，其它服务用 `make dev SERVICE=<名字> PORT=<端口>` 起在别的端口；生产环境同一个域名，traefik 按路径前缀分给各服务。auth 的业务接口在 `/api/v1/*`，`/.well-known/*`、`/mcp`、`/oauth/*` 在根路径；其它服务的接口（含 WebSocket）都在 `/api/v1/<服务名>/` 下；每个服务都有根路径的 `/health`。
- 请求和响应是 `application/json`（OAuth 的令牌端点和授权页的表单除外），字段用 snake_case。
- 时间是 ISO-8601，带时区。资源 ID 是 UUID 字符串（UUIDv7，按创建时间有序）。

### 认证

| 方式 | 怎么带 | 用在哪 |
| --- | --- | --- |
| 登录令牌 | `access_token` HttpOnly Cookie，或 `Authorization: Bearer <token>`（两者都有时先看头） | `/api/v1` 下需要登录的接口，所有服务都认 auth 签发的同一个令牌 |
| API Key | `X-Api-Key: <key>` 加 `X-Api-Secret: <secret>` | 只有 `/mcp` |
| OAuth 授权令牌 | `Authorization: Bearer <token>` | 只有 `/mcp`，见 [MCP](MCP/) |

浏览器优先用 Cookie：登录接口直接写 Cookie，前端不用碰令牌。令牌的格式和验签方法见 [系统/02-验签公钥与令牌格式](系统/02-验签公钥与令牌格式.md)，会话的规则见 [客户端/01-认证](客户端/01-认证/README.md#会话)。

### 响应格式

- 成功直接返回业务对象，不包一层 `data`。不分页的列表直接返回数组。
- 分页列表的查询参数是 `page`（从 1 开始）和 `page_size`（默认 20），响应外壳是 `{"list": [], "total": 0, "page": 1, "page_size": 20}`，`list` 没有数据时是 `[]`。
- 可选字段没有值时不出现在响应里，不会是 `null`；客户端把它们当可选字段处理。

### 错误

所有失败都是同一个结构（包括未知路由、校验失败和未预期的服务端错误），按 Google 的 API 错误模型（AIP-193）：

```json
{
  "error": {
    "code": 404,
    "message": "Passkey not found",
    "status": "NOT_FOUND",
    "details": [
      {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": "NOT_FOUND",
        "domain": "dexter"
      }
    ]
  }
}
```

- `code` 是 HTTP 状态码，与响应状态行一致。
- `status` 是规范状态名（google.rpc.Code，和 gRPC 的状态码是同一套），如 `NOT_FOUND`。
- `details` 里总有且只有一个 `ErrorInfo`，它的 `reason` 是具体原因的稳定名字（UPPER_SNAKE_CASE），`domain` 固定是 `dexter`。**客户端按 `reason` 做分支和查翻译表**；reason 一经发布不改名、不复用。
- `message` 是给开发者看的英文说明，同一个 reason 下会随具体情况变化，不要拿它当 key，也不要直接展示给终端用户。
- 请求没通过校验（请求体、查询参数或路径参数不合法）返回 `400`、reason `INVALID_REQUEST`，`message` 里列出字段和原因，例如 `body.username: Field required`。不使用 422。
- 例外：OAuth 的令牌端点用 RFC 6749 的错误格式，见 [MCP/02-OAuth授权](MCP/02-OAuth授权.md)；`/mcp` 里的 JSON-RPC 错误按 MCP 规范。

通用的 reason（由 `contract.yaml` 的 `x-contract.errors` 固定）：

| reason | status | HTTP | 含义 |
| --- | --- | --- | --- |
| `INVALID_REQUEST` | `INVALID_ARGUMENT` | 400 | 请求不合法（含校验失败） |
| `UNAUTHENTICATED` | `UNAUTHENTICATED` | 401 | 未认证：缺少、无效或过期的凭证 |
| `PERMISSION_DENIED` | `PERMISSION_DENIED` | 403 | 无权限（含跨源写请求被拒） |
| `NOT_FOUND` | `NOT_FOUND` | 404 | 资源或路由不存在 |
| `ALREADY_EXISTS` | `ALREADY_EXISTS` | 409 | 资源已存在 |
| `RATE_LIMIT_EXCEEDED` | `RESOURCE_EXHAUSTED` | 429 | 请求过于频繁（限流），`Retry-After` 头是要等的秒数 |
| `INTERNAL_ERROR` | `INTERNAL` | 500 | 服务端错误；`message` 是通用说法，不带原因 |

本后端另外的 reason：

| reason | status | HTTP | 含义 |
| --- | --- | --- | --- |
| `INVALID_CREDENTIALS` | `UNAUTHENTICATED` | 401 | 登录被拒绝（钱包登录的消息或签名不对、Passkey 校验没过）；`message` 说明是哪一种 |
| `INVALID_TOKEN` | `UNAUTHENTICATED` | 401 | refresh token 无效、已用过，或它的会话已结束 |
| `USER_INACTIVE` | `PERMISSION_DENIED` | 403 | 账号已停用 |

只带 HTTP 状态码的错误（框架自己的 405、413 等）：`code` 保留真实状态码，`status` 按 Google 的 HTTP 映射取（503 `UNAVAILABLE`、504 `DEADLINE_EXCEEDED`、501 `UNIMPLEMENTED`，其余 4xx 是 `INVALID_ARGUMENT`、5xx 是 `INTERNAL`），`reason` 是状态短语的大写蛇形，例如 405 是 `METHOD_NOT_ALLOWED`。

### 限流

按客户端 IP 计数，两条规则各算各的：

| 规则 | 范围 | 默认额度 |
| --- | --- | --- |
| `api` | `/api/v1` 下的全部接口，加上 `/mcp` 和 OAuth 的各个端点 | 每分钟 600 次 |
| `auth` | 发令牌的接口：密码登录、钱包 nonce、钱包登录、Passkey 登录的两个接口、续期、`GET` / `POST /oauth/authorize`（同时也计入 `api`） | 每分钟 20 次 |

超出时返回 `429`、reason `RATE_LIMIT_EXCEEDED`，`Retry-After` 头是当前窗口还剩的秒数（至少 1），`message` 是 `Too many requests, retry later`。`/health`、`/.well-known/jwks.json` 和 WebSocket 不限流。额度由配置决定（`RATE_LIMIT_*`）。限流器不可用或在 200 毫秒内没有应答时，请求照常放行。机制见 [按 IP 限流](../features/限流/01-按IP限流.md)。

### 跨源

- 浏览器发起的跨源写请求（POST / PUT / PATCH / DELETE）只有来源在 `CORS_ORIGINS` 里才放行，否则返回 403（reason `PERMISSION_DENIED`）；前端不需要也不发送 CSRF token。同源请求、不带 `Origin` 的非浏览器客户端不受影响。见 [跨源防护](../features/接口约定/02-跨源防护.md)。
- 跨源的浏览器代码可以读到 `Retry-After` 和 `X-Request-ID` 两个响应头（`Access-Control-Expose-Headers`）。

### 请求 ID 与链路追踪

- 每个响应都带 `X-Request-ID` 头：请求里带了格式合法的同名头（1–64 位字母、数字、`-`、`_`、`.`）就沿用，否则由服务端生成；它和服务端日志里的 `request_id` 一致，报问题时带上它。
- 请求带了合法的 `traceparent` 头（W3C Trace Context）就加入那条 trace，否则新开一条；日志里的 `trace_id` 是其中的 trace-id。打开遥测（`TELEMETRY_ENABLED`）后，每个请求是这条 trace 里的一个 span，`/health` 除外。

### 共享契约

[`contract.yaml`](contract.yaml) 把后端和前端共同遵守、必须稳定的那部分约定写成机器能读的形式：错误体与健康检查的结构、错误模型与通用 reason、Cookie 名、请求 ID 头、链路追踪头、校验失败的回答方式、限流的回答方式、分页参数与外壳、没有值的字段不出现、可选功能（API Key、Passkey、MCP）的路径、令牌的签名方式与字段、会话与登出、钱包登录的消息格式，以及它列出的认证路径。
它是各后端脚手架（`dexter-full`、`dexter-go`、`dexter-python`）共同遵守的约定，两个前端脚手架 `dexter-vite`、`dexter-frontend` 按它对接；这五个仓库里的副本逐字节相同。 <!-- scaffold-only -->

- `tests/test_shared_contract.py`（`make test`）检查本仓库与它一致：共有的路径都在生成的 OpenAPI 里；错误体与健康检查的响应符合它的 schema；错误模型（domain、`ErrorInfo` 的类型、每个通用 reason 的规范状态与 HTTP 状态码，双向核对）、Cookie 名、请求 ID 头、链路追踪头、路由前缀与代码常量一致；校验失败的状态码与 reason、分页参数与外壳、可选功能的路径（API Key、Passkey、MCP 连同它的 OAuth 端点：要么整组提供、要么不提供）符合约定；MCP 授权的名字与代码常量一致、PKCE 测试向量能验过；令牌的算法、claim 名、令牌类型与代码常量一致，并能验过契约里每个实现签出的测试令牌；钱包登录消息按契约生成后与测试向量逐字节相同、签名能验过；被限流的响应是 429 加契约里的 reason。
- `make contract-check` 比较同级目录下另外四个仓库（`dexter-full`、`dexter-go`、`dexter-vite`、`dexter-frontend`）的副本。 <!-- scaffold-only -->
- 改它时改一份、原样拷到其它四个仓库，再让每个仓库的测试通过，见 [改接口](../dev/04-改接口.md)。 <!-- scaffold-only -->
<!-- project-only: - 改它就是改对外契约：同一次改动里改代码和前端，让契约测试通过，见 [改接口](../dev/04-改接口.md)。 -->

## 清点

| 服务 | 接口定义 | 怎么来的 |
| --- | --- | --- |
| 认证服务（`services/auth/`） | [客户端/openapi.json](客户端/openapi.json) | `make openapi` 从代码导出，导出时打开 `MCP_ENABLED` 和 `MCP_OAUTH_ENABLED`。它包含 auth 的全部 HTTP 路由，也就包含 [MCP](MCP/) 和 [系统](系统/) 两个包的路径 |
| 模板服务（`services/example/`） | [example服务/openapi.json](example服务/openapi.json) | 同上 |

WebSocket 不在 OpenAPI 里，手写在 [example服务/01-WebSocket](example服务/01-WebSocket.md)。FastAPI 自带的 `/docs`、`/redoc`、`/openapi.json` 不是代码里注册的路由，写在 [系统/01](系统/01-健康检查与服务信息.md)。

代码里一共注册了 35 条路由：内核给每个服务装的 2 条（`/health`、`/scalar`），auth 30 条 HTTP，模板服务 1 条 HTTP 和 2 条 WebSocket；每一条在这个目录下都有着落（2026-12-19 用 `docs.py routes` 数的，会随代码变）。

## 包

| 包 | 调用方 | 前缀 | 鉴权 |
| --- | --- | --- | --- |
| [客户端/](客户端/) | 浏览器前端、SDK、脚本 | `/api/v1` | Cookie 或 Bearer 的登录令牌 |
| [MCP/](MCP/) | AI agent、MCP 客户端 | `/mcp`、`/oauth/*`、`/.well-known/oauth-*` | API Key 或 OAuth 授权令牌 |
| [系统/](系统/) | 负载均衡与探针、只拿公钥验签的其它服务、开发者 | 根路径 | 无 |
| [example服务/](example服务/) | 开发者 | `/api/v1/example` | Cookie 或 Bearer 的登录令牌（WebSocket 无） |
