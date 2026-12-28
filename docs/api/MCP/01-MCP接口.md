# 01 · MCP 接口

> 给 AI agent 用的 Model Context Protocol 端点。请求和响应是 JSON-RPC 2.0，按 MCP 规范；HTTP 层面的定义见 [openapi.json](../客户端/openapi.json)。机制见 [工具接口](../../features/MCP/01-工具接口.md)。

## POST `/mcp`

给 AI agent 用的 Model Context Protocol 端点（streamable HTTP）。只在 `MCP_ENABLED`（默认 `true`）打开时存在，关闭时是 `404`。
它是系统路径，不带 `/api/v1` 前缀，但计入 `api` 限流。

- **无状态**：每个 POST 是一次完整的 JSON-RPC 2.0 往返，响应是 `application/json`（不是 SSE）；没有会话 ID，
  不需要先 `initialize`，任何实例都能处理任何请求。通知（没有 `id` 的消息）返回 `202`、没有响应体。只支持 POST，其它方法是 `405`。不提供 `subscriptions/listen`。
- **认证**只接受两种凭证：`X-Api-Key` + `X-Api-Secret`，或用户通过 OAuth 授权给客户端的 access token
  （`Authorization: Bearer`，见 [02-OAuth授权](02-OAuth授权.md)）。浏览器登录用的会话令牌在这里不被接受，Cookie 不读。
  请求里带了 `X-Api-Key` 就只按这把 key 判断：secret 不对是 `401`，即使同时带着有效的 token。
  凭证问题是 `401`（`UNAUTHENTICATED`；账号已停用也算），存储故障是 `500`。这些错误是本文档的统一错误体，不是 JSON-RPC 错误。
  没带凭证的 `401` 带 `WWW-Authenticate: Bearer resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp", scope="mcp"`，
  令牌被拒绝时是 `Bearer error="invalid_token", resource_metadata="…", scope="mcp"`；`MCP_OAUTH_ENABLED=false` 时只接受 API Key，也没有这个头。
- **请求头**：`Content-Type` 必须是 `application/json`（否则 `400`）；`Accept` 必须包含 `application/json`，按 MCP 规范写
  `application/json, text/event-stream`（不包含时 `406`）。这两种拒绝以及畸形的 JSON-RPC 消息由 MCP 传输层回答，
  响应体是 JSON-RPC 错误或纯文本，不是统一错误体。`initialize` 可以发（返回 `serverInfo` 等），但不是必须的。
- 工具永远以通过认证的那个用户的身份执行，不接受用参数指定用户。传了工具没有声明的参数，这次调用会被拒绝（`isError`，说明里指出是哪个参数），不会被忽略。

当前的工具（都是只读的，带 `readOnlyHint`，都不接受参数）：

| 工具 | 结果（`structuredContent`） |
| --- | --- |
| `get_current_user` | `{id, username, email?, wallet_address?, is_active, created_at}`：当前账号 |
| `list_api_keys` | `{"api_keys": [{id, name, key, is_active, expires_at?, last_used_at?, created_at}]}`：当前用户的 API Key，新的在前，永远不含 secret |

没有值的字段不出现，空列表是 `[]`。

用 MCP 客户端库对接最省事。手写 JSON-RPC 时：

```http
POST /mcp
X-Api-Key: dk_xxx
X-Api-Secret: ...
Content-Type: application/json
Accept: application/json, text/event-stream

{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_current_user", "arguments": {}}}
```

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "content": [{ "type": "text", "text": "{\"id\":\"0198f2b4-...\",...}" }],
    "structuredContent": { "id": "0198f2b4-6b00-7a11-8c42-1d5e7f9a0b21", "username": "alice", "is_active": true },
    "isError": false
  }
}
```

工具的结构化结果在 `result.structuredContent`，`result.content[0].text` 是同一份 JSON 的文本形式。
工具执行失败、参数不对或工具名不存在时 HTTP 仍是 `200`，`result.isError` 为 `true`，`content` 里是一句说明；执行失败时它是通用的，原因只在服务端日志里。
`tools/list` 返回每个工具的 `name`、`title`、`description`、`inputSchema`、`outputSchema` 和 `annotations`。
