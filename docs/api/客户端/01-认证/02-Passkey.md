# 02 · Passkey

> 认证接口的一篇，总览见 [README](README.md)。Passkey 是已有账号的另一种登录方式：用户先用别的方式登录，注册一个 passkey，之后就可以只用它登录。字段以 [openapi.json](../openapi.json) 为准；机制见 [Passkey](../../../features/认证/03-Passkey.md)。

- 请求体里的 `credential` 是浏览器的 `credential.toJSON()` 原样。
- 选项接口返回的 `publicKey` 原样交给 `PublicKeyCredential.parseCreationOptionsFromJSON()` / `parseRequestOptionsFromJSON()`。定义里它是一个不限结构的对象，下面给出它的样子。
- 每次仪式的 challenge 只能应答一次，默认 5 分钟内有效（`PASSKEY_CHALLENGE_TTL_SECONDS`）；无论成败，提交过就作废，要重新取选项。
- passkey 绑定在 `PASSKEY_RP_ID` 这个域名上，页面的源必须在 `PASSKEY_ORIGINS` 里。
- 任何响应里都不出现凭证材料（公钥、计数器）。

## POST `/api/v1/passkeys/registration/options`

取创建 passkey 的选项。需要登录。`publicKey` 的样子（示例，节选）：

```json
{
  "rp": { "id": "example.com", "name": "Dexter" },
  "user": { "id": "AZjytGsAehGMQh1ef5oLIQ", "name": "alice", "displayName": "alice" },
  "challenge": "m2Yb...",
  "pubKeyCredParams": [{ "type": "public-key", "alg": -7 }],
  "authenticatorSelection": { "residentKey": "required", "requireResidentKey": true, "userVerification": "preferred" },
  "excludeCredentials": [],
  "attestation": "none"
}
```

要求可发现凭证（`residentKey: required`）：登录时不指明用户，由 passkey 自己说明它属于谁。`user.id` 是用户 ID 的 16 个字节。用户已有的 passkey 列在 `excludeCredentials` 里，同一个认证器不会注册两次。

## POST `/api/v1/passkeys`

校验浏览器创建的凭证并存下来，答 `201`。需要登录。`name` 可选，最多 50 个字符，不填时是 `Passkey`。`last_used_at` 在第一次用它登录之前不出现。

| 状态码 | reason | 说明 |
| --- | --- | --- |
| 400 | `INVALID_REQUEST` | 请求体不合法；`credential` 不是 WebAuthn 注册响应；challenge 已过期或已提交过（`Passkey registration expired or already completed; start again`）；校验没过（`Passkey registration could not be verified`，具体原因只在服务端日志里） |
| 401 | `UNAUTHENTICATED` | 没登录 |
| 403 | `USER_INACTIVE` | 账号已停用 |
| 409 | `ALREADY_EXISTS` | 这个凭证已经注册过 |

## GET `/api/v1/passkeys`

列出当前用户的 passkey，新的在前，没有时是 `[]`。需要登录。

## DELETE `/api/v1/passkeys/{passkey_id}`

删除当前用户的一个 passkey，答 `204`，之后它不能再用来登录；已经开的会话不受影响。需要登录，只能删自己的。`passkey_id` 格式不合法答 `400`（`INVALID_REQUEST`），不存在或不属于当前用户答 `404`（`NOT_FOUND`）。

## POST `/api/v1/auth/passkey/options`

取用 passkey 登录的选项。不需要登录，受 `auth` 限流。`publicKey` 里 `allowCredentials` 为空：由用户在浏览器里选用哪个 passkey。

## POST `/api/v1/auth/passkey/login`

用 passkey 登录，受 `auth` 限流。成功后开一个新会话、设置两个 Cookie，与其它登录方式完全一样；响应里是用户 ID，账号有钱包地址时还有钱包地址。

| 状态码 | reason | 说明 |
| --- | --- | --- |
| 400 | `INVALID_REQUEST` | 请求体不合法，或 `credential` 不是 WebAuthn 登录响应 |
| 401 | `INVALID_CREDENTIALS` | challenge 已过期或已提交过（`Passkey challenge expired or already used; start again`）；校验没过（`Passkey could not be verified`：passkey 不存在或已删除、签名不对、页面的源或 RP 不对、签名计数器倒退；具体原因只在服务端日志里） |
| 403 | `USER_INACTIVE` | 账号已停用 |
| 429 | `RATE_LIMIT_EXCEEDED` | 超出限流额度 |
| 500 | `INTERNAL_ERROR` | 存储不可用。不会被答成 401 |
