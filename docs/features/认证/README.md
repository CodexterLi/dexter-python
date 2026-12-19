# 认证

管「这是谁」：会话内核（开会话、签令牌、认证请求、续期、登出），加上几种证明身份的办法：密码（可加 TOTP）、钱包签名、passkey，以及给程序用的 API Key。这些都在认证服务 `services/auth` 里，它是唯一签发令牌的服务：领域服务在 `services/auth/services/`，签令牌、密码、签名这类机制在 `services/auth/security/`，路由在 `services/auth/api/routes/auth/`、`services/auth/api/routes/passkeys.py`、`services/auth/api/routes/api_keys.py`。验签和「当前用户是谁」是内核的，每个服务都用：`app/core/security/jwt.py`、`app/http/auth.py`。MCP 客户端的 OAuth 授权规则也在 `services/auth/services/` 下，文档在 [MCP](../MCP/) 域。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-会话与令牌](01-会话与令牌.md) | 会话、令牌的签发与校验、续期、登出、签名密钥 | ✅ 已上线 |
| [02-钱包登录](02-钱包登录.md) | EIP-4361 钱包签名登录，首次登录自动建账号 | ✅ 已上线 |
| [03-Passkey](03-Passkey.md) | 已有账号注册 passkey，之后只凭它登录 | ✅ 已上线 |
| [04-APIKey](04-APIKey.md) | 给程序用的 key 与 secret，目前只有 `/mcp` 接受 | ✅ 已上线 |
| [05-密码登录与TOTP](05-密码登录与TOTP.md) | 用户名密码登录、超级管理员建账号、两步验证 | ✅ 已上线 |
