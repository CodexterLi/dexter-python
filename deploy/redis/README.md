# deploy/redis/

自建 Redis 的单机部署单元，与 `api/`、`worker/`、`traefik/` 平级：独立 compose、独立启停、独立数据卷。适用于不使用 ElastiCache 等托管缓存、直接在应用服务器上以 Docker 运行 Redis 的场景。

## 文件

| 文件 | 用途 |
| --- | --- |
| `docker-compose.yaml` | `redis:7-alpine` 容器、命名卷 `dexter-redis-data`、ACL 用户注入、健康检查、仅回环端口映射 |
| `redis.conf` | 持久化（RDB + AOF）、内存策略、网络参数；不含任何密钥 |
| `.env.example` | 密钥模板；服务器上复制为 `.env`（已被 `.gitignore` 忽略） |

## 首次部署

1. 确认 `dexter-network` 已存在（先启动 `deploy/traefik`，或手动 `docker network create dexter-network`）。
2. 在服务器的 `/srv/dexter-python/redis/` 下写 `.env`：

   ```dotenv
   REDIS_USER=admin
   REDIS_PASSWORD=<strong-password>
   REDIS_PORT=6379
   ```

3. 启动并等待健康检查通过：

   ```bash
   cd /srv/dexter-python/redis && docker compose up -d --wait
   ```

4. 在 `deploy/api/.env` 与 `deploy/worker/.env` 中指向容器：

   ```dotenv
   REDIS_HOST=redis
   REDIS_PORT=6379
   REDIS_USERNAME=admin
   REDIS_PASSWORD=<与 .env 一致>
   ```

## 认证模型

- 使用 Redis 6+ ACL：内置 `default` 用户被关闭，`REDIS_USER` 拥有全部 key、频道和命令权限，对应应用侧的 `REDIS_USERNAME` / `REDIS_PASSWORD`（`app/db/redis.py` 在两者都设置时走 ACL 认证）。
- 用户和密码通过 compose `command` 以 `--user ...` 指令注入，密钥只存在于 `.env`，`redis.conf` 可以安全提交到仓库。
- 健康检查用 `redis-cli --user $REDIS_USER ping`，密码来自容器环境变量 `REDISCLI_AUTH`，不出现在命令行里。

## 访问方式

| 来源 | 地址 | 说明 |
| --- | --- | --- |
| `api` / `worker` 容器 | `redis:6379` | 同在 `dexter-network`，用 compose 服务名 |
| 服务器本机 | `127.0.0.1:6379` | 端口只绑定回环地址，不对公网暴露 |
| 开发机 | SSH 隧道 | `ssh -L 6379:127.0.0.1:6379 ec2-user@<host>` |

容器内交互式访问（密码自动取自 `REDISCLI_AUTH`）：

```bash
docker exec -it dexter-redis redis-cli --user admin
```

## 持久化与内存

- `redis.conf` 同时开启 RDB 快照和 AOF（`appendfsync everysec`），Redis Streams 中未消费的消息在重启后仍然保留。
- `maxmemory-policy noeviction` 且默认不设 `maxmemory`：Streams 和缓存 key 不应被静默淘汰。需要限制内存时，先评估机器规格并配好监控，再在 `redis.conf` 中打开 `maxmemory`。

## 日常运维

```bash
docker compose logs -f                                                 # 查看日志
docker exec dexter-redis redis-cli --user admin INFO persistence        # 查看持久化状态
docker exec dexter-redis redis-cli --user admin BGSAVE                  # 手动触发快照
docker run --rm -v dexter-redis-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/redis-data.tgz -C /data .                             # 备份数据卷
```

- 修改 `redis.conf` 后：`docker compose up -d --force-recreate`（配置以只读方式挂载，`CONFIG REWRITE` 不可用，属预期行为）。
- 轮换密码：改 `.env` 后 `docker compose up -d` 重建容器，再同步更新 `api/.env`、`worker/.env` 并重启应用。

## 与发布流程的关系

- 本仓库暂无自动部署工作流；将来若用 rsync 同步 `deploy/`，务必排除 `.env`，并且不要让流水线自动重启本单元。
- 数据在命名卷 `dexter-redis-data` 中，不在本目录，同步目录时无论是否 `--delete` 都不会影响数据。
