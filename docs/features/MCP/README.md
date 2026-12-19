# MCP

给 AI agent 的 Model Context Protocol 端点 `POST /mcp`，以及为它发令牌的 OAuth 2.1 授权服务器，都属于认证服务 `services/auth`。端点和工具在 `services/auth/api/mcp/`，授权的路由和页面在 `services/auth/api/oauth/`，授权规则在 `services/auth/services/oauth.py` 和 `services/auth/services/oauth_clients.py`。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-工具接口](01-工具接口.md) | 无状态的 MCP 端点、两种凭证、工具怎么绑定用户 | ✅ 已上线 |
| [02-OAuth授权](02-OAuth授权.md) | 公开客户端的授权码 + PKCE、客户端元数据文档、只能打开 `/mcp` 的令牌 | ✅ 已上线 |
