# services/example

业务服务的**模板**：新业务从复制本目录开始，改名后按需增删。它建在共享内核 `app/` 上，演示一个业务服务要有的几样东西，自己不带业务。

```bash
make dev SERVICE=example PORT=8100   # http://localhost:8100/docs
make worker SERVICE=example          # 先在 .env 打开 SCHEDULER_ENABLED 或 QUEUE_WORKER_ENABLED
docker compose --profile example up  # 容器里跑它的 API（8100 端口）和 worker；先在 .env 填 JWT_PRIVATE_KEY、JWT_PUBLIC_KEYS（make jwt-key）
```

## 模板包含

| 文件 | 作用 |
| --- | --- |
| `main.py` | API 入口：`create_api()` 建应用，挂上本服务的路由；启动检查确认有验令牌的公钥（生产环境要配 `JWT_PUBLIC_KEYS`），没有就不启动 |
| `worker.py` | worker 入口：`create_worker("example", ...)`，一个定时任务 `example.tick`，登记消费者 |
| `config.py` | 本服务的 Settings，环境变量前缀 `EXAMPLE_`（如 `EXAMPLE_GREETING`） |
| `api/routes.py` | `GET /api/v1/example/me`：用内核的 `CurrentUserId` 认出登录用户 |
| `api/websocket.py` | `/api/v1/example/ws`（回声 + 心跳）、`/api/v1/example/ws/broadcast`（广播） |
| `consumers.py` | Redis Streams 消费者，`QUEUE_WORKER_CONSUMERS` 里写 `"example"` 时启动 |

服务完整的目录形态（`services/`、`repositories/`、`models/`、`clients/`、`migrations/` 等）见代码规范 `docs/dev/01-代码规范/02-分层与目录.md` 的「服务的目录」：**用到哪个建哪个**。

## 复制成真实服务

按 `docs/dev/01-代码规范/02-分层与目录.md` 的「加一个服务」一步步做。要点：

1. 把 `SERVICE`、路由前缀 `/api/v1/example`、任务名 `example.*`、消费者名和 `EXAMPLE_` 前缀都换成新名字。
2. 认人只用 `CurrentUserId`，它只给用户 ID；要用户的其它信息就调认证服务的接口，封装在 `clients/auth.py`。
3. 有表时 `models/__init__.py` 导出本服务的 `Base`，表名带服务名前缀，`pyproject.toml` 的 `version_locations` 加上本服务的迁移目录，再 `make migration SERVICE=<名字> NAME=<slug>`。
4. 测试放 `tests/<名字>/`；`docker-compose.yaml`、`Makefile` 的 `openapi`、`deploy/` 照 example 和 auth 各加一份。
