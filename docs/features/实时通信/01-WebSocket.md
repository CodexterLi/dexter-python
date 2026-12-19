# 01 · WebSocket

> 状态：✅ 已上线
>
> 一句话：example 服务的两个不认身份的 WebSocket 入口：`/api/v1/example/ws` 做心跳和回声，`/api/v1/example/ws/broadcast` 把消息广播给本进程里所有连在广播频道上的连接。连接只保存在进程内存里。

## 1. 现在长什么样

消息格式见 [api/example服务 WebSocket](../../api/example服务/01-WebSocket.md)，产品层面的能力和限制见 [实时通信](../../product/03-实时通信.md)。下文的 `/ws`、`/ws/broadcast` 都在 `/api/v1/example/` 下。

- 它们是业务服务模板 `services/example` 的一部分，跑在 example 的 API 进程里；auth 不提供 WebSocket。
- 两个入口都不认身份，不限流，也不经过跨源防护（它只管 HTTP 请求）。
- 一个进程里只有一张连接表，`/ws` 和 `/ws/broadcast` 的连接都在里面：欢迎消息里的在线人数算的是两个入口的连接总数，广播也发给表里的每一个连接，包括连在 `/ws` 上的。
- 客户端 60 秒没有发任何消息，服务端主动发一条 `ping`；连接不会因此断开。
- 广播时发送失败的连接从表里移除。
- `/ws` 收到不认识的类型回一条 `error`，`/ws/broadcast` 直接忽略。

### 边界

- 连接只在进程内存里：多副本部署时，广播不会跨进程，一个副本上的用户收不到另一个副本上发出的广播。
- 连接没有绑定用户，所以也没有个人频道。

这两点是已知的、现在决定不处理的问题，见 [todo 的 13](../../todo/13-WebSocket不认身份且不跨进程.md)。

## 2. 数据模型与代码入口

| 表 / 模块 | 位置 | 说明 |
| --- | --- | --- |
| 路由与连接表 | `services/example/api/websocket.py` | |
| 挂载 | `services/example/main.py` | 和 HTTP 路由一起交给 `create_api()` |

## 3. 待办与进度

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| 连接、心跳、回声、单进程广播 | ✅ | |

## 4. 关键决策

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 未记录 | 连接保存在进程内存 | 未记录 |

## 5. 变更史

| 日期 | 语义上变了什么 |
| --- | --- |
| 2026-12-19 | 从主应用的根路径 `/ws`、`/ws/broadcast` 搬到模板服务 example 的 `/api/v1/example/ws`、`/api/v1/example/ws/broadcast` |
