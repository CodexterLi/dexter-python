# 系统架构

> 一句话：`app/` 是共享内核，业务都在 `services/<业务>/`。每个服务各自部署一个 API 进程和一个 worker 进程，用同一个镜像；所有服务共用一个 PostgreSQL 和一个 Redis。现在有两个服务：认证 `services/auth`（唯一的令牌签发方）和业务模板 `services/example`。

系统怎么搭的唯一一份说明。每个业务域的细节在 [features/](features/)，写代码要守的规则在 [dev/01-代码规范](dev/01-代码规范/README.md)，这里只留总览。

## 1. 总览

```mermaid
flowchart LR
  FE[浏览器前端] --> TR[traefik]
  AG[AI agent] --> TR
  OS[其它后端服务] --> TR
  TR --> AA[auth API]
  TR --> BA[业务服务 API]
  AA --> PG[(PostgreSQL)]
  AA --> RD[(Redis)]
  BA --> PG
  BA --> RD
  AW[auth worker] --> PG
  BW[业务服务 worker] --> PG
  BW --> RD
  AA -.-> OT[OTLP collector]
  AA --> CD[客户端元数据文档]
```

箭头是调用方向，虚线只在打开遥测（`TELEMETRY_ENABLED`）时存在，每个 API 和 worker 都一样，图上只画了一条。

| 节点 | 说明 |
| --- | --- |
| 浏览器前端 | 前端在别的仓库，用 Cookie 登录，调 `/api/v1` |
| AI agent | 通过 `POST /mcp` 调工具，凭 API Key 或用户授权的 OAuth 令牌，见 [MCP](features/MCP/) |
| 其它后端服务 | 从 `/.well-known/jwks.json` 取公钥，在本地验 auth 签的令牌 |
| traefik | 生产环境的入口，按路径前缀把请求分给各服务，见 `deploy/README.md` |
| auth API | 注册登录、会话、API Key、MCP 端点、OAuth 授权服务器，签发令牌 |
| 业务服务 API | 按路径前缀 `/api/v1/<服务名>/` 接请求，用 auth 的公钥验令牌，再到 Redis 确认会话还在 |
| 客户端元数据文档 | MCP 客户端用 https 地址当 `client_id` 时，auth 去抓那份文档，见 [OAuth 授权](features/MCP/02-OAuth授权.md) |

本仓库不包含 AI / agent 运行时，也不包含前端。

## 2. 运行单元

每个服务两个进程，入口都在服务自己的目录里：

| 单元 | 职责 | 入口 | 怎么部署 |
| --- | --- | --- | --- |
| auth API | HTTP 接口、MCP 端点、OAuth 授权服务器 | `services/auth/main.py` | 本地 `make dev`；生产在 `deploy/api/`，Uvicorn 跑 `services.auth.main:app` |
| auth worker | auth 的定时任务，按 `.env` 开关启动，默认全部关闭 | `services/auth/worker.py` | `python -m services.auth.worker`；生产在 `deploy/worker/` |
| example API | 业务服务模板：一个要登录的接口、WebSocket | `services/example/main.py` | 本地 `make dev SERVICE=example PORT=8100`，或 `docker compose --profile example up`；没有生产部署 |
| example worker | 模板的定时任务和 Redis Streams 消费者 | `services/example/worker.py` | 本地 `make worker SERVICE=example` |
| traefik、PostgreSQL、Redis | 入口与基础设施 | — | `deploy/` 下各自一个 compose 项目，共用网络 `dexter-network` |

- 所有服务用根目录 `Dockerfile` 构建的同一个镜像，只是启动命令不同。
- API 进程从不隐式执行后台任务。worker 没有任何角色打开时打一条警告就退出。
- 每个服务的 worker 只领自己队列里的任务（队列名就是服务名），队列消费者也只从本服务注册的那些里选，所以各服务的 worker 互不干扰，各自扩缩容。
- 扩容是加容器副本，不用 `uvicorn --workers`：主键在应用层生成（UUIDv7），副本之间不需要协调。

各单元的状态在哪，决定它能不能多副本：

| 单元 | 状态 | 能否多副本 |
| --- | --- | --- |
| API 的 HTTP 部分 | 业务状态在 PostgreSQL / Redis；登录会话、限流计数、待应答的挑战都在 Redis | 能，各副本共用 Redis |
| example 的 WebSocket | 连接保存在进程内存 | 能起多副本，但广播不跨进程，见 [WebSocket](features/实时通信/01-WebSocket.md) |
| worker 的 scheduler | 定时触发和每次运行记在 PostgreSQL（Procrastinate） | 能，同一时刻只登记一次运行，每次运行只被一个副本领走 |
| worker 的 queue 消费者 | Redis Streams 消费组负责分发和 pending 恢复 | 能 |

## 3. 目录与边界

```text
app/                        共享内核：每个服务都用，不放业务，不 import services/
├── http/                   每个服务共用的 HTTP 零件，不放业务路由：create_api() 工厂、GET /health、当前用户（CurrentUserId）、限流依赖、路由构造、文档页
├── worker/                 create_worker() 工厂、create_task_app()（Procrastinate）、Redis Streams 消费框架 queue/
├── core/                   横切机制：错误、限流、请求 ID、日志、链路追踪与遥测、时间；security/ 验签、密钥格式、CSRF、加密、对外抓取
├── db/                     PostgreSQL 与 Redis 连接；redis_keys/ 集中定义 Redis key，含登录会话的 key
└── config/                 内核的 Settings
services/                   业务服务，一个业务一个目录，互不 import
├── auth/                   认证：用户、各种登录、会话、API Key、MCP 与 OAuth 授权服务器；唯一的令牌签发方
│   ├── main.py             API 入口（create_api）
│   ├── worker.py           worker 入口（create_worker）和定时任务
│   ├── config.py           本服务的 Settings
│   ├── api/                路由：routes/（/api/v1）、mcp/、oauth/、JWKS 与 /api/v1/info
│   ├── services/           领域服务
│   ├── repositories/       数据访问
│   ├── models/             SQLAlchemy 模型，导出本服务的 Base
│   ├── schemas/            Pydantic 请求 / 响应模型
│   ├── security/           签发令牌、密码、TOTP、钱包消息、API Key、Cookie
│   ├── redis_keys.py       本服务自己的 Redis key
│   └── migrations/versions/  本服务的 Alembic 迁移
└── example/                业务服务模板，新业务从复制它开始
migrations/                 Alembic 的 env.py 和模板，各服务共用
deploy/                     单机 Docker 生产部署，每个运行单元一个 compose 项目
scripts/                    签名密钥、建新项目、导出 OpenAPI 等脚本
tests/                      全部测试，按服务和业务域分包
```

各目录自己的说明在旁边的 README：`services/example/README.md`、`app/db/redis_keys/README.md`、`migrations/README.md`、`deploy/README.md`。

开发环境的 `.agents/skills/` 和 `.claude/skills/` 分别为 Codex 和 Claude Code 提供项目级链接，指向 `.venv` 中 FastAPI 和 Typer 自带的指南。`make install` 和 `make upgrade` 通过 `make skills` 刷新 `Makefile` 中 `PROJECT_SKILLS` 指定的链接。链接不进入 Git，FastAPI CLI 和 Library Skills 都不进生产镜像。

### 内核放什么

判断标准：换一个业务，这段代码要不要变？不变就是机制，进 `app/`；要变就是业务，留在服务里。

- 服务用 `create_api(title=..., routers=[...])` 建 FastAPI 应用，用 `create_worker(名字, tasks=..., consumers=...)` 建 worker。中间件顺序、错误体、`/health`、遥测、Redis 和数据库的启停都由工厂统一装好，服务只带自己的路由、任务和启动检查。
- `app/` 不 import `services/`（`tests/test_architecture.py` 守着），所以任何服务都能单独拿内核跑起来。
- `app/core` 里的纯机制模块（`time.py`）只依赖标准库。

### 服务之间

- 每个服务一个业务，内部按 [分层](#4-分层与依赖方向) 组织，有自己的配置、路由、模型、迁移和任务。新项目先只有一个业务服务，业务真的分开了再拆第二个。
- 服务之间不 import 对方的代码（`tests/test_architecture.py` 守着），也不查对方的表。同步调用走 HTTP，封装在调用方的 `services/<名字>/clients/<对方>.py`；异步事件走 Redis Streams。
- 令牌只由 auth 签发。其它服务用内核的 `CurrentUserId` 认人：配 auth 的公钥（`JWT_PUBLIC_KEYS`）在本地验签，再查 Redis 里这个会话还在不在，拿到的只有用户 ID。要用户的其它信息就调 auth 的接口。其它签发方的公钥配在 `JWT_TRUSTED_PUBLIC_KEYS`，只验签。
- 路径前缀：业务服务的接口都在 `/api/v1/<服务名>/` 下，traefik 按前缀分流；auth 保留它一直以来的路径。`tests/test_architecture.py` 检查每个业务服务的路径都在自己的前缀下。
- 不需要注册中心：本地用 `.env` 里的 URL，容器里用 compose 服务名或 Kubernetes Service DNS。

## 4. 分层与依赖方向

每个服务内部都按这几层组织：

```mermaid
flowchart TD
  R["API / Router"] --> U["Application / UseCase"]
  R --> S[Service]
  W["Worker / Job / Consumer"] --> U
  W --> S
  U --> S
  S --> P[Repository]
  P --> M["Model / Infrastructure"]
```

箭头是「可以依赖」。依赖只能向下，不能反向，也不能跳过 Service 直接用 Repository。所有层都可以用内核 `app/`。

| 层 | 管什么 | 可以依赖 | 不可以依赖 |
| --- | --- | --- | --- |
| API / Router（`main.py`、`api/`） | 解析参数、依赖注入、返回响应 | Service、UseCase、Schema、`Depends` | Repository、SQLAlchemy 查询、Redis 细节 |
| Worker / Job / Consumer（`worker.py`） | 定时触发、消息消费、管理任务生命周期 | Service、UseCase、任务所需的基础设施 | Repository、SQLAlchemy 查询、API 路由 |
| Application / UseCase | 跨 service、多步骤的编排 | 多个 Service、事务、事件发布接口 | FastAPI 的 `Request` / `Response`、HTTP 细节 |
| Service | 单个领域的业务规则 | Repository、领域 helper、基础组件 | FastAPI 的 DTO、别的领域的 Repository |
| Repository | 数据访问和查询封装 | SQLAlchemy session、Model | HTTP、WebSocket、Redis Streams 副作用 |
| Model / Schema | 类型、字段、校验 | — | 业务流程、外部 I/O |

- UseCase 按需引入：一个 service 能完成就是 `API -> Service -> Repository`；要 2 个以上 service 协作、要明确的事务边界、要并发聚合多个 I/O 或做最终一致性时，才在服务里建 `application/`。目前一个都没有。
- 服务的 API（`main.py`、`api/`）和 worker（`worker.py`）是同级入口，互不导入；下面的层也不导入它们。内核里 `app.http` 与 `app.worker` 同样互不导入。`tests/test_architecture.py` 检查这些依赖。

## 5. 数据与外部依赖

| 依赖 | 用来做什么 | 谁在用 | 挂了会怎样 |
| --- | --- | --- | --- |
| PostgreSQL | auth 的用户、API Key、passkey 三张表；Procrastinate 的任务表 | 各服务的 API、worker | 依赖数据库的接口答 500；`/health` 答 503 |
| Redis | 登录会话（auth 写，各服务读）、一次性挑战（钱包登录消息、passkey challenge、OAuth 授权请求与授权码）、OAuth 客户端文档缓存、限流计数、队列 | 各服务的 API、worker | 需要登录的请求答 500（不是 401）；限流放行请求；`/health` 答 503 |
| OTLP collector | 接收 trace 和指标 | 各服务的 API、worker（打开遥测时） | 在后台线程导出，不影响请求 |
| 客户端元数据文档 | MCP 客户端用 https 地址自我介绍时，抓它的文档 | auth API | 授权页和令牌端点答 503 |

所有服务共用一个库和一套 Alembic：每个服务的迁移是一条单独的分支（标签就是服务名），放在 `services/<名字>/migrations/versions/`；Procrastinate 的任务表走它自带的分支。`make migrate` 把所有分支迁到最新，部署时先迁移再起新版本；进程启动时不建表。auth 的三张表沿用原来的名字，新服务的表名带 `<服务名>_` 前缀。`make test-db` 的 `alembic check` 守着模型和迁移一致，见 `migrations/README.md`。

## 6. 关键流程

一个 HTTP 请求从外到内经过的中间件，每个服务都一样（由 `create_api` 装好）：

1. 请求 ID：沿用或生成 `X-Request-ID`，见 [请求 ID 与链路追踪](features/可观测性/01-请求ID与链路追踪.md)。
2. 链路追踪：加入调用方的 trace 或新开一条。
3. CORS，然后是按来源拦截跨源写请求的 CSRF 防护，见 [跨源防护](features/接口约定/02-跨源防护.md)。
4. 路由上的依赖：`/api/v1` 和 OAuth 端点先过限流（见 [按 IP 限流](features/限流/01-按IP限流.md)），需要登录的再过认证：auth 自己的路由用 `CurrentUser`，其它服务用内核的 `CurrentUserId`（见 [会话与令牌](features/认证/01-会话与令牌.md)）。
   `/mcp` 由 FastAPI 的 `app.mcp()` 提供，路由依赖对它不生效，限流和认证在它自己的中间件里做，规则是同一套（见 [MCP 工具接口](features/MCP/01-工具接口.md)）。
5. 路由调用 service；抛出的异常由全局处理器转成统一错误体，见 [错误与响应](features/接口约定/01-错误与响应.md)。

所有登录方式（密码、钱包、passkey、MCP 的 OAuth 授权）只负责证明「这是谁」，之后都走同一个开会话、签令牌的入口，所以登出和吊销对它们一样生效。其它服务每次请求都查 Redis 里的会话，所以在 auth 登出后，别的服务也立刻不认这个令牌。

## 7. 架构决策

系统级的取舍。一个域之内的取舍写在对应 feature 文档的第 4 节。

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 未记录 | 模块化单体，按需才拆服务；拆的理由只能是运维或组织边界（2026-12-19 被下面「共享内核 + 业务服务」的决定取代） | 「代码更整洁」不是拆的理由。阶段二的模块边界干净时，拆服务接近「目录搬家 + 换通信方式」；搬不动说明边界有漏洞，先修边界 |
| 未记录 | API 与 worker 分成两个进程，同一个镜像 | 后台任务不随 API 扩缩容；同一个镜像避免重复构建和版本漂移。worker 引入完全不同的系统依赖、资源隔离或发布节奏时才考虑拆镜像 |
| 未记录 | 多服务在本仓库内以 monorepo 演进，不另开仓库；不预建空目录 | 未记录（`services/example` 是唯一预置的模板，明确的例外） |
| 未记录 | 服务间同步走 HTTP，异步走 Redis Streams，不用注册中心 | 未记录 |
| 2026-08-25 | 不建根级 `packages/`：共享的机制代码放 `app/core/` 并保持只依赖标准库，服务要用时复制进去；多个服务共用且一人维护时才建 `packages/common`（2026-12-19 被下面「共享内核」的决定取代：服务直接用 `app/`） | 复制零成本，服务保持自治 |
| 2026-11-23 | 主键是应用层生成的 UUIDv7（标准库 `uuid.uuid7()`），不用自增或 Snowflake | 按时间有序，不需要分配机器号，多副本之间不用协调 |
| 2026-11-23 | 对外接口里必须稳定的部分写成机器能读的 `docs/api/contract.yaml`，契约测试按它检查 | 前端靠这些约定对接，改动要有测试拦着，不能只靠人记 |
| 2026-11-23 | 这份文件与 Go 后端脚手架、前端脚手架共用，五个仓库的副本逐字节相同 | 前端和网关能同时对接几个后端；由各自的测试和 `make contract-check` 守着 <!-- scaffold-only --> |
| 2026-11-24 | 令牌用 Ed25519 私钥签名（EdDSA），不用共享密钥 | 其它服务只拿公钥就能验签，拆服务时不用分发密钥；密钥格式由 `docs/api/contract.yaml` 固定 |
| 未记录 | 迁移是手写的 raw SQL，不用 Alembic（2026-12-19 被下面改用 Alembic 的决定取代） | 未记录 |
| 2026-11-27 | 完整的接口定义由 FastAPI 从代码导出到 `docs/api/`（`make openapi`），不手写 | 导出的定义天然覆盖全部路由；手写的字段表会和代码走偏 |
| 2026-12-19 | 表结构交给 Alembic，不再手写 raw SQL 基线、启动时也不建表 | 模型改了能自动生成迁移，`alembic check` 拦住模型和库走偏；原来的基线 + 手写 upgrade 两份要同步，启动时 `create_all` 还会建出没有迁移的表 |
| 2026-12-19 | 定时任务用 Procrastinate（存 PostgreSQL），不用 APScheduler | worker 能多副本而定时任务不重复执行；不另加组件，代价是多一个 PG 驱动 psycopg 3 |
| 2026-12-19 | mypy strict 进 `make lint` | 类型错误在提交前拦住；`tests/` 不在范围内 |
| 2026-12-19 | `app/` 只当共享内核，业务都在 `services/<业务>/`，每个服务单独部署 API 和 worker；认证搬成 `services/auth/` | 新项目起来就是「内核 + 一个业务服务」，再加业务不用先把单体拆开；内核不认识任何服务，服务之间不互相 import、不查对方的表。不选 `app/modules/<域>/` 竖切：模块还在一个进程里，扩缩容和故障域分不开 |
| 2026-12-19 | 只有 auth 签发令牌；其它服务配 auth 的公钥（`JWT_PUBLIC_KEYS`）验签，再查 Redis 确认会话还在 | 私钥只在一处；查会话让登出在所有服务立刻生效。代价是每个请求多一次 Redis 读取 |
| 2026-12-19 | 所有服务共用一个库和一套 Alembic，每个服务的迁移是一条单独的分支 | 一个库省运维，分支让各服务的迁移互不排队；`-x service=<名字>` 只拿本服务的模型和库比，不会误删别的服务的表 |
| 2026-12-19 | 每个服务的 worker 只领自己队列的任务，任务名以服务名开头 | 一个服务的 worker 不会去跑另一个服务的代码；Procrastinate 按任务名去重定时任务，名字带服务名才不会撞 |
