# 系统

> 调用方：负载均衡和容器探针、只拿公钥验签的其它后端服务、看接口文档的开发者｜前缀：根路径（`/api/v1/info` 除外）｜鉴权：无

字段以认证服务的 [openapi.json](../客户端/openapi.json) 为准。`/health` 和在线接口文档由内核装在每个服务上；`/.well-known/jwks.json` 和 `/api/v1/info` 只在 auth 上。

## 篇目

| 篇 | 内容 |
| --- | --- |
| [01-健康检查与服务信息](01-健康检查与服务信息.md) | `/health`、`/api/v1/info`、在线接口文档 |
| [02-验签公钥与令牌格式](02-验签公钥与令牌格式.md) | `/.well-known/jwks.json` 与令牌的字段 |

## 接口一览

| 方法 | 路径 | 做什么 |
| --- | --- | --- |
| GET | `/health` | 探测 PostgreSQL 与 Redis，任一失败 503 |
| GET | `/.well-known/jwks.json` | 验签用的公钥（JWK Set） |
| GET | `/api/v1/info` | 服务名、版本 |
| GET | `/docs`、`/scalar`、`/redoc` | 在线接口文档 |
| GET | `/openapi.json` | 运行时生成的接口定义 |
