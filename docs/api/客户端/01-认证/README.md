# 01 · 认证

> 登录、续期、登出、当前用户、创建用户。请求和响应的字段以 [openapi.json](../openapi.json) 为准，这里只写调用之后会发生什么和各种失败。错误体、限流和通用的 reason 见 [api/README](../../README.md#通用约定)。

## 篇目

这一篇写会话和密码登录，其余分篇：

| 篇 | 内容 |
| --- | --- |
| [01-钱包登录](01-钱包登录.md) | 取 Sign-In with Ethereum 消息、钱包签名登录 |
| [02-Passkey](02-Passkey.md) | 注册、列出、删除 passkey，用 passkey 登录 |
| [03-TOTP与APIKey](03-TOTP与APIKey.md) | 两步验证的开关、API Key 的管理 |

## 会话

所有登录方式（密码、钱包、passkey）成功后都一样：开一个新会话，设置 `access_token` 和 `refresh_token` 两个 HttpOnly Cookie。机制见 [会话与令牌](../../../features/认证/01-会话与令牌.md)。

- 需要登录的接口接受 `Authorization: Bearer <access_token>` 或 `access_token` Cookie，两者都有时先看头。
- `refresh_token` 只用于 `POST /api/v1/auth/refresh`，不能当访问令牌。
- 会话在这些情况下结束，结束后它的两个令牌立即失效：`logout`、`logout-all`、同一个 refresh token 被用了两次、超过 refresh token 的有效期（默认 7 天）没有续期。
- 只拿公钥验签的其它服务看不到登出，一个已登出的 access token 在它们那里一直有效到过期（默认 30 分钟）。
- 查不到会话是 401；会话存储不可用是 500，不是 401：登录态可能仍然有效，客户端不应因此丢弃它。
- 资源 ID 都是 UUID 字符串（UUIDv7，按创建时间有序）。

## POST `/api/v1/auth/login`

密码登录，受 `auth` 限流。`totp_code` 只在账号开了两步验证时必填。成功后设置两个 Cookie，响应体里只有令牌类型和 access token 的有效秒数。

| 状态码 | 说明 |
| --- | --- |
| 400 | 账号开了两步验证而没带 `totp_code` |
| 401 | 用户名、密码或验证码不对；账号已停用 |
| 429 | 超出 `auth` 或 `api` 限流额度 |

400 和 401 现在由 `HTTPException` 产生，reason 是通用的 `INVALID_REQUEST` / `UNAUTHENTICATED`，`message` 是服务端的原始说明。

## POST `/api/v1/auth/refresh`

续期：用 `refresh_token` Cookie 换同一会话的一对新令牌，通过 `Set-Cookie` 下发。refresh token 只从 Cookie 读，access token 不能用来续期。受 `auth` 限流。

refresh token 只能用一次：

- 续期成功后旧的作废，会话顺延一个 refresh token 有效期。
- 被替换后 10 秒内再次提交旧的，算并发续期（两个标签页同时刷新、请求重试），照样 200，拿到同一个会话当前的令牌。
- 10 秒之后旧的再出现，说明它被复制过：整个会话结束，新旧令牌一起失效，各方都要重新登录。

| 状态码 | 说明 |
| --- | --- |
| 401 | reason `INVALID_TOKEN`（没有 Cookie 时是 `UNAUTHENTICATED`）：令牌无效或已过期；已被换掉；会话不存在（已过期、已登出，或令牌是别的后端签发的）；用户不存在或已停用 |
| 429 | 超出 `auth` 或 `api` 限流额度 |
| 500 | 会话存储不可用；登录态可能仍然有效，稍后重试 |

## POST `/api/v1/auth/logout`

结束当前会话并清除两个认证 Cookie，答 `204`。

- 不要求登录：会话从 `refresh_token` / `access_token` Cookie 认出，没有 `access_token` Cookie 时也看 `Authorization: Bearer`。
- 令牌已过期、缺失或无效时照样 `204`，只清 Cookie；不指向本服务任何会话的令牌（例如别的后端签发的）被忽略。
- 会话存储不可用时答 `500`（会话没有被结束），Cookie 仍然被清除。

## POST `/api/v1/auth/logout-all`

结束当前用户的全部会话（所有设备、所有浏览器、已授权的 MCP 客户端），并清除本次请求的认证 Cookie，答 `204`。需要登录。

| 状态码 | 说明 |
| --- | --- |
| 401 | 没登录 |
| 500 | 会话存储不可用：没有会话被结束，Cookie 也不清除 |

## POST `/api/v1/auth/register`

创建一个有密码的用户，答 `201` 和用户信息。需要当前用户是超级管理员。用户名 3–50 个字符、邮箱合法、密码至少 8 个字符（校验失败是 400 `INVALID_REQUEST`）。

| 状态码 | 说明 |
| --- | --- |
| 400 | 字段不合法；用户名或邮箱已被占用 |
| 401 | 没登录 |
| 403 | 当前用户不是超级管理员；账号已停用（`USER_INACTIVE`） |

## GET `/api/v1/auth/me`

当前用户的信息。需要登录；账号已停用答 403 `USER_INACTIVE`。
