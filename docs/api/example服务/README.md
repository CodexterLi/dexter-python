# example服务

> 调用方：开发者（这是业务服务的模板，没有生产部署）｜前缀：`/api/v1/example`｜鉴权：`access_token` Cookie 或 `Authorization: Bearer`，令牌由 auth 签发

[openapi.json](openapi.json) 是 `services/example` 的完整定义，由 `make openapi` 导出。本地 `make dev SERVICE=example PORT=8100` 后在 `http://localhost:8100/docs` 也能看。WebSocket 不在 OpenAPI 里，见 [01-WebSocket](01-WebSocket.md)。

它是业务服务的模板，加业务就复制它，步骤见 [代码规范](../../dev/01-代码规范/02-分层与目录.md#加一个服务)。

- 业务服务的接口都在 `/api/v1/<服务名>/` 下，反向代理按这个前缀把请求分给它。
- 认人用内核的 `CurrentUserId`：用 auth 的公钥验令牌，再查 Redis 确认会话还在，只拿到用户 ID。令牌无效或会话已结束答 401（带 `WWW-Authenticate: Bearer`），会话存储连不上答 500。
- `/api/v1/example/` 下的 HTTP 接口按通用规则限流（[按 IP 限流](../../features/限流/01-按IP限流.md)），WebSocket 不限流。
- `GET /health` 由内核给每个服务装上，见 [系统/01](../系统/01-健康检查与服务信息.md)。

## 篇目

| 篇 | 内容 |
| --- | --- |
| [01-WebSocket](01-WebSocket.md) | `/api/v1/example/ws` 与 `/api/v1/example/ws/broadcast` 的消息 |

## 接口一览

| 方法 | 路径 | 做什么 | 鉴权 |
| --- | --- | --- | --- |
| GET | `/api/v1/example/me` | 答 `{"user_id": ..., "message": "Hello, <user_id>"}`，问候语由 `EXAMPLE_GREETING` 配置 | 登录 |
| WS | `/api/v1/example/ws` | 心跳与回声 | 无 |
| WS | `/api/v1/example/ws/broadcast` | 单进程广播 | 无 |
| GET | `/health` | 健康检查，同所有服务 | 无 |
