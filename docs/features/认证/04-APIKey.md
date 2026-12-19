# 04 · API Key

> 状态：✅ 已上线
>
> 一句话：给程序用的一对凭证（key + secret）。用户登录后自己创建和管理；目前只有 MCP 端点 `/mcp` 接受它。

## 1. 现在长什么样

用户看到的规则见 [认证与用户](../../product/02-认证与用户.md#api-key)，接口见 [api/客户端 TOTP 与 API Key](../../api/客户端/01-认证/03-TOTP与APIKey.md)。管理接口在 `/api/v1/api-keys`，是共享契约固定的路径。

### 创建与管理

- 需要登录。key 以 `dk_` 开头、随机生成；secret 随机生成，只存 bcrypt 哈希，明文只在创建的响应里出现这一次。
- 可以给一个有效期（秒），不给就永不过期。
- 列表新的在前，不含 secret 和哈希；没有值的 `expires_at`、`last_used_at` 不出现。
- 吊销是把它标成不可用，记录还在；删除是删掉记录。两者都只能操作自己的，不是自己的或不存在都是 404。

### 认证

调用方带 `X-Api-Key` 和 `X-Api-Secret` 两个头：

1. 按 key 找一条可用（未吊销）的记录。
2. 检查有效期，再用 bcrypt 校验 secret。
3. 写一次 `last_used_at`，再读出用户，用户必须存在且未停用。

任何一步不过都是 401。请求里带了 `X-Api-Key` 就只按这把 key 判断：secret 不对就是 401，即使同时带着有效的令牌，调用方不会搞错是哪个凭证让它进来的。

### 在哪里被接受

只有 `/mcp`（见 [MCP 工具接口](../MCP/01-工具接口.md)）。`/api/v1` 下的接口都只认登录令牌：代码里有一个「API Key 或令牌都行」的依赖，但没有路由用它。

### 改它要小心

- 每次用 API Key 认证都做一次 bcrypt 校验（cost 12）并写一次数据库，调用频率高的程序会感受到这部分耗时。
- key 没有缓存：吊销、删除、停用账号在下一个请求就生效。

## 2. 数据模型与代码入口

| 表 / 模块 | 位置 | 说明 |
| --- | --- | --- |
| `api_keys` 表 | `services/auth/migrations/versions/20261219_baseline_users_passkeys_api_keys.py`、`services/auth/models/api_key.py` | |
| 仓储 | `services/auth/repositories/api_key_repository.py` | |
| 生成与哈希 | `services/auth/security/apikey.py` | |
| 创建、认证、吊销、删除 | `services/auth/services/service.py` | |
| 认证依赖 | `services/auth/api/dependencies.py` | `get_current_user_from_api_key`、`get_mcp_user` |
| 路由 | `services/auth/api/routes/api_keys.py` | |
| 测试 | `tests/auth/test_api_keys.py`、`tests/repositories/test_api_key_repository.py` | |

## 3. 待办与进度

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| 创建、列出、吊销、删除，`/mcp` 认证 | ✅ | |

## 4. 关键决策

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 未记录 | secret 只存 bcrypt 哈希，明文只返回一次 | 数据库泄露也拿不到可用的 secret |
| 未记录 | 管理接口挂在 `/api/v1/api-keys`，不放在 `/auth` 下 | 共享契约固定的路径 |

## 5. 变更史

| 日期 | 语义上变了什么 |
| --- | --- |
| 2026-11-23 | 时间改为带时区的 UTC 比较：此前在非 UTC 主机上，短有效期的 API Key 创建即过期 |
