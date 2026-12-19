# 05 · 密码登录与 TOTP

> 状态：✅ 已上线
>
> 一句话：用户名加密码登录，开了两步验证（TOTP）的账号还要带 6 位验证码；有密码的账号只能由超级管理员创建。

## 1. 现在长什么样

用户看到的规则见 [认证与用户](../../product/02-认证与用户.md#密码登录)，接口见 [api/客户端 认证](../../api/客户端/01-认证/README.md) 和 [TOTP 与 API Key](../../api/客户端/01-认证/03-TOTP与APIKey.md)。

### 创建账号

- `POST /api/v1/auth/register` 要求当前用户是超级管理员，否则 403。用户名 3–50 个字符、邮箱合法、密码至少 8 个字符，密码用 bcrypt 哈希后存。
- 用户名或邮箱已被占用答 400（不是 409）：仓储先查重再插入，用的是裸 `ValueError`，见 [todo](../../todo/README.md) 的 01、02。
- 代码里没有创建第一个超级管理员的途径（没有命令、没有 seed 数据），只能直接改数据库。
- 钱包第一次登录时自动建的账号没有密码，用不了密码登录，见 [钱包登录](02-钱包登录.md)。

### 登录

`POST /api/v1/auth/login`，受 `auth` 限流：

1. 按用户名找用户、用 bcrypt 校验密码。用户不存在、没有密码、密码不对，一律 401。
2. 账号已停用：401。
3. 开了 TOTP：没带验证码是 400，验证码不对是 401。
4. 开会话、下发两个 Cookie，并更新最后登录时间。

第 1–3 步的失败由 service 抛裸 `ValueError`，路由按消息里有没有 `TOTP code required` 决定答 400 还是 401。这是已知的偏差，见 [代码规范](../../dev/01-代码规范/03-错误与异步.md#已知的偏差禁止效仿)。

### TOTP

- `setup`：生成 secret，加密后写进用户记录，返回 secret 和 `otpauth://` 地址（签发方名字是 `TOTP_ISSUER`）。这一步不打开两步验证。
- `verify`：用存下的 secret 校验 6 位验证码，对了才打开。
- `disable`：关闭两步验证并清掉 secret；没开时答 400。
- secret 用 Fernet 加密，密钥由 `SECRET_KEY` 加盐 `TOTP_ENCRYPTION_SALT` 经 PBKDF2 派生；解密失败时按明文处理（兼容早期未加密的数据）。
- 三个接口都只要求登录。`disable` 不要求验证码，已开启时再调 `setup` 会直接换掉 secret，这两点记在 [读代码时发现的疑点](../../todo/09-读代码时发现的疑点.md)。

### 改它要小心

- 换 `SECRET_KEY` 或 `TOTP_ENCRYPTION_SALT` 会让已存的 TOTP secret 全部解不开，开了两步验证的用户就登录不了。
- `TOTP_ENCRYPTION_SALT` 带着一个可用的默认值，生产环境也不拒绝，见 [todo](../../todo/README.md) 的 03。

## 2. 数据模型与代码入口

| 表 / 模块 | 位置 | 说明 |
| --- | --- | --- |
| `users` 表 | `services/auth/migrations/versions/20261219_baseline_users_passkeys_api_keys.py`、`services/auth/models/user.py` | 密码哈希、TOTP secret 与开关、超级管理员标志 |
| 仓储 | `services/auth/repositories/user_repository.py` | |
| 登录、注册、TOTP | `services/auth/services/service.py` | |
| 密码哈希 | `services/auth/security/password.py` | |
| TOTP 与 secret 加密 | `services/auth/security/totp.py` | |
| 路由 | `services/auth/api/routes/auth/login.py`、`services/auth/api/routes/auth/register.py`、`services/auth/api/routes/auth/totp.py` | |
| 测试 | `tests/auth/test_auth_service.py`、`tests/repositories/test_user_repository.py` | |

## 3. 待办与进度

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| 密码登录、超级管理员建账号、TOTP | ✅ | |
| 错误改用领域异常，去掉按消息字符串分状态码 | ⬜ | 看板的 01 |

## 4. 关键决策

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 未记录 | 没有自助注册：有密码的账号只能由超级管理员创建 | 未记录 |
| 未记录 | TOTP secret 加密存储 | 数据库泄露时不至于连两步验证一起失守 |

## 5. 变更史

| 日期 | 语义上变了什么 |
| --- | --- |
