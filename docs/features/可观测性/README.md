# 可观测性

请求 ID、链路追踪、遥测导出、日志里的 ID 字段，以及健康检查。都是内核的机制，由 `create_api()`、`create_worker()` 装在每个服务上。代码在 `app/core/request_id.py`、`app/core/tracing.py`、`app/core/telemetry.py`、`app/core/logging.py`、`app/http/health.py`。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-请求ID与链路追踪](01-请求ID与链路追踪.md) | `X-Request-ID`、OpenTelemetry trace、OTLP 导出、哪些值不出进程 | ✅ 已上线 |
| [02-健康检查](02-健康检查.md) | `GET /health` 的探针与超时 | ✅ 已上线 |
