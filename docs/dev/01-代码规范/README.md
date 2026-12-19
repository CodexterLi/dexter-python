# 01 · Python 代码规范

> 基于 [PEP 8](https://peps.python.org/pep-0008/)、[Google Python Style Guide](https://google.github.io/styleguide/pyguide.html) 和 [fastapi-best-practices](https://github.com/zhanymkanov/fastapi-best-practices) 整理。
>
> 系统现在的结构和分层见 [architecture.md](../../architecture.md)，文档放哪见 [docs/README.md](../../README.md)；本规范只约束「代码怎么写」。根目录的 `AGENTS.md` 只留每个会话都要记住的硬规则，展开的写法和理由在这里。

## 篇目

这一篇写语言、命名、类型注解和基本风格，其余分篇：

| 篇 | 内容 |
| --- | --- |
| [01-规模与注释](01-规模与注释.md) | 函数、文件的参考规模，防臃肿的守则，注释与 docstring |
| [02-分层与目录](02-分层与目录.md) | 内核与服务的边界、服务内分层的硬性禁止、后台任务、服务的目录与新建步骤、共享机制代码、常量放哪 |
| [03-错误与异步](03-错误与异步.md) | 领域异常与错误 reason、异常链、异步与后台任务、Redis key |
| [04-FastAPI与接口](04-FastAPI与接口.md) | 薄路由、响应契约、请求 ID、链路追踪、OpenAPI 文案、认证与限流的接入 |
| [05-数据配置与日志](05-数据配置与日志.md) | SQLAlchemy、主键与时间、缓存、配置项、日志字段 |
| [06-测试与工具](06-测试与工具.md) | 测试目录、写法、隔离与替身、常用命令 |

## 语言约定

- 代码中的一切文本一律使用 **英文**：注释、docstring、日志消息、异常与错误消息、OpenAPI 文案（`summary=` / `description=` / `Field(description=...)`）、API 与 WebSocket 返回消息、SQL/Makefile/YAML/TOML/.env 注释。
- 只有 `.md` 文档使用中文。
- 例外：根目录的 `README.md` 是英文门面，中文版是 `README.zh-CN.md`，两份内容保持同步；命令、目录或对外能力变化时两份都要更新。
- 脚手架本身的注释一律英文，已经确定：在这里改代码不用问。 <!-- scaffold-only -->
<!-- project-only: - 注释与 docstring 的英文要求是默认值，当前状态为 **未确认**：AI 助手在本仓库首次编写业务代码前，应先询问开发者以后新写的注释用英文还是中文，确认后更新本条与根目录 `AGENTS.md` 的「注释语言确认机制」段落。选定的语言只用在之后新写的功能和业务代码里，项目建出来时带的英文注释一直保持英文、不翻译，改到那些代码时也不换语言；日志、异常消息、OpenAPI 文案等其余代码文本不随该选择变化，一律保持英文。 -->
- 路由函数 **不写 docstring**：FastAPI 本身支持用 docstring 充当 OpenAPI description，本仓库刻意收紧为「文案只写在装饰器参数」，保证单一来源、避免与 `summary` 重复。
- 错误消息风格：短句、首字母大写、不带句号（`"Invalid API key"`）；日志消息简洁陈述（`f"User {username} logged in"`）。

## 命名规范

### 模块和文件

```python
# ✅ Good - snake_case, short and meaningful
user_repository.py
api_key.py

# ❌ Bad
userRepository.py
APIKey.py
```

### 变量和函数

```python
# ✅ Good - snake_case, functions start with a verb
user_id = uuid.uuid7()


async def get_user_by_id(user_id: UUID) -> User | None: ...


# ❌ Bad
userId = 123  # camelCase


def GetUserById(): ...  # PascalCase function
def data(): ...  # meaningless name
```

### 类、常量、异常

```python
# ✅ Good
class ApiKeyService: ...


class InvalidCredentialsException(UnauthorizedException): ...  # business semantics in the name


ACCESS_TOKEN_COOKIE_NAME = "access_token"


# ❌ Bad
class api_key_service: ...


class MyError(Exception): ...  # says nothing about the failure


accessTokenCookieName = "access_token"
```

> 说明：PEP 8 建议异常类用 `Error` 后缀；本仓库统一使用 `Exception` 后缀，与 FastAPI 的 `HTTPException` 及既有代码保持一致。两者取其一、全库统一，不混用。

### 布尔和私有成员

```python
# ✅ Good
is_active, has_permission, can_retry
def _verify_signature(...) -> bool: ...  # private helper with leading underscore

# ❌ Bad
active_flag, permission, retry  # cannot tell these are booleans
```

### 缩写一致性

```python
# ✅ Good - abbreviations follow the surrounding case style
user_id, api_key, http_client, jwt_payload, db_session


class HTTPClientConfig: ...


# ❌ Bad
userID, apikey, Http_client, JWTpayload
```

### Schema 和枚举

```python
# ✅ Good - XxxRequest / XxxResponse; StrEnum with UPPER members
class LoginRequest(BaseModel): ...


class TokenResponse(BaseModel): ...


class ApiKeyStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"


# ❌ Bad
class LoginDTO(BaseModel): ...


STATUS_ACTIVE = "active"  # bare constants scattered through business code
```

## 类型注解

```python
# ✅ Good - modern syntax; annotate all public signatures including returns
async def get_by_id(self, user_id: UUID) -> User | None: ...
def group_by_user(keys: list[ApiKey]) -> dict[UUID, list[ApiKey]]: ...


# ❌ Bad - legacy typing aliases / missing annotations
from typing import Optional, List


async def get_by_id(self, user_id) -> Optional[User]: ...
```

```python
# ✅ Good - Annotated dependency aliases defined once, reused across routes
DBSessionDep = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


async def me(current_user: CurrentUser) -> Any: ...


# ❌ Bad - repeating Depends(...) inline in every route signature
async def me(current_user: User = Depends(get_current_user)) -> Any: ...
```

## 代码风格

### 导入

```python
# ✅ Good - stdlib / third-party / first-party groups (ruff isort enforces)
from datetime import UTC, datetime

from fastapi import APIRouter
from sqlalchemy import select

from app.core.logging import logger
from app.core.time import utc_now
```

函数内 import 仅允许用于打破循环依赖或延迟加载重依赖，且必须留英文注释说明原因。

### 早返回

```python
# ✅ Good - guard clauses keep nesting flat
async def get_token_from_header(request: Request) -> str | None:
    auth = request.headers.get("Authorization")
    if not auth:
        return None

    for prefix in ("Bearer ", "MCP "):
        if auth.startswith(prefix):
            return auth[len(prefix) :]
    return None


# ❌ Bad - else ladders and 4+ levels of nesting
```

### 推导式

```python
# ✅ Good - one clear transform
enabled = {job_id: job for job_id, job in registry.items() if job.config.enabled}

# ❌ Bad - nested multi-condition comprehension; write a plain loop instead
result = [f(x) for xs in data if xs for x in xs if g(x) and h(x)]
```

### 字符串

```python
# ✅ Good - f-string
logger.info(f"Worker starting, instance_id={instance_id}")

# ❌ Bad
logger.info("Worker starting, instance_id=" + str(instance_id))
```

