# MCP

> 调用方：AI agent、MCP 客户端｜前缀：根路径（`/mcp`、`/oauth/*`、`/.well-known/oauth-*`）｜鉴权：`/mcp` 要 API Key 或 OAuth 授权令牌；授权端点见各篇

HTTP 层面的字段在认证服务的 [openapi.json](../客户端/openapi.json) 里；`/mcp` 里跑的是 JSON-RPC，按 MCP 规范。`MCP_ENABLED` 关掉时这个包的接口都不存在，`MCP_OAUTH_ENABLED` 关掉时只剩 `/mcp`（只接受 API Key）。

## 篇目

| 篇 | 内容 |
| --- | --- |
| [01-MCP接口](01-MCP接口.md) | `POST /mcp`：认证、请求头、工具与结果 |
| [02-OAuth授权](02-OAuth授权.md) | 发现、客户端、授权页、令牌端点、令牌 |

## 接口一览

| 方法 | 路径 | 做什么 | 鉴权 |
| --- | --- | --- | --- |
| POST | `/mcp` | MCP 端点（JSON-RPC） | API Key 或 OAuth 授权令牌 |
| GET | `/.well-known/oauth-protected-resource`、`/.well-known/oauth-protected-resource/mcp` | 哪个授权服务器管 `/mcp`（RFC 9728） | 无 |
| GET | `/.well-known/oauth-authorization-server` | 授权服务器的说明（RFC 8414） | 无 |
| GET | `/oauth/authorize` | 授权页（HTML） | 会话 Cookie |
| POST | `/oauth/authorize` | 回答授权页 | 会话 Cookie |
| POST | `/oauth/token` | 用授权码或 refresh token 换令牌（表单，错误按 RFC 6749） | 无（公开客户端） |
