# deploy/postgres/

自建 PostgreSQL 的单机部署单元，与 `api/`、`worker/`、`traefik/` 平级：独立 compose、独立启停、独立数据卷。适用于不使用 RDS 等托管数据库、直接在应用服务器上以 Docker 运行数据库的场景。

## 文件

| 文件 | 用途 |
| --- | --- |
| `docker-compose.yaml` | `postgres:latest` 容器、命名卷 `dexter-postgres-data`、健康检查、仅回环端口映射 |
| `.env.example` | 密钥模板；服务器上复制为 `.env`（已被 `.gitignore` 忽略） |
| `initdb/` | 挂载到 `/docker-entrypoint-initdb.d`，其中的 `*.sql` / `*.sh` 仅在数据卷为空时按文件名顺序执行一次；只放建库级的东西（扩展、角色），表结构归 Alembic |

## 首次部署

1. 确认 `dexter-network` 已存在（先启动 `deploy/traefik`，或手动 `docker network create dexter-network`）。
2. 在服务器的 `/srv/dexter-python/postgres/` 下写 `.env`：

   ```dotenv
   POSTGRES_USER=postgres
   POSTGRES_PASSWORD=<strong-password>
   POSTGRES_DB=dexter
   POSTGRES_PORT=5432
   ```

3. 启动并等待健康检查通过：

   ```bash
   cd /srv/dexter-python/postgres && docker compose up -d --wait
   ```

4. 在 `deploy/api/.env` 与 `deploy/worker/.env` 中指向容器（同网络内用服务名访问）：

   ```dotenv
   DB_HOST=postgres
   DB_PORT=5432
   DB_USER=postgres
   DB_PASSWORD=<与 .env 一致>
   DB_NAME=dexter
   ```

## 初始化 schema

表结构由 Alembic 建和升级，空库和已有的库都一样，用应用镜像执行：

```bash
cd /srv/dexter-python/api && docker compose run --rm api alembic upgrade heads
```

或者本机经 SSH 隧道执行（`.env` 中 `DB_HOST=localhost`、`DB_PORT=5432` 指向隧道）：

```bash
ssh -L 5432:127.0.0.1:5432 ec2-user@<host>
make migrate
```

用 Alembic 之前按 raw SQL 建的库，先执行一次 `alembic stamp baseline`，见 `migrations/README.md`。

## 访问方式

| 来源 | 地址 | 说明 |
| --- | --- | --- |
| `api` / `worker` 容器 | `postgres:5432` | 同在 `dexter-network`，用 compose 服务名 |
| 服务器本机 | `127.0.0.1:5432` | 端口只绑定回环地址，不对公网暴露 |
| 开发机 | SSH 隧道 | `ssh -L 5432:127.0.0.1:5432 ec2-user@<host>` |

容器内 `docker exec dexter-postgres psql -U postgres` 走 Unix socket，镜像默认对本地连接 `trust`，无需密码；来自网络的连接一律 `scram-sha-256`。

## 日常运维

```bash
docker compose logs -f                                                       # 查看日志
docker exec dexter-postgres pg_dump -U postgres -Fc dexter > dexter.dump     # 逻辑备份
docker exec -i dexter-postgres pg_restore -U postgres -d dexter --clean --if-exists < dexter.dump  # 恢复
```

需要按机器规格调参时，取消 compose 中 `command:` 注释块，用 `-c key=value` 覆盖服务器参数，`docker compose up -d` 后生效，不需要重新初始化。

## 版本与升级

- 镜像使用 `postgres:latest`（当前为 18.x）。PostgreSQL 数据目录不跨大版本兼容：`docker compose pull` 拉到新的大版本后，容器会因数据目录版本不匹配而无法启动。**升级大版本前先备份**，再用 `pg_dump`/`pg_restore` 或 `pg_upgrade` 迁移；小版本升级直接 `pull` + `up -d`。
- 18+ 镜像把 `PGDATA` 放在 `/var/lib/postgresql/<major>/docker`，compose 因此把卷挂到父目录 `/var/lib/postgresql`，这也是官方为 `pg_upgrade` 预留的布局。不要改回 `/var/lib/postgresql/data`，否则数据会落到匿名卷里，容器重建即丢失。
- `POSTGRES_INITDB_ARGS=--data-checksums` 只在首次初始化时生效。

## 与发布流程的关系

- 本仓库暂无自动部署工作流；将来若用 rsync 同步 `deploy/`，务必排除 `.env`，并且不要让流水线自动重启本单元，数据库的启停、升级由人工执行。
- 数据在命名卷 `dexter-postgres-data` 中，不在本目录，同步目录时无论是否 `--delete` 都不会影响数据。
