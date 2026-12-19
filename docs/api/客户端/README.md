# 客户端

> 调用方：浏览器前端、SDK、脚本｜前缀：`/api/v1`｜鉴权：`access_token` Cookie 或 `Authorization: Bearer`

[openapi.json](openapi.json) 是认证服务 `services/auth` HTTP 接口的完整定义，由 `make openapi` 从代码导出，字段只在那里有一份。它是整个 auth 服务的导出，也包含 [MCP](../MCP/) 和 [系统](../系统/) 两个包的路径。

## 篇目

| 篇 | 内容 |
| --- | --- |
| [01-认证/](01-认证/README.md) | 登录、续期、登出、当前用户、创建用户；钱包登录、Passkey、TOTP、API Key |

## 接口一览

| 方法 | 路径 | 做什么 | 鉴权 |
| --- | --- | --- | --- |
| POST | `/api/v1/auth/login` | 密码登录 | 无 |
| POST | `/api/v1/auth/refresh` | 用 `refresh_token` Cookie 换新令牌（旧的作废） | refresh Cookie |
| POST | `/api/v1/auth/logout` | 结束当前会话，清除 Cookie | 无 |
| POST | `/api/v1/auth/logout-all` | 结束当前用户的全部会话 | 登录 |
| POST | `/api/v1/auth/register` | 创建有密码的用户 | 超级管理员 |
| GET | `/api/v1/auth/me` | 当前用户 | 登录 |
| POST | `/api/v1/auth/wallet/nonce` | 取钱包登录要签名的消息 | 无 |
| POST | `/api/v1/auth/wallet/login` | 钱包登录，首次登录自动建账号 | 无 |
| POST | `/api/v1/auth/passkey/options` | 取 passkey 登录选项 | 无 |
| POST | `/api/v1/auth/passkey/login` | passkey 登录 | 无 |
| POST | `/api/v1/passkeys/registration/options` | 取创建 passkey 的选项 | 登录 |
| POST | `/api/v1/passkeys` | 注册 passkey | 登录 |
| GET | `/api/v1/passkeys` | 列出 passkey | 登录 |
| DELETE | `/api/v1/passkeys/{passkey_id}` | 删除 passkey | 登录 |
| POST | `/api/v1/auth/totp/setup` | 生成 TOTP secret | 登录 |
| POST | `/api/v1/auth/totp/verify` | 验证并打开两步验证 | 登录 |
| POST | `/api/v1/auth/totp/disable` | 关闭两步验证 | 登录 |
| POST | `/api/v1/api-keys` | 创建 API Key（`secret` 只返回这一次） | 登录 |
| GET | `/api/v1/api-keys` | 列出 API Key | 登录 |
| PUT | `/api/v1/api-keys/{api_key_id}/revoke` | 吊销 API Key | 登录 |
| DELETE | `/api/v1/api-keys/{api_key_id}` | 删除 API Key | 登录 |
