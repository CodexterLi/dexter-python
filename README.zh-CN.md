# dexter-python

[English](README.md) | 简体中文

Python 后端脚手架：起新项目用的模板（`make new-project`）。 <!-- scaffold-only -->
dexter-python 是一个 Python 后端：共享内核（`app/`）加业务服务（`services/<名字>/`），每个服务单独部署自己的 API 和 worker。认证服务（`services/auth`）负责用户、登录、会话、API Key 和 MCP，也是唯一签发令牌的服务；`services/example` 是新业务服务的模板。

纯基础设施核心后端（无 AI/Agent 运行时）。前端为独立仓库。

> [docs/](./docs/README.md) 下的项目文档使用中文；代码、注释和 API 文案使用英文。

## 功能特性

- **用户认证**：密码登录、EVM 钱包登录（Sign-In with Ethereum，EIP-4361）、Passkey（WebAuthn）、JWT、HTTP-Only Cookie、可吊销的会话（登出、登出所有设备、refresh token 只能用一次）、TOTP 两步验证、API Key
- **限流**：按客户端 IP 在 Redis 里计数，发令牌的接口另有更严的额度（`429` + `Retry-After`）
- **MCP 接口**：`POST /mcp` 让 AI agent 调用本服务的工具（Model Context Protocol，无状态的 streamable HTTP），并自带给 MCP 客户端用的 OAuth 2.1 授权服务器
- **错误**：Google 的 API 错误模型（AIP-193）：每个错误带规范状态和一个稳定的 `reason`，客户端按它分支
- **数据库**：PostgreSQL 异步连接、SQLAlchemy 2.1 ORM、应用层生成的 UUIDv7 主键、Alembic 迁移（`alembic check` 守着模型和迁移一致）
- **缓存**：Redis 异步连接、Session 缓存、统一 Key 命名规范
- **定时任务**：Procrastinate，存在 PostgreSQL 里：按 cron 触发，开几个 worker 都只执行一次
- **队列**：基于 Redis Streams 的消费者框架（含重试 / 死信队列）
- **服务**：`create_api()` 和 `create_worker()` 给每个服务装好同一套外壳（中间件、错误、`/health`、遥测、Redis 和 PostgreSQL）；任何服务都用 `CurrentUserId` 认出登录用户（用认证服务的公钥验令牌，再到 Redis 确认会话）
- **WebSocket**：基础连接、消息广播、心跳检测（在 example 服务里）
- **类型检查**：mypy strict，`make lint` 会跑
- **其他**：Loguru 日志、统一异常处理、Google 风格 API 响应、CORS、每个响应和每条日志都带请求 ID（`X-Request-ID`），按 W3C Trace Context（`traceparent`）把 `trace_id` 带进日志

## 快速开始

### 环境要求

- Python >= 3.14 与 [uv](https://docs.astral.sh/uv/)
- PostgreSQL
- Redis 6.2 及以上

### 安装与运行

```bash
# 安装依赖并链接 FastAPI 和 Typer 官方 skill
make install

# 配置环境变量
cp .env.example .env
# 编辑 .env，填入数据库 / Redis / 密钥等
# 开发时不用准备令牌签名密钥：第一次启动会生成 jwt.dev.pem（已 git-ignore）并一直复用。

# 建表或升级表结构（Alembic）
make migrate

# 启动认证服务的热重载 API（http://localhost:8000）
make dev

# 别的服务：make dev SERVICE=example PORT=8100

# 可选：运行一个服务的后台 worker（默认 auth；模板用 SERVICE=example）。
# 默认不启用任何后台角色；先在 .env 打开 SCHEDULER_ENABLED 或 QUEUE_WORKER_ENABLED。
make worker
```

`make dev` 使用 FastAPI CLI 启动热重载，生产环境使用 Uvicorn。

### 编码助手使用官方 skill

`make install` 和 `make upgrade` 通过 [Library Skills](https://github.com/tiangolo/library-skills) 把 [FastAPI](https://fastapi.tiangolo.com/ai-development/) 和 [Typer](https://typer.tiangolo.com/ai-development/) 包里的官方 skill 链接到 `.agents/skills/` 和 `.claude/skills/`。链接只保存在本地。用 `make skills-scan` 扫描已安装的依赖，`make skills` 修复选中的链接，`make skills-check` 检查链接。升级 FastAPI 时按包里的 `references/upgrading.md` 检查代码，对比升级前后导出的 OpenAPI。

<!-- scaffold-only:begin -->
### 用它起一个新项目

```bash
make new-project NAME=acme-shop DIR=~/code/acme-shop TITLE="Acme Shop"
```

`DIR` 里得到脚手架工作区的一份拷贝（不含 git 忽略的东西：`.env`、密钥、缓存），全文改好名字（`pyproject.toml`、`uv.lock`、配置、Docker 资源、数据库名、错误 `domain`、文档），并已 `git init`。新项目里不留脚手架的任何痕迹：只属于脚手架的内容标了 `scaffold-only`，不拷过去；变更记录从空的开始。脚手架本身不变，Python 包名仍是 `app`。然后在新项目里 `make install && make test`，看一遍域名（已换成 `example.com`）和数据库名，并在 `README.md`、`AGENTS.md` 和 `docs/product/` 里写上这个项目是做什么的。改了脚手架的文档或注释后跑 `make check-new-project`（`make lint` 也会跑），检查建出来的新项目仍然干净。

<!-- scaffold-only:end -->

### Docker

每个服务的 API 和 worker 都用同一个镜像，区别只在启动命令：

```bash
# 构建镜像
make docker-build

# 运行认证服务的 API 和 worker
docker compose up -d api worker

# 加上 example 服务（API 在 8100 端口，连同它的 worker）；容器之间不共享 jwt.dev.pem，
# 先把 `make jwt-key` 打印的两把钥匙填进 .env 的 JWT_PRIVATE_KEY 和 JWT_PUBLIC_KEYS
docker compose --profile example up -d
```

参见 [docker-compose.yaml](./docker-compose.yaml)——所有容器运行同一个 `dexter-python:latest` 镜像。

### 部署

单机生产部署配置在 [deploy/](./deploy/README.md)：每个运行单元（`traefik`、认证服务的 `api` 和 `worker`、`postgres`、`redis`）一个独立 compose 项目，共用一个 Docker 网络。别的服务另起自己的 compose 项目，traefik 把 `/api/v1/<名字>/` 下的请求分给它。密钥只存放在服务器上的 `.env`，仓库只提交 `.env.example` 模板。

### 密钥

`SECRET_KEY` 用来加密落库的数据（TOTP secret、通过 `app/core/security/encryption.py` 保存的凭证）。开发环境用内置的占位值就能跑；`ENVIRONMENT=production` 时，它还是占位值或短于 32 个字符，API 和 worker 都拒绝启动。用 `openssl rand -hex 32` 生成。

### 令牌签名

令牌是 Ed25519 私钥签名（EdDSA）的 JWT，带 `iss`、`sub`（用户 ID）、`exp`、`iat`、`token_type` 和 `sid`（会话；refresh token 另带 `jti`）。只有认证服务持有私钥。其它服务用它的公钥在本地验签，公钥配在 `JWT_PUBLIC_KEYS`（`GET /.well-known/jwks.json` 也提供），服务之间不共享密钥。

- 开发：不用准备，见上。
- 生产（`ENVIRONMENT=production`）：没有合法密钥认证服务的 API 就拒绝启动。`make jwt-key` 生成一把，把打印出的单行形式放进 `JWT_PRIVATE_KEY`，或把 PEM 文件挂进容器并设置 `JWT_PRIVATE_KEY_FILE`。其它服务把单行形式的公钥（`make jwt-key` 也会打印）放进 `JWT_PUBLIC_KEYS`；非生产环境没配时，用 `jwt.dev.pem` 的公钥。
- 轮换：先把新公钥加进其它每个服务的 `JWT_PUBLIC_KEYS`；再把新密钥放进认证服务的 `JWT_PRIVATE_KEY`，同时把旧的**公钥**放进认证服务的 `JWT_PUBLIC_KEYS`（`make jwt-key` 当时打印的 PEM，或 `openssl pkey -in old.pem -pubout`；写在 `.env` 里用它的 base64 正文、放在一行）。旧密钥签的令牌照样能验过，也照样可以吊销：它们仍然要求会话存活，JWK Set 里新旧两把公钥都有。轮换后过了 `REFRESH_TOKEN_EXPIRE_DAYS` 再把旧公钥删掉，那时它签的令牌已经全部过期。不做这一步，轮换会让所有人掉线。
- `JWT_TRUSTED_PUBLIC_KEYS` 放的是**其它签发方**的公钥（另一个签发令牌的后端）。它们的令牌没有会话，只凭签名接受，所以认证服务换下来的旧密钥要放进 `JWT_PUBLIC_KEYS`，它签的令牌才仍然能吊销。
- 密钥格式、令牌字段和密钥 ID 的算法由 `docs/api/contract.yaml` 固定：按它实现的另一个后端，信任本服务的公钥后就能直接验本服务的令牌，反过来也一样。

### 会话与登出

每次登录都会在 Redis 里开一个会话；access token 和 refresh token 用 `sid` 指向它。

- `POST /api/v1/auth/logout` 结束所提交令牌的会话。它不要求令牌有效，令牌已过期的客户端照样可以登出。`POST /api/v1/auth/logout-all` 结束当前用户的全部会话。会话结束后，它的令牌立即失效。
- refresh token 只能用一次：续期会换掉会话接受的那一个。被换掉的 refresh token 再次出现会结束整个会话；只有在被换掉后 10 秒内再出现才算两个请求并发（两个标签页、重试），拿到的是当前的令牌。
- 基于内核的服务每个请求都到 Redis 查会话（`CurrentUserId`），所以在认证服务登出后，所有服务立刻不认这个令牌。本仓库之外只拿公钥验签的服务会一直接受一个已吊销的 access token，直到它过期，所以 `ACCESS_TOKEN_EXPIRE_MINUTES` 要保持短（默认 30）。`JWT_TRUSTED_PUBLIC_KEYS` 里的密钥（其它签发方）签的 access token 没有会话，只凭签名接受；`JWT_PUBLIC_KEYS` 里的密钥签的令牌是认证服务自己的，和其它令牌一样要对照会话。
- Redis 不可达时，需要登录的请求返回 500 而不是 401：会话很可能仍然有效。

### 钱包登录

钱包登录用 Sign-In with Ethereum（EIP-4361）。`POST /api/v1/auth/wallet/nonce` 返回服务端生成的待签名消息；前端把它原样交给钱包签名（`personal_sign`），再把消息和签名提交给 `POST /api/v1/auth/wallet/login`。每条消息只能用一次，无论登录成败，5 分钟后过期。

把 `SIWE_DOMAIN` 和 `SIWE_URI` 设成前端的域名和源（发起签名的页面与消息里写的不一致时钱包会警告），`SIWE_CHAIN_ID` 设成展示给用户的链。会生成畸形消息的配置在启动时就报错。

### Passkey

Passkey（WebAuthn）是已有账号的另一种登录方式：用户先用别的方式登录，在 `/api/v1/passkeys` 下注册一个 passkey，之后就可以只用它通过 `/api/v1/auth/passkey/options` 和 `/api/v1/auth/passkey/login` 登录。Passkey 登录开的是普通会话，与其它登录方式一样。

把 `PASSKEY_RP_ID` 设成站点的域名（裸域名，不带协议和端口；上线后改它会让所有 passkey 作废），`PASSKEY_ORIGINS` 设成允许创建和使用 passkey 的页面。每次仪式的 challenge 只能用一次，5 分钟后过期。

### MCP 接口

`POST /mcp` 用的是 FastAPI 内置的 MCP server（`app.mcp()`，底层是 FastMCP），走 Model Context Protocol 的 streamable HTTP，无状态：每个 POST 是一次完整的 JSON-RPC 往返，响应是 JSON，任何 worker 都能处理任何请求。`MCP_ENABLED` 为 true（默认）时存在。工具（`get_current_user`、`list_api_keys`，都是只读的）永远以通过认证的用户的身份执行，从不返回 secret。新工具加在 `services/auth/api/mcp/server.py`。

agent 带两种凭证之一：API Key（`X-Api-Key` + `X-Api-Secret`；请求里带了它就只按这把 key 判断），或用户授权给它的 OAuth access token。浏览器的会话令牌在这里不被接受，放在 Cookie 里或当 Bearer 都不行。

### MCP 授权（OAuth 2.1）

本 API 自己就是 MCP 接口的 OAuth 2.1 授权服务器（MCP 授权规范 2026-07-28），第三方 MCP 客户端可以发现它、把用户的浏览器带到授权页、拿到令牌。只有公开客户端：授权码 + PKCE（S256），没有 client secret，没有动态注册。

- 发现：`/mcp` 返回 `401` 时带 `WWW-Authenticate: Bearer resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp", scope="mcp"`；那份文档指出授权服务器，授权服务器的说明在 `/.well-known/oauth-authorization-server`。
- 客户端：在 `MCP_OAUTH_CLIENTS` 里预先登记，或用 Client ID Metadata Document 表明身份（客户端把一个 https 地址当作 `client_id`）。文档只从公网地址抓取，不跟随重定向，最多 5 KB、5 秒，缓存 5 分钟到 24 小时。预先登记的条目永远优先，`client_id` 本身是这种地址时也一样。回调地址必须是 https，或 `localhost` / `127.0.0.1` / `[::1]` 上的 http（端口任意），并且完全一致。
- 授权页：`GET /oauth/authorize` 需要浏览器的会话 Cookie；没有的话重定向到 `MCP_OAUTH_LOGIN_URL?return_to=<授权请求的完整地址>`，登录页登录成功后要跳回 `return_to`。授权页只能回答一次，而且只能由看到它的那个用户回答。
- 令牌：`POST /oauth/token` 用授权码（只有一次机会，60 秒内）换 access token 和一次性的 refresh token。它们是同一个签名方签的 JWT，`token_type` 是 `mcp_access` / `mcp_refresh`，`aud` 是 `<issuer>/mcp`：只能打开 MCP 接口。一次授权就是用户的一个会话，所以 `logout-all` 会结束它。
- 把 `MCP_OAUTH_ISSUER` 设成 API 对外的基础地址（生产环境必须是 https；配错了启动即失败）。`MCP_OAUTH_ENABLED=false` 时没有 OAuth 端点，`/mcp` 只接受 API Key。

### 错误

所有错误都是同一个结构，Google 的 API 错误模型（AIP-193）：

```json
{
  "error": {
    "code": 404,
    "message": "Passkey not found",
    "status": "NOT_FOUND",
    "details": [{ "@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter" }]
  }
}
```

`code` 是 HTTP 状态码，`status` 是规范状态名，唯一的 `ErrorInfo` 里的 `reason` 是客户端用来分支和查翻译表的稳定名字；`message` 是给开发者看的。reason 都定义在 `app/core/errors.py`；通用的那几个由 `docs/api/contract.yaml` 固定。

### 限流

请求按客户端 IP 在 Redis 里计数，所有 worker 和副本共用同一份计数：

| 规则 | 范围 | 默认 |
| --- | --- | --- |
| `api` | `/api/v1` 下的全部接口，以及 `POST /mcp` 和 OAuth 的各个端点 | 每分钟 600 次 |
| `auth` | 密码登录、钱包 nonce、钱包登录、Passkey 登录、续期（同时计入 `api`）；OAuth 的授权页 `/oauth/authorize` 也算 | 每分钟 20 次 |

超出时返回 `429`、reason `RATE_LIMIT_EXCEEDED` 和 `Retry-After` 头。`/health` 和 `/.well-known/jwks.json` 不限流。额度用 `RATE_LIMIT_*` 调整（`api` 在 `app/config/settings.py`，`auth` 在 `services/auth/config.py`），`RATE_LIMIT_ENABLED=false` 关闭。Redis 不可达，或在 `RATE_LIMIT_TIMEOUT_MS`（默认 200）内没有应答时，放行请求并记一条 warning。跨源脚本可以读到 `Retry-After` 和 `X-Request-ID`（两者都在 `Access-Control-Expose-Headers` 里）。

客户端 IP 只有在告诉了服务器信任哪个代理时才有意义。在反向代理后面，uvicorn 要带 `--proxy-headers --forwarded-allow-ips=<代理地址>` 启动（或设置 `FORWARDED_ALLOW_IPS`）；否则所有客户端共用代理的地址和同一个计数器。`deploy/api` 已经为 traefik 配好，见 [deploy/README.md](./deploy/README.md)。

### 可观测性

链路和指标用 OpenTelemetry，`TELEMETRY_ENABLED=true` 时通过 OTLP/HTTP 发出（`TELEMETRY_ENDPOINT` 是 collector 的基础地址，如 `http://localhost:4318`；打开了却没有格式正确的地址，API 和 worker 都拒绝启动）。

- 每个 HTTP 请求是一个 server span，按方法和路由模板命名（`GET /api/v1/api-keys/{api_key_id}`）；SQL 语句、Redis 命令和 MCP 工具调用是它的子 span。请求带了合法的 `traceparent`（W3C Trace Context）就加入那条 trace，否则新开一条。`/health` 不采集。worker 里一次 job 执行、一条被消费的消息各是一个 span。
- 指标：`http.server.request.duration`、数据库连接池、进程运行时（CPU、内存、GC）。
- 无论是否导出，每条日志都带 `trace_id` 和 `span_id`。
- 永远不导出：请求和响应体、请求头、查询串、SQL 参数、Redis 的 key 和 value、异常消息（失败的 span 带异常类型和调用栈；消息在日志里，用同一个 trace ID 查）。
- `TELEMETRY_SAMPLE_RATIO`（默认 1.0）是从本服务开始的 trace 被采集的比例；调用方已做的采样决定照着执行。导出在后台线程里进行，关闭时最多等 5 秒把剩下的发完：collector 挂了只会丢遥测数据，不会让请求失败。

### API 文档

每个服务各有一套；`make dev` 起的认证服务：

- Swagger UI: http://localhost:8000/docs
- Scalar API Reference: http://localhost:8000/scalar
- ReDoc: http://localhost:8000/redoc

## 项目结构

```
app/                       # 共享内核：每个服务都用，不 import 任何服务
├── http/                  # 每个服务共用的 HTTP 零件（不放路由）：create_api()、GET /health、CurrentUserId、限流与分页依赖
├── worker/                # create_worker()、create_task_app()（Procrastinate）、Redis Streams 消费者
├── config/                # 内核配置（pydantic-settings）
├── core/                  # 横切能力：错误、日志、链路追踪、限流、时间；security/（验签、CSRF、加密）
└── db/                    # PostgreSQL + Redis 连接、redis_keys 命名空间
services/
├── auth/                  # 认证服务，唯一的令牌签发方
│   ├── main.py            # API 入口（services.auth.main:app）
│   ├── worker.py          # worker 入口和定时任务（python -m services.auth.worker）
│   ├── config.py          # 本服务的配置
│   ├── api/               # 路由：routes/（/api/v1）、mcp/、oauth/、JWKS
│   ├── services/          # 业务逻辑
│   ├── repositories/      # 数据访问层
│   ├── models/            # ORM 模型（User、ApiKey、Passkey）
│   ├── schemas/           # 请求/响应 Schema
│   ├── security/          # 签发令牌、密码、TOTP、钱包消息、API Key、Cookie
│   └── migrations/        # 本服务的 Alembic 分支
└── example/               # 新业务服务的模板
migrations/                # 各服务共用的 Alembic env.py（见 migrations/README.md）
deploy/                    # 单机 Docker 部署配置，每个运行单元一个 compose
scripts/                   # 运维脚本（导出 OpenAPI、签名密钥、版本同步）
tests/                     # pytest 测试，按服务和业务域分包（tests/auth/、tests/example/ 等）；tests/repositories/ 对着真实 PostgreSQL 跑（make test-db）
```

内核不 import 任何服务，服务之间也不互相 import，靠 HTTP 或 Redis Streams 通信。一个服务内部，API 和 worker 都直接调用同一套业务逻辑，两个入口互不导入。

## 文档库

| 路径 | 说明 |
| --- | --- |
| [docs/README.md](./docs/README.md) | 文档总入口：每类内容放哪 |
| [docs/architecture.md](./docs/architecture.md) | 系统架构：运行单元、模块边界、分层、部署 |
| [docs/product/](./docs/product/README.md) | 产品：是什么、给谁用、业务规则 |
| [docs/features/](./docs/features/README.md) | 每个功能一篇：现在怎么运转、代码在哪、还差什么 |
| [docs/api/](./docs/api/README.md) | 接口文档，含导出的 OpenAPI 定义 |
| [docs/api/contract.yaml](./docs/api/contract.yaml) | 对外接口里必须稳定的那部分约定，写成机器能读的形式；契约测试按它检查后端 |
| [docs/dev/](./docs/dev/README.md) | 本地开发、配置项、代码规范 |
| [docs/changelog/](./docs/changelog/README.md) | 哪天改了什么、下游要做什么 |
| [docs/todo/](./docs/todo/README.md) | 要做的事和搁置的问题 |

AI 协作的工程约定见 [AGENTS.md](./AGENTS.md)，`CLAUDE.md` 只导入它。改动影响接口、配置、数据结构或服务边界时，需同步更新对应文档。

## 主要 API

### Auth（`/api/v1/auth`）

| Method | Path | 说明 |
|--------|------|------|
| POST | /api/v1/auth/register | 注册新用户（需要管理员权限） |
| POST | /api/v1/auth/login | 密码登录 |
| POST | /api/v1/auth/refresh | 刷新 token（refresh token 只能用一次） |
| POST | /api/v1/auth/logout | 登出：结束当前会话 |
| POST | /api/v1/auth/logout-all | 结束当前用户的全部会话 |
| GET | /api/v1/auth/me | 当前用户信息 |
| POST | /api/v1/auth/wallet/nonce | 获取钱包登录要签名的消息（EIP-4361） |
| POST | /api/v1/auth/wallet/login | 钱包登录 |
| POST | /api/v1/auth/passkey/options | 获取 Passkey 登录选项 |
| POST | /api/v1/auth/passkey/login | Passkey 登录 |
| POST | /api/v1/auth/totp/setup | TOTP 初始化 |
| POST | /api/v1/auth/totp/verify | 验证并启用 TOTP |
| POST | /api/v1/auth/totp/disable | 关闭 TOTP |

### API Keys（`/api/v1/api-keys`）

| Method | Path | 说明 |
|--------|------|------|
| POST | /api/v1/api-keys | 创建 API Key |
| GET | /api/v1/api-keys | 列出 API Key |
| PUT | /api/v1/api-keys/{id}/revoke | 撤销 API Key |
| DELETE | /api/v1/api-keys/{id} | 删除 API Key |

### Passkeys（`/api/v1/passkeys`）

| Method | Path | 说明 |
|--------|------|------|
| POST | /api/v1/passkeys/registration/options | 获取 Passkey 注册选项 |
| POST | /api/v1/passkeys | 注册 Passkey |
| GET | /api/v1/passkeys | 列出 Passkey |
| DELETE | /api/v1/passkeys/{id} | 删除 Passkey |

### Common（`/api/docs`）

| Method | Path | 说明 |
|--------|------|------|
| GET | /health | 健康检查（每个服务都有） |
| GET | /.well-known/jwks.json | 验签用的公钥（JWK Set） |
| GET | /api/v1/info | 服务信息 |
| POST | /mcp | 给 AI agent 的 MCP 接口（`MCP_ENABLED` 打开时） |
| GET | /.well-known/oauth-protected-resource[/mcp] | 哪个授权服务器管 `/mcp`（`MCP_OAUTH_ENABLED` 打开时） |
| GET | /.well-known/oauth-authorization-server | OAuth 授权服务器的说明 |
| GET, POST | /oauth/authorize | 授权页和它的回答 |
| POST | /oauth/token | 用授权码或 refresh token 换令牌 |

### example 服务（`/api/v1/example`）

| Method | Path | 说明 |
|--------|------|------|
| GET | /api/v1/example/me | 向登录用户问好（凭认证服务签的令牌） |
| WebSocket | /api/v1/example/ws | WebSocket 连接 |
| WebSocket | /api/v1/example/ws/broadcast | 消息广播 |
