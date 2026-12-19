# 02 · OAuth 授权

本服务自己就是 MCP 接口（`POST /mcp`）的 OAuth 2.1 授权服务器，按 MCP 授权规范（2026-07-28 版）实现，
MCP 客户端可以自己发现它、把用户带到授权页、拿到令牌。`MCP_ENABLED` 和 `MCP_OAUTH_ENABLED` 都打开（默认）时存在。
参数和响应的字段以 [openapi.json](../客户端/openapi.json) 为准（授权页和错误页是 HTML，不在定义里）；机制见 [OAuth 授权](../../features/MCP/02-OAuth授权.md)。

- 只有公开客户端：授权码 + PKCE（`S256`），没有 client secret；没有动态注册端点。
- scope 只有 `mcp`。资源标识（令牌的 `aud`）是 `<issuer>/mcp`，`<issuer>` 是配置项 `MCP_OAUTH_ISSUER`。
- 这些端点在根路径，全部计入 `api` 限流，`/oauth/authorize` 另外计入 `auth`。
- 接口约定固定的名字见 `contract.yaml` 的 `x-contract.mcp-oauth`。

## 发现

`/mcp` 在没有凭证时返回 `401`，带：

```text
WWW-Authenticate: Bearer resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp", scope="mcp"
```

### GET `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-protected-resource/mcp`

RFC 9728。两个路径返回同一份文档，带 `Cache-Control: public, max-age=300`：

```json
{
  "resource": "https://api.example.com/mcp",
  "authorization_servers": ["https://api.example.com"],
  "scopes_supported": ["mcp"],
  "bearer_methods_supported": ["header"]
}
```

### GET `/.well-known/oauth-authorization-server`

RFC 8414：

```json
{
  "issuer": "https://api.example.com",
  "authorization_endpoint": "https://api.example.com/oauth/authorize",
  "token_endpoint": "https://api.example.com/oauth/token",
  "response_types_supported": ["code"],
  "grant_types_supported": ["authorization_code", "refresh_token"],
  "code_challenge_methods_supported": ["S256"],
  "token_endpoint_auth_methods_supported": ["none"],
  "scopes_supported": ["mcp"],
  "authorization_response_iss_parameter_supported": true,
  "client_id_metadata_document_supported": true
}
```

没有 `registration_endpoint`。`client_id_metadata_document_supported` 跟随配置项 `MCP_OAUTH_CLIENT_METADATA_DOCUMENTS`。

## 客户端

| 方式 | `client_id` | 说明 |
| --- | --- | --- |
| 预先登记 | 配置里写的任意字符串，也可以是一个 https 地址 | `MCP_OAUTH_CLIENTS`；永远优先，不抓取任何东西 |
| Client ID Metadata Document | 客户端发布文档的 https 地址 | 服务端抓取并校验这份文档 |

Client ID Metadata Document 的要求：

- 地址：`https`，路径不是 `/`，不含 `.` / `..` 段，没有 fragment 和用户名密码，不指向本服务自己。
- 抓取：`GET`、`Accept: application/json`，不带 Cookie，不跟随重定向，5 秒超时，最多 5120 字节，状态码必须是 `200`；
  只连公网地址（回环、内网、链路本地、CGNAT、保留和文档网段一律拒绝，开发环境也没有例外：本地调试用预先登记的客户端）。
- 内容：JSON 对象，`client_id` 与抓取地址逐字符相同，`client_name` 和 `redirect_uris` 非空；不能带 `client_secret`；
  声明了 `token_endpoint_auth_method(s_supported)` 就必须含 `none`，声明了 `grant_types` / `response_types` 就必须含
  `authorization_code` / `code`。不认识的属性忽略，用不了的回调地址被丢掉（一个都不剩才算失败）。
- 缓存：按 `Cache-Control: max-age`，夹在 5 分钟到 24 小时之间，没说是 1 小时；失败不缓存。

回调地址（两种客户端一样）：只能是 `https://…`，或主机为 `localhost`、`127.0.0.1`、`[::1]` 的 `http://…`。
请求里的 `redirect_uri` 必须与登记的完全相同；只有这三个回环主机不比端口（RFC 8252）。

## GET `/oauth/authorize`

客户端把用户的浏览器带到这里。

参数：`response_type` 必须是 `code`；PKCE 必须是 `S256`；`state` 原样带回；`scope` 可选，只能是 `mcp`；`resource` 可选，只能是 `<issuer>/mcp`。

处理顺序：

1. 浏览器没有登录会话（只认会话 Cookie）：`302` 到 `MCP_OAUTH_LOGIN_URL?return_to=<本次授权请求的完整地址>`。
   登录页登录成功后要把浏览器带回 `return_to`。此时客户端还没有被解析，服务端什么都不会去抓。
2. 客户端不存在、它的文档不合格，或 `redirect_uri` 不是它登记的：返回 HTML 错误页（`400`），**不重定向**。
   文档暂时抓不到是 `503` 的错误页。
3. 其它参数不对：`302` 回 `redirect_uri`，带 `error`、`error_description`、`state`、`iss`。
   `error` 是 `unsupported_response_type`、`invalid_request`（PKCE 缺失或不是 S256）、`invalid_scope`、`invalid_target`。
4. 都通过：返回授权页（HTML），列出客户端的名字、它的身份来源（发布文档的站点，或「本服务的配置」）、
   回调地址的主机、当前登录的账号，以及「同意 / 拒绝」两个按钮。10 分钟内有效。

## POST `/oauth/authorize`

授权页的表单（`application/x-www-form-urlencoded`）：`request_id`、`decision`（`approve` 或 `deny`）。
每张授权页只能回答一次，而且只能由看到它的那个用户回答。跨源的提交被 CSRF 防护拒绝（`403`）。

| 结果 | 响应 |
| --- | --- |
| 同意 | `303` 到 `redirect_uri`，带 `code`、`state`、`iss` |
| 拒绝 | `303` 到 `redirect_uri`，带 `error=access_denied`、`error_description`、`state`、`iss` |
| 没有登录 | `401` 的 HTML 错误页 |
| `decision` 不对、请求已过期 / 已回答 / 不是这个用户的 | `400` 的 HTML 错误页 |

## POST `/oauth/token`

请求体是 `application/x-www-form-urlencoded`。客户端是公开的：不发 `client_secret`、`client_assertion`，也不带 `Authorization` 头。

- 用授权码换令牌（`grant_type=authorization_code`）：带上发起授权的 `client_id`、授权码、PKCE 的 `code_verifier`、与授权请求相同的 `redirect_uri`，`resource` 可选、只能是 `<issuer>/mcp`。授权码 60 秒内有效，只有一次机会，无论对错。
- 续期（`grant_type=refresh_token`）：带上令牌所属的 `client_id` 和 refresh token。refresh token 只能用一次；被换掉后 10 秒内再出现算并发续期，之后再出现会结束整个授权。

响应 `200`（带 `Cache-Control: no-store`）：

```json
{
  "access_token": "eyJ...",
  "token_type": "Bearer",
  "expires_in": 1800,
  "refresh_token": "eyJ...",
  "scope": "mcp"
}
```

错误体是 RFC 6749 的格式，不是统一错误体：

```json
{ "error": "invalid_grant", "error_description": "the authorization code is invalid, expired or already used" }
```

| 状态码 | `error` | 说明 |
| --- | --- | --- |
| 400 | `invalid_request` | 缺参数，或请求体不是表单 |
| 400 | `invalid_grant` | 授权码 / refresh token 无效、过期、用过，客户端或回调地址对不上，PKCE 不对，用户已停用 |
| 400 | `invalid_target` | `resource` 不是本服务的 MCP 接口 |
| 400 | `unsupported_grant_type` | 其它 `grant_type` |
| 401 | `invalid_client` | 客户端不存在或它的文档不合格；或请求试图做客户端认证 |
| 503 | `temporarily_unavailable` | 客户端的文档暂时抓不到 |
| 429 / 500 | — | 限流、服务端故障：统一错误体 |

## 令牌

与登录令牌同一个签名方、同一个 `iss`，公钥同样在 `/.well-known/jwks.json`。

| claim | 说明 |
| --- | --- |
| `token_type` | `mcp_access` 或 `mcp_refresh` |
| `aud` | `<issuer>/mcp` |
| `sub` / `sid` | 用户 ID / 这次授权的会话 ID |
| `client_id` / `scope` | 被授权的客户端 / `mcp` |
| `jti` | 只有 refresh token 带 |

- access token 的有效期是 `ACCESS_TOKEN_EXPIRE_MINUTES`，refresh token 是 `REFRESH_TOKEN_EXPIRE_DAYS`。
- 这些令牌只能打开 `/mcp`：普通接口不接受它们，`/mcp` 也不接受登录用的会话令牌。
- 一次授权就是用户的一个会话：`POST /api/v1/auth/logout-all` 会连同它一起结束，令牌随即失效。
