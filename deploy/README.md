# deploy/

单机 Docker 生产部署配置。按运行单元拆分，每个目录是一个独立的 compose 项目，可以单独启停、升级和回滚。现在部署的是认证服务（`services/auth`）的 API 和 worker；别的服务怎么加见[加一个服务](#加一个服务)。

| 目录 | 运行单元 | 说明 |
| --- | --- | --- |
| `traefik/` | 反向代理 | 80/443 入口、Let's Encrypt 证书、安全头、限流；唯一负责创建共享网络 `dexter-network` 的单元 |
| `api/` | 认证服务的 API | 统一镜像 + `uvicorn services.auth.main:app`，只在内网暴露 8000，由 traefik 转发 |
| `worker/` | 认证服务的 worker | 同一镜像 + `python -m services.auth.worker`，按 `.env` 开关承载 scheduler / queue |
| `postgres/` | 自建 PostgreSQL | `postgres:latest`，数据在命名卷，端口只绑回环地址 |
| `redis/` | 自建 Redis | `redis:7-alpine`，ACL 用户 + RDB/AOF 持久化，端口只绑回环地址 |

所有容器加入同一个 Docker 网络 `dexter-network`，互相用 compose 服务名访问（`api:8000`、`postgres:5432`、`redis:6379`）。应用配置通过 `.env` 注入环境变量。
目录划分、网络、命名卷和启动顺序与 Go 脚手架 `dexter-go/deploy/` 保持一致，方便沿用同一套运维习惯；区别只在配置载体：Go 服务挂载 `config.yaml`，这里用 `.env`。 <!-- scaffold-only -->

## 配置与密钥

- 应用配置全部来自环境变量（内核的 `app/config/settings.py` 加上服务自己的 `services/<名字>/config.py`），因此 `api/` 与 `worker/` 的 `.env` 同时承担两件事：给 compose 做变量插值（`IMAGE_REPO`、`IMAGE_TAG`），并通过 `env_file` 注入容器。
- 仓库只提交 `.env.example` 模板；真实 `.env` 在服务器上手写，已被 `.gitignore` 忽略，不进 git。
- 稳定的非敏感项（令牌有效期、超时、连接池大小）只在 `Settings` 中保留默认值，不写进 `.env`。
- `api/.env` 里的 `JWT_PRIVATE_KEY` 是令牌签名密钥（Ed25519），生产环境缺了它 API 拒绝启动：在本机 `make jwt-key` 生成，把打印出的单行形式填进去。轮换密钥时把旧**公钥**放进 `JWT_PUBLIC_KEYS`（旧令牌继续有效、照样可以吊销），过了 refresh 令牌的有效期（默认 7 天）再删；不放的话换密钥会让所有人掉线，步骤见 `docs/dev/05-轮换令牌签名密钥.md`。`JWT_TRUSTED_PUBLIC_KEYS` 只放其它签发方的公钥。`worker` 不签发也不验令牌，不需要它。
- 别的服务的 API 不签令牌，只验：它的 `.env` 里 `JWT_PUBLIC_KEYS` 填认证服务当前的公钥（`make jwt-key` 打印的单行形式）；生产环境没有它，要登录的接口都答 500。
- `SECRET_KEY`（`api/.env` 与 `worker/.env` 保持一致）用于加密落库的数据：生产环境它缺失、是占位值或短于 32 个字符时，API 和 worker 都拒绝启动，用 `openssl rand -hex 32` 生成。
- `.env` 中字面量 `$` 需写成 `$$`（compose 插值规则）。

## 限流与客户端 IP

应用自己按客户端 IP 限流（`RATE_LIMIT_*`，计数在 Redis，各副本共用），与 traefik 的 `rate-limit` 中间件（按入口整体削峰）是两层。
应用拿到的客户端 IP 是 uvicorn 报告的对端地址，只有它信任代理转发的 `X-Forwarded-For` 时才是真实客户端：

- `api/docker-compose.yaml` 用 `--proxy-headers --forwarded-allow-ips=*` 启动 uvicorn，这是限流生效的前提，不要去掉。
  `*` 表示信任任何来源的转发头，所以 8000 端口只能在 `dexter-network` 内可达（compose 里是 `expose`，不要改成 `ports`）。
- uvicorn 在 `*` 下取 `X-Forwarded-For` 最左边的地址，因此 traefik 必须是不信任客户端自带转发头的那一层。
  这是 traefik 的默认行为（`traefik.yaml` 的入口没有配置 `forwardedHeaders`）：它会丢弃客户端发来的 `X-Forwarded-For`，换成真实的对端地址。
  不要设置 `forwardedHeaders.insecure: true`，否则客户端可以伪造地址，每个请求换一个计数器来绕过限流。
- traefik 前面还有 CDN 或负载均衡时，在 `traefik.yaml` 的 `entryPoints.websecure.forwardedHeaders.trustedIPs` 里填它们的出口网段，
  否则所有用户都被算成 CDN 的地址，共用一个额度。
- 不经 traefik、用别的代理跑这个镜像时（根目录的 `docker-compose.yaml`、裸 `Dockerfile` 的默认命令），uvicorn 默认只信任来自
  `127.0.0.1` 的转发头：要么给启动命令加 `--forwarded-allow-ips=<代理地址>`，要么设置环境变量 `FORWARDED_ALLOW_IPS`。
  没配的话所有客户端共用代理的地址和同一个计数器，`auth` 规则默认的每分钟 20 次会很快把所有人挡在登录之外。
- 验证方法：看 api 日志里请求的客户端地址，或在 Redis 里 `SCAN` `dexter:ratelimit:*`，key 的最后一段应该是真实客户端 IP，而不是 traefik 容器的地址。

钱包登录还要在 `api/.env` 里把 `SIWE_DOMAIN` / `SIWE_URI` 设成前端的域名和源：钱包会把它们展示给用户，与发起签名的页面不一致时会警告。

## 首次部署顺序

```bash
# 0. 在服务器上建部署目录（/srv 要 root 才能建，建好后归登录用户），再把本目录同步过去
#    （示例：rsync；排除 .env 以免覆盖服务器上的密钥）
ssh ec2-user@<host> 'sudo install -d -o "$(id -un)" -g "$(id -gn)" /srv/dexter-python'
rsync -avz --delete --exclude '.env' deploy/ ec2-user@<host>:/srv/dexter-python/

# 1. 网关（同时创建 dexter-network；先把 traefik.yaml 的邮箱、dynamic.yaml 的域名改成真实值）
cd /srv/dexter-python/traefik && docker compose up -d

# 2. 基础设施：在各目录手写 .env 后启动
cd /srv/dexter-python/postgres && docker compose up -d --wait
cd /srv/dexter-python/redis && docker compose up -d --wait

# 3. 应用：登录镜像仓库，手写 .env，拉取镜像，先迁移数据库（Alembic，见 migrations/README.md）再启动
cd /srv/dexter-python/api && docker compose pull && docker compose run --rm api alembic upgrade heads
docker compose up -d --wait
cd /srv/dexter-python/worker && docker compose pull && docker compose up -d
```

`worker` 默认不启用任何角色；没有角色时进程会直接退出并被 restart 策略反复拉起，部署前至少在 `worker/.env` 中打开 `SCHEDULER_ENABLED` 或 `QUEUE_WORKER_ENABLED` 之一。

## 镜像

API 与 worker 共用根目录 `Dockerfile` 构建的同一个镜像。本地 `make docker-build` 得到 `dexter-python:latest`；生产从镜像仓库拉取，由 `api/.env`、`worker/.env` 中的 `IMAGE_REPO` / `IMAGE_TAG` 指定：

```bash
docker build -t <registry>/dexter-python:<tag> . && docker push <registry>/dexter-python:<tag>
```

发布新版本先用新镜像迁移数据库，再更新 `IMAGE_TAG`（或在命令行临时覆盖）后重新 `up -d`。迁移要兼容还在跑的旧版本（删列、改名分两次发布，见 `migrations/README.md`）：

```bash
IMAGE_TAG=<git-sha> docker compose run --rm api alembic upgrade heads
IMAGE_TAG=<git-sha> docker compose up -d
```

## 加一个服务

一个服务在生产里是两个运行单元：它的 API 和它的 worker，都用同一个镜像。以服务 `billing` 为例：

1. 复制 `api/` 为 `billing-api/`：`name: dexter-billing-api`，compose 服务名和 `container_name` 改成 `billing-api` / `dexter-billing-api`（同一网络里服务名不能重复），命令换成 `services.billing.main:app`。
2. 复制 `worker/` 为 `billing-worker/`，同样改名，命令换成 `python -m services.billing.worker`。
3. 两个目录各写 `.env`：`JWT_PUBLIC_KEYS`（API 用）、`BILLING_` 开头的本服务配置、`TELEMETRY_SERVICE_NAME`，数据库和 Redis 照 `api/.env` 填。
4. 在 `traefik/dynamic.yaml` 加一条路由，把这个服务的路径前缀分给它；规则更长的路由优先，其余路径仍然到认证服务：

   ```yaml
   http:
     routers:
       billing:
         rule: "Host(`api.example.com`) && PathPrefix(`/api/v1/billing/`)"
         service: billing
         entryPoints:
           - websecure
         tls:
           certResolver: letsencrypt
         middlewares:
           - security-headers
           - rate-limit
     services:
       billing:
         loadBalancer:
           servers:
             - url: "http://billing-api:8000"
           healthCheck:
             path: /health
             interval: 30s
             timeout: 5s
   ```

5. 迁移照常在 `api/` 里跑 `alembic upgrade heads`：镜像里有所有服务的迁移，一次全部迁到最新。

## 扩容注意

- API 与 worker 都会写库；主键是应用层生成的 UUIDv7，进程之间不需要分配机器号。扩容时增加容器副本，不用 `uvicorn --workers` 起多进程。
- scheduler 和 queue consumer 都可以多副本：定时任务的每次运行只被一个副本执行（Procrastinate，记在 PostgreSQL），队列由 consumer group 分发。
- WebSocket（目前只在 example 服务里）连接保存在进程内存，多副本广播需要额外的 Redis Pub/Sub 方案，见 `docs/architecture.md`。
- 每个服务的 worker 只领自己队列里的任务，各服务的 worker 可以分别加副本。

## 尚未包含

- 自动化发布流水线：本仓库暂无部署工作流。要做的话：构建推送镜像 → rsync `deploy/` → 按变更单元 `docker compose up -d`，rsync 时务必排除 `.env`。
  可参考 `dexter-go` 的 `.github/workflows/deploy.yml`。 <!-- scaffold-only -->
- 定时备份：`postgres/README.md` 与 `redis/README.md` 给出了手动备份命令，计划任务需另行配置。
