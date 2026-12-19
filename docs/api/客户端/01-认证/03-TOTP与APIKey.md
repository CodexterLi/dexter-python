# 03 · TOTP 与 API Key

> 认证接口的一篇，总览见 [README](README.md)。字段以 [openapi.json](../openapi.json) 为准；机制见 [密码登录与 TOTP](../../../features/认证/05-密码登录与TOTP.md) 和 [API Key](../../../features/认证/04-APIKey.md)。这里的接口都需要登录，账号已停用答 403 `USER_INACTIVE`。

## TOTP

| 方法 | 路径 | 调用之后 |
| --- | --- | --- |
| POST | `/api/v1/auth/totp/setup` | 生成新的 secret 并存下（覆盖之前的），返回 secret 和给认证器 App 用的 `otpauth://` 地址。两步验证还没打开 |
| POST | `/api/v1/auth/totp/verify` | 用存下的 secret 校验 6 位验证码，对了就打开两步验证，返回当前用户信息 |
| POST | `/api/v1/auth/totp/disable` | 关闭两步验证并清掉 secret，返回当前用户信息。不要求验证码 |

- `verify`：还没 `setup` 过、或验证码不对答 400；`totp_code` 不是 6 个字符也是 400。
- `disable`：两步验证没开时答 400。
- 打开之后，[密码登录](README.md#post-apiv1authlogin) 要带 `totp_code`。

## API Key

API Key 目前只有 `POST /mcp` 接受（`X-Api-Key` + `X-Api-Secret`），见 [MCP 接口](../../MCP/01-MCP接口.md)。`/api/v1` 下的接口不接受它。

### POST `/api/v1/api-keys`

创建一把 API Key，答 `201`。明文 `secret` 只在这个响应里出现一次，之后再也拿不到。`expires_in` 是秒数，不给就永不过期。

### GET `/api/v1/api-keys`

列出当前用户的 API Key，新的在前，没有时是 `[]`。不含 secret。`expires_at`（永不过期时）和 `last_used_at`（从未用过时）没有值就不出现。

### PUT `/api/v1/api-keys/{api_key_id}/revoke`

吊销：这把 key 不能再用，记录还在，列表里 `is_active` 变成 `false`。答 `204`。

### DELETE `/api/v1/api-keys/{api_key_id}`

删除这把 key 的记录，答 `204`。

吊销和删除都只能操作自己的 key：`api_key_id` 格式不合法答 `400`（`INVALID_REQUEST`），不存在或不属于当前用户答 `404`。
