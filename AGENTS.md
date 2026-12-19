# AGENTS.md

本文件用于指导 AI 编码助手（Claude Code、Codex 等）在本仓库中工作，只写每个会话都要记住的事：**这是什么项目、在这里怎么做事、哪些规则不能破**。完整代码规范在 `docs/dev/01-代码规范/`，编写或修改代码前必须遵循；解释、例子和机制说明在 `docs/`，见「去哪看」。`CLAUDE.md` 只有一行 `@AGENTS.md`，导入本文件：规则只写在这里，不在 `CLAUDE.md` 里另写一份。

## 项目概览

<!-- scaffold-only:begin -->
这是 Python 后端脚手架：起新项目用的模板（`make new-project`）。它与 Go 后端脚手架 `dexter-go`、`dexter-full` 遵守同一份接口约定，前端脚手架 `dexter-vite`、`dexter-frontend` 可以换着接。
<!-- scaffold-only:end -->
dexter-python 是基于 FastAPI 的 Python 后端，定位为 **基础设施核心后端**：`app/` 是共享内核，业务都在 `services/<业务>/`，每个服务单独部署 API 和 worker。现有认证服务 `services/auth` 提供：用户认证（JWT 会话、钱包登录 SIWE、Passkey、TOTP）、API Key、按 IP 限流、给 AI agent 的 MCP 接口（`POST /mcp`）及其 OAuth 2.1 授权服务器。业务模板 `services/example` 演示要登录的接口、WebSocket、定时任务和队列消费者。内核提供 PostgreSQL（Alembic 迁移）+ Redis、Procrastinate 定时任务（存 PostgreSQL，可多副本）、Redis Streams 队列、令牌验签和当前用户。本仓库 **不包含 AI/Agent 运行时**；前端位于独立仓库。

技术栈：Python 3.14、FastAPI、SQLAlchemy 2.1 async、asyncpg、Alembic、Redis、Procrastinate（psycopg 3）、OpenTelemetry、mypy strict、uv。

**依赖自带的官方 skill**：写或审查 FastAPI 代码前读 `.agents/skills/fastapi/SKILL.md`，处理 Typer 命令行脚本前读 `.agents/skills/typer/SKILL.md`。Claude Code 从 `.claude/skills/` 读取同一份指南。缺少依赖时跑 `make install`，链接失效时跑 `make skills`，用 `make skills-check` 验证。其它官方指南见[本地开发](docs/dev/02-本地开发.md#依赖的官方-skill)。

升级 FastAPI 后，按新版本 skill 的 `references/upgrading.md` 逐项检查，保留本仓库的分层、安全和接口契约。跑测试并用 `make openapi` 对比升级前后的接口定义。

**语言约定：代码中的一切文本一律使用英文**——注释、docstring、日志、异常与错误消息、OpenAPI 文案（`summary=`、`description=`、`Field(description=...)`）、API/WebSocket 返回消息、SQL/Makefile/YAML/TOML/.env 注释；**`.md` 文档使用中文**。例外：`README.md` 为英文门面，中文版在 `README.zh-CN.md`，两者内容保持同步。

**注释语言**：上述约定中「注释、docstring 使用英文」，在脚手架本身是定了的：脚手架本身的注释一律英文，已经确定：在这里改代码不用问。 <!-- scaffold-only -->
<!-- project-only: **注释语言确认机制**：上述约定中「注释、docstring 使用英文」是默认值，当前状态为 **未确认**。AI 助手（Claude Code、Codex 等）在本仓库 **首次编写业务代码前**，必须先询问开发者：以后新写的注释与 docstring 使用英文还是中文？确认后把本段状态改为确认结果（如「已确认：中文」）并删除询问要求，同时同步更新 `docs/dev/01-代码规范/README.md` 的「语言约定」，之后不再重复询问。选定的语言只用在确认后 **新写的功能和业务代码** 的注释与 docstring 里：项目建出来时带的英文注释一直保持英文，不翻译，改到那些代码时也不换语言；日志、异常与错误消息、OpenAPI 文案、API/WebSocket 返回消息等运行时文本不随选择变化，一律保持英文。 -->

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `make install` | 使用 `uv sync` 安装依赖，链接 FastAPI 和 Typer 官方 skill |
| `make skills` / `make skills-scan` / `make skills-check` | 链接项目选用的 skill、扫描已安装的直接和间接依赖、检查项目链接 |
| `make dev [SERVICE=example PORT=8100]` | 用 FastAPI CLI 启动一个服务的热重载 API，默认 auth（http://localhost:8000） |
| `make worker [SERVICE=example]` | 按 `.env` 配置启动一个服务的后台 worker（scheduler / queue），默认 auth |
| `make docker-build` | 构建统一运行镜像；`docker compose up api worker` 运行 auth，`docker compose --profile example up` 连 example 一起 |
| `make migrate` | `alembic upgrade heads`：把库迁到最新（每个服务一条分支，加上 Procrastinate 的） |
| `make migration SERVICE=auth NAME=add_orders` | 按这个服务的模型和库的差别生成 Alembic revision，生成后要读一遍 |
| `make jwt-key` | 生成一把令牌签名密钥（Ed25519），只打印不写文件 |
| `make lint` | Ruff 检查 + 格式检查，再跑 `make typecheck`、`make docs-check` |
| `make typecheck` | mypy strict（`app/`、`services/`、`scripts/`、`migrations/`，配置在 `pyproject.toml`） |
| `make format` | Ruff 自动修复 + 格式化 |
| `make test` | 运行 pytest；需要真实数据库的测试（`tests/repositories/`）在没有 `TEST_DATABASE_URL` 时跳过 |
| `make test-db` | 起一个一次性的 PostgreSQL 容器，跑 `tests/repositories/`（仓储和迁移，含 `alembic check`），跑完删除 |
| `make openapi` | 把各服务的接口定义导出到 `docs/api/`（不启动服务） |
| `make docs-check` | 检查 `docs/` 与代码是否对得上（dx-docs skill 的 `docs.py check --strict`；没装 skill 时跳过） |
| `make contract-check` | 比较 `docs/api/contract.yaml` 与同级目录下另外四个仓库（`dexter-full`、`dexter-go`、`dexter-vite`、`dexter-frontend`）的副本 <!-- scaffold-only --> |
| `make new-project NAME=shop DIR=../shop` | 从脚手架建新项目（拷贝、改名、`git init`），新项目里不留脚手架的任何痕迹，见 `docs/features/脚手架/01-新建项目.md` <!-- scaffold-only --> |
| `make check-new-project` | 在临时目录里建一个新项目，检查里面没有脚手架的痕迹（`make lint` 也会跑） <!-- scaffold-only --> |
| `make upgrade` | 升级全部依赖，同步 `pyproject.toml` 版本并刷新项目 skill |

Lint 和格式化使用 `uvx ruff`，不是 `uv run ruff`；ruff 不是项目运行依赖（配置见 `ruff.toml`）。

**每次修改代码后必须先 `make format` 再 `make lint`**（含 mypy strict）。涉及业务逻辑、接口行为、数据模型、队列、调度或安全认证的改动必须 `make test`，覆盖不足时补针对性测试；改了模型或迁移再跑 `make test-db`。因环境问题无法运行时，必须在回复中说明原因。

## 架构与目录

`app/` 是 **共享内核**（导入前缀 `app.*`），不放业务；业务在 `services/<业务>/`（导入前缀 `services.*`），每个服务的 API 进程（`main.py`）和 worker 进程（`worker.py`）用同一个镜像，单独部署。全貌见 `docs/architecture.md`。

- `app/api/`：`create_api()` 工厂（中间件、错误处理、`/health`、文档页）、当前用户 `CurrentUserId`（`auth.py`）、限流与分页依赖、路由构造 `api_router()`。
- `app/worker/`：`create_worker()` 工厂、`create_task_app()`（Procrastinate）、`queue/` Redis Streams 消费框架。
- `app/core/` 横切机制（错误、限流、请求 ID、日志、链路追踪、时间；`security/` 验签、CSRF、加密）；`app/db/` 连接与 `redis_keys/`；`app/config/settings.py` 是内核配置的唯一清单，服务自己的配置在 `services/<业务>/config.py`。
- `services/auth/`：认证服务，唯一的令牌签发方。`api/`（`routes/`、`mcp/`、`oauth/`）、`services/`、`repositories/`、`models/`、`schemas/`、`security/`、`migrations/versions/`。
- `services/example/`：业务服务模板，新业务从复制它开始。
- `migrations/` 是各服务共用的 Alembic 环境；`deploy/` 单机部署；`tests/` 按服务和业务域分包。

核心模式：I/O 全部 async；FastAPI `Depends()` 注入 DB session、认证和 service；数据归属按 `user_id` 隔离；API 进程不隐式执行后台任务，scheduler / queue 由 worker 按 `.env` 开关启动，默认全部关闭。

## 分层规范

内核与服务的红线：`app/` 不 import `services/`；服务之间不互相 import；`app/core` 的机制代码只依赖标准库（这三条 `tests/test_architecture.py` 守着）。服务不查对方的表，同步调用走 HTTP、异步走 Redis Streams。新项目先只有一个业务服务，需要时再拆。

服务内部依赖只能沿 `API / Worker → (Application / UseCase) → Service → Repository → Model / Infrastructure` 向下。每层允许依赖什么见 `docs/architecture.md` 第 4 节。硬性禁止：

- 服务的 API（`main.py`、`api/`）与 worker（`worker.py`）互相导入，或下面的层反向导入任一入口；内核的 `app.api` 与 `app.worker` 同样互不导入。两边复用业务逻辑时直接调共享 service 或 usecase。
- API 路由里写 SQLAlchemy 查询，或直接串联多个 repository / 外部服务。
- Service 依赖 FastAPI `Request` / `Response` 或 HTTP-only schema。
- Repository 发消息、写缓存、调 HTTP、处理 WebSocket。
- job / consumer 里写 SQLAlchemy 查询或直接 import repository：它们只做薄触发器，业务放 service。任务名以服务名加点开头，队列就是服务名（`create_worker()` 检查）。

UseCase 按需引入，不预建；**任何时候都不预建空目录**。服务的目录、加一个服务的步骤、什么进内核，见 `docs/dev/01-代码规范/02-分层与目录.md`。

## 接口与错误契约

- **接口约定文件**：`docs/api/contract.yaml` 把对外接口里必须稳定的部分（错误体、令牌、钱包登录消息、分页等）写成机器能读的形式，`tests/test_shared_contract.py` 拿实际响应对照它。改它就是改对外契约，先想清楚下游，步骤见 `docs/dev/04-改接口.md`。
- **共享契约**：`docs/api/contract.yaml` 是三个后端脚手架（`dexter-full`、`dexter-go`、`dexter-python`）共同遵守、两个前端脚手架（`dexter-vite`、`dexter-frontend`）按它对接的约定，五个仓库里的副本必须逐字节相同。不要单独改、移动或格式化它；要改就改一份、拷到另外四个仓库、跑 `make contract-check`、让各仓库测试通过。 <!-- scaffold-only -->
- **接口定义**：完整定义由 FastAPI 从代码导出到 `docs/api/`（`make openapi`），不另写规范文件；改了接口就重新导出。OpenAPI 文案用英文写在装饰器参数和 `Field(description=...)` 里，路由函数不写 docstring。
- **令牌**：只有 auth 签发，签发只走 `services/auth/security/tokens.py`；验签只走内核 `app/core/security/jwt.py`，不要在别处直接调 PyJWT。路由不自己验令牌：auth 里用 `CurrentUser` 等依赖，其它服务用内核的 `CurrentUserId`。新增登录方式必须走 `AuthService.start_session()`，不要直接签令牌：不指向存活会话的本系统令牌一律 401。`JWT_PUBLIC_KEYS`（auth 的公钥：其它服务验签用，auth 轮换后留旧公钥用）和 `JWT_TRUSTED_PUBLIC_KEYS`（其它签发方，不查会话）不要混用。`ACCESS_TOKEN_EXPIRE_MINUTES` 保持短。机制见 `docs/features/认证/01-会话与令牌.md`。
- **故障不是 401**：只有 `InvalidTokenException` 答 401；Redis、数据库故障是 500，不要吞成 401（回归测试 `tests/auth/test_sessions.py`、`tests/auth/test_token_routes.py`）。
- **限流**：新挂到 `/api/v1` 下的 router 必须带 `API_ROUTER_OPTIONS`（`app/api/dependencies.py`；`tests/test_rate_limit.py` 逐条路由检查）；auth 发令牌的接口另加 `dependencies=[Depends(limit_auth_requests)]`。业务服务的路径都在 `/api/v1/<服务名>/` 下（`tests/test_architecture.py` 检查）。
- **钱包登录**：消息排版逐字节固定，与 `contract.yaml` 的测试向量一致，不要改任何一个字符，也不要接受客户端自己拼的消息。
- **Passkey**：`PASSKEY_RP_ID` 上线后不能改（所有 passkey 作废）；校验失败的原因只进日志。
- **MCP**：工具从闭包里拿已认证的用户，**绝不从参数里读用户**；工具改名会让调用它的 agent 全部失效；`/mcp` 不接受浏览器会话令牌。OAuth 授权页不要加 CSP 的 `form-action`。见 `docs/features/MCP/`。
- **响应**：路由模块一律用 `app.api.routing.api_router()` 创建 router，不要直接写 `APIRouter()`（`tests/test_api_contract.py` 检查）；成功直接返回数据，分页用 `page_response(...)`；没有值的字段省略、不返回 `null`，schema 说明里也不要写「null 表示…」。
- **错误**：可预期失败抛 `app.core.exceptions` 子类或领域异常，reason 固定、具体情况写进 `message`，不要在路由里拼错误体；禁止裸 `ValueError`、裸 dict、按异常消息字符串匹配。reason 全部定义在 `app/core/errors.py`，UPPER_SNAKE_CASE，发布后不改名、不复用；七个通用 reason 不表达别的意思。校验失败是 400 / `INVALID_REQUEST`，不是 422。机制见 `docs/features/接口约定/01-错误与响应.md`。
- **请求 ID 与追踪**：`RequestIDMiddleware` 必须最后注册（最外层）；不手工拼 trace / request ID；span 的名字和属性里不放请求体、请求头、查询串、SQL 参数、Redis key / value、异常消息。见 `docs/features/可观测性/01-请求ID与链路追踪.md`。
- `GET /health` 由 `create_api()` 给每个服务装上，响应结构不改，新增依赖时在 `app/api/health.py` 加探针。
- 对外错误消息与日志不得泄露密码、JWT、API secret、TOTP secret、私钥、连接信息、SQL、第三方 token。

调用方看到的通用约定（前缀、认证方式、错误体与 reason 表、分页、限流、CSRF）写在 `docs/api/README.md`。

## 工程约束

- **数据访问**：SQLAlchemy 查询只出现在 repository；事务边界由 service / usecase 控制。主键统一 **UUIDv7 应用层生成**（`default=uuid.uuid7`），禁止自增。时间列一律 `TIMESTAMPTZ`，只用 `app.core.time.utc_now()`，禁止 `.replace(tzinfo=None)`（`tests/test_architecture.py` 守着）。表结构只由 Alembic 管：禁止 `create_all()`，每个服务的迁移是一条单独的分支，改了模型就 `make migration SERVICE=<服务> NAME=<slug>` 生成 revision 并读一遍，`make test-db` 的 `alembic check` 守着模型和迁移一致，细则见 `migrations/README.md`。
- **类型**：`make typecheck` 是 mypy strict，函数参数和返回值都写类型、泛型写全参数。第三方库类型比实际宽时用 `cast` 写明形状并注释原因，不用 `# type: ignore`。
- **配置**：内核配置只在 `app/config/settings.py`，服务自己的配置只在 `services/<业务>/config.py`（auth 不带前缀，其它服务用 `<服务名>_` 前缀），两边字段不重名；禁止硬编码环境相关配置与密钥。`.env` 只放敏感项（**不得有可用默认值**）和随环境变化的非敏感项；稳定项只在 `Settings` 给默认值。新增敏感或环境相关配置同步 `.env.example` 和 `docs/dev/03-配置项.md`。
- **Redis key** 统一定义在 `app/db/redis_keys/`（内核和登录会话）或 `services/<业务>/redis_keys.py`（服务独有），业务代码不拼完整 key。
- **测试**：按服务和业务域分包放 `tests/<domain>/`（带 `__init__.py`）；不连真实 Redis、不 sleep，用 `tests/conftest.py` 的 `redis`、`clock`、`interleaving_redis`；仓储对着真实 PostgreSQL 测（`make test-db`）。修 bug 先写复现测试。写法见 `docs/dev/01-代码规范/06-测试与工具.md`。
- **防臃肿**：先查后写、YAGNI、删除优于保留；规模参考值（函数 50 行、文件 500 行，是提醒不是硬限制）与完整守则见 `docs/dev/01-代码规范/01-规模与注释.md`。

**已知技术债（禁止效仿）**：认证域里 service / repository 抛裸 `ValueError`、登录路由按消息字符串分 400/401、repository 预检查唯一性并自行 commit、`TOTP_ENCRYPTION_SALT` 带可用默认值。新代码不得复制这些模式，正确做法见 `docs/dev/01-代码规范/03-错误与异步.md` 的「已知的偏差」，修复排在 `docs/todo/README.md`。

## 文档

文档在 `docs/`，分类和写法见 `docs/README.md`。改了代码，同一次改动里更新文档，不留到以后：

- 行为变了：改 `docs/features/` 下对应的那一篇。加了新的业务域：新建一篇。
- 接口增、改、删：更新 `docs/api/`。接口定义是导出的，跑 `make openapi` 重新导出。
- 有下游看得见的变化：在 `docs/changelog/` 这个月的文件里加一行。
- 收尾前跑 `make docs-check`，它不过就不算做完。

`README.md`（英文）与 `README.zh-CN.md`（中文）内容保持同步；命令、目录或对外能力变化时两份都要更新。

### 去哪看

`docs/` 不会自动读入，用到时去读：

| 入口 | 讲什么 |
| --- | --- |
| `docs/README.md` | 文档总入口：每类内容放哪 |
| `docs/architecture.md` | 运行单元、目录与模块边界、分层、外部依赖、架构决策 |
| `docs/features/` | 每个功能现在怎么运转、代码在哪、还差什么；有哪些域见 `docs/features/README.md` |
| `docs/api/` | 接口文档与导出的 OpenAPI 定义、通用约定、接口约定文件 |
| `docs/dev/01-代码规范/` | 写代码的完整规范：命名、分层与目录、错误、FastAPI、数据与配置、测试 |
| `docs/dev/02-本地开发.md`、`docs/dev/03-配置项.md` | 怎么跑起来、每个配置项管什么 |
| `docs/product/` | 产品定位与业务规则 |
| `docs/todo/README.md` | 要做的事、搁置的问题、读代码时发现的疑点 |

## 边界

- 提交代码前必须先询问用户是否需要 commit；用户明确要求 commit 后，默认同时允许 push，无需再次询问。
- 在默认分支上先开分支，除非用户明确要求直接在当前分支提交。
- 提交信息使用 Conventional Commit 前缀 + 中文说明（`feat:`、`fix:`、`docs:`、`refactor:`、`chore:` 等）。简单改动用单行；非平凡改动第一行 `type: 中文标题`，空行后用中文 `- ` bullet 列出关键改动点，文件或模块名用反引号标注。
- 修改架构说明、命令、目录或服务边界时，同步更新本文件（`CLAUDE.md` 只导入本文件，不用改）以及 `docs/architecture.md`；涉及代码写法约定的改动同步更新 `docs/dev/01-代码规范/`。
