# 01 · WebSocket

> example 服务的两个 WebSocket 入口，在 `/api/v1/example/` 下，不需要认证，不限流。消息都是 JSON 对象，用 `type` 区分。机制和限制见 [WebSocket](../../features/实时通信/01-WebSocket.md)。

- 客户端 60 秒没有发任何消息时，服务端发一条 `{"type": "ping"}`；连接不会因此断开。
- 在线人数（`connectionCount`）算的是本进程里两个入口的连接总数；多副本部署时各副本各算各的。

## WS `/api/v1/example/ws`

连接成功后服务端发送：

```json
{ "type": "welcome", "message": "Welcome to the WebSocket service!", "connectionCount": 1 }
```

| 客户端发 | 服务端回 |
| --- | --- |
| `{"type": "ping"}` | `{"type": "pong"}` |
| `{"type": "message", "content": "hello"}` | `{"type": "echo", "content": "hello"}` |
| 其它 `type` | `{"type": "error", "message": "Unknown message type: <type>"}` |

## WS `/api/v1/example/ws/broadcast`

连接成功后服务端发送 `{"type": "welcome", "message": "Connected to the broadcast channel", "connectionCount": n}`，并向本进程的所有连接广播一条 `{"type": "broadcast", "content": "A new user joined, currently online: n"}`。

| 客户端发 | 服务端做什么 |
| --- | --- |
| `{"type": "ping"}` | 回 `{"type": "pong"}` |
| `{"type": "message", "content": "hello everyone"}` | 向本进程的所有连接广播 `{"type": "broadcast", "content": "hello everyone"}` |
| 其它 `type` | 忽略，不回 |

断开时服务端广播 `{"type": "broadcast", "content": "A user left, currently online: n"}`。
