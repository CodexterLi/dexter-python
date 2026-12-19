# 02 · OAuth 授权

> 状态：✅ 已上线
>
> 一句话：本服务自己就是 `/mcp` 的 OAuth 2.1 授权服务器（MCP 授权规范 2026-07-28 版）：只有公开客户端，授权码加 PKCE；用户在授权页点同意后，客户端拿到只能打开 `/mcp` 的令牌，一次授权就是用户的一个会话。

## 1. 现在长什么样

端点、参数和错误见 [api/MCP OAuth 授权](../../api/MCP/02-OAuth授权.md)；共享契约固定的名字（scope `mcp`、令牌类型、资源路径、`return_to`、PKCE 测试向量）在 `contract.yaml` 的 `x-contract.mcp-oauth`。
行为以 Go 后端脚手架的实现为准。 <!-- scaffold-only -->

### 开关与配置

- `MCP_ENABLED` 和 `MCP_OAUTH_ENABLED` 都打开（默认）时这些端点才存在。
- `MCP_OAUTH_ISSUER` 是 API 对外的基础地址（裸 origin，生产环境必须 https），资源标识是它加 `/mcp`。`MCP_OAUTH_LOGIN_URL` 是前端的登录页。
- 配置在启动时校验，配错了启动即失败。

### 客户端是谁

- 只有公开客户端：没有 client secret，没有动态注册端点。
- `MCP_OAUTH_CLIENTS` 里预先登记的永远优先，`client_id` 是 https 地址时也一样：用来把已知客户端钉在配置里写的回调地址上，或在抓不到文档的环境里放行它。
- 没登记、`client_id` 是 https 地址、`MCP_OAUTH_CLIENT_METADATA_DOCUMENTS` 打开时，把它当作 Client ID Metadata Document 去抓：只连公网地址（解析出的每个地址都要过检查，然后直接连那个地址，不走环境代理，开发环境也没有例外），不跟随重定向，5 秒、最多 5 KB。
- 抓到的文档校验后按 `Cache-Control: max-age` 缓存（夹在 5 分钟到 24 小时之间，没说是 1 小时），失败不缓存。抓不到（网络错误、超时、5xx、429）算暂时不可用，答 503；其它问题算 `invalid_client`。
- 回调地址只能是 https，或 `localhost`、`127.0.0.1`、`[::1]` 上的 http；必须和登记的完全一致，只有这三个回环主机不比端口。

### 授权

1. 浏览器到 `GET /oauth/authorize`。先看会话 Cookie（只认 Cookie；会话存储故障是 500，不是「没登录」）。没登录就带着整个授权请求的地址跳到登录页，此时客户端还没被解析，什么都不会去抓。
2. 客户端不存在、文档不合格、或 `redirect_uri` 不是它的：返回 HTML 错误页，绝不重定向。其它参数问题重定向回客户端，带 `error`。
3. 通过的请求按随机 ID 存进一次性挑战存储（10 分钟，绑定用户），渲染授权页。页面是纯服务端 HTML：客户端给的每个值都转义，不加载外部资源，禁止被嵌入 iframe，不缓存。
4. `POST /oauth/authorize` 取出请求：只能回答一次，而且只能由当初那个用户回答。同意就签发一次性的授权码（60 秒）并 303 回客户端，拒绝是 `access_denied`。这个表单受全局的跨源防护保护。

### 换令牌

- `POST /oauth/token` 收表单。带 `Authorization` 头、`client_secret` 或 `client_assertion` 一律 `invalid_client`（客户端都是公开的）。
- 授权码取出即作废，对错都只有一次机会；再核对客户端、回调地址、资源和 PKCE（S256）。
- refresh 走与浏览器会话同一套轮换（一次性、10 秒宽限、重放即结束会话），不重新解析客户端，只比令牌里的 `client_id`。
- 错误是 RFC 6749 的 `{"error", "error_description"}`，不是统一错误体；存储故障是 500 的统一错误体，绝不答成 `invalid_grant`。

### 令牌

- 同一个签名方和 `iss`；`token_type` 是 `mcp_access` / `mcp_refresh`，另带 `aud`（资源地址）、`client_id`、`scope`。
- 一次授权经开会话的入口开出，就是用户的一个会话，所以 `logout-all` 连它一起结束。
- 令牌类型不同、普通验签又拒绝带 `aud` 的令牌，所以授权令牌打不开普通接口，会话令牌也打不开 `/mcp`。

### 改它要小心

- 授权页不要加 CSP 的 `form-action`：浏览器会把它用到表单提交之后的重定向上，同意后就跳不回客户端。
- 令牌端点不计入 `auth` 限流：调用它的是程序，很多用户可能共用一个出口地址，也没有什么可猜的。`/oauth/authorize` 计入。

## 2. 数据模型与代码入口

| 表 / 模块 | 位置 | 说明 |
| --- | --- | --- |
| 授权、决定、换令牌、`/mcp` 认证 | `services/auth/services/oauth.py` | `OAuthService`；配置校验 `load_oauth_config` |
| 客户端解析与文档缓存 | `services/auth/services/oauth_clients.py` | |
| 抓取不可信地址 | `app/core/security/public_fetch.py` | 只连公网地址 |
| 路由与 HTML 页 | `services/auth/api/oauth/routes.py`、`services/auth/api/oauth/pages.py` | |
| 请求 / 响应模型 | `services/auth/schemas/oauth.py` | `AuthorizeQuery` 收集查询参数，缺项留给授权服务判断该返回错误页还是重定向 |
| 一次性挑战与文档缓存的 Redis key | `services/auth/redis_keys.py` | `AuthKeys` |
| 测试 | `tests/auth/test_oauth.py`、`tests/auth/test_oauth_clients.py` | 含两个方向的令牌隔离 |

## 3. 待办与进度

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| 授权服务器、预先登记的客户端、Client ID Metadata Document | ✅ | |

## 4. 关键决策

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 2026-11-25 | 本服务自己当授权服务器，不接外部的 | 未记录 |
| 2026-11-25 | 只有公开客户端，不做动态注册，用 Client ID Metadata Document 认客户端 | MCP 客户端不需要事先找运营登记；用户在授权页看到应用的名字和它的身份来源 |
| 2026-11-25 | 一次授权就是一个会话，走同一个开会话的入口 | 「登出所有设备」能连已授权的应用一起收回 |
| 2026-11-25 | 抓客户端文档只连公网地址，开发环境也不例外 | 防止借抓取访问内网（SSRF）；本地调试用预先登记的客户端 |

## 5. 变更史

| 日期 | 语义上变了什么 |
| --- | --- |
| 2026-11-25 | 加入 MCP 的 OAuth 2.1 授权服务器 |
| 2026-11-25 | 授权页上「当前账号」对钱包用户显示钱包地址，不再显示截短的用户名（两个钱包可能截短成同一个） |
