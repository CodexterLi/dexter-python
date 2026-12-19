# 03 · Passkey

> 状态：✅ 已上线
>
> 一句话：已有账号的另一种登录方式：登录后注册一个设备上的 WebAuthn 凭证，之后不用账号密码，只凭它登录；仪式的校验交给 py_webauthn，状态放在一次性挑战存储里。

## 1. 现在长什么样

用户看到的规则见 [认证与用户](../../product/02-认证与用户.md#passkey)，接口和错误见 [api/客户端 Passkey](../../api/客户端/01-认证/02-Passkey.md)。六个接口的路径与 `contract.yaml` 的 `optional-features.passkeys` 一致。

### 注册

- 需要登录。取选项时生成 challenge，放进一次性挑战存储（`PASSKEY_CHALLENGE_TTL_SECONDS`，默认 5 分钟），绑定当前用户。
- 要求可发现凭证：登录时不指明用户，由 passkey 自己说明它属于谁。user handle 是用户 ID 的 16 个字节。
- 用户已有的凭证列在排除列表里，同一个认证器不会注册两次；凭证已注册过答 409。
- 提交时取出 challenge（成败都只有一次机会），校验 origin 在 `PASSKEY_ORIGINS` 里、RP ID 是 `PASSKEY_RP_ID`，通过后存下公钥、签名计数器和标志位。
- challenge 过期或重放、校验没过都是 400 `INVALID_REQUEST`，具体原因只进日志。

### 登录

- 公开接口，受 `auth` 限流。取选项不需要任何账号信息。
- 提交时取出 challenge，按凭证 ID 找到 passkey，核对 user handle 指的就是它的主人，再校验签名、origin 和 RP ID。
- 签名计数器倒退（可能被克隆）就拒绝。
- 通过后把凭证记录（公钥、计数器、标志位）整个更新并写 `last_used_at`，然后开会话，与其它登录方式完全一样。
- 校验失败、challenge 过期或重放是 401 `INVALID_CREDENTIALS`，原因只进日志；停用的账号是 403 `USER_INACTIVE`；存储故障是 500，绝不答成凭证错误。

### 列出与删除

- 只能看、只能删自己的；列表新的在前，任何响应里都不出现凭证材料。
- 删除后它立即不能再登录，已经开的会话不受影响。

### 改它要小心

- `PASSKEY_RP_ID` 上线后不能改：改了，所有已注册的 passkey 都作废。
- `Settings` 加载时校验这几个配置（RP ID 必须是裸域名），配错了启动即失败。

## 2. 数据模型与代码入口

| 表 / 模块 | 位置 | 说明 |
| --- | --- | --- |
| `passkeys` 表 | `services/auth/migrations/versions/20261219_baseline_users_passkeys_api_keys.py`、`services/auth/models/passkey.py` | |
| 仓储 | `services/auth/repositories/passkey_repository.py` | 不 commit，唯一冲突映射成 409 |
| 注册与登录 | `services/auth/services/passkeys.py` | `PasskeyService` |
| 一次性挑战存储 | `services/auth/services/challenges.py` | |
| 路由 | `services/auth/api/routes/passkeys.py`（注册、列表、删除）、`services/auth/api/routes/auth/passkey.py`（登录） | |
| 测试 | `tests/auth/test_passkeys.py`、`tests/auth/test_passkey_repository.py`、`tests/repositories/test_passkey_repository.py` | 用软件认证器跑完整仪式 |

## 3. 待办与进度

| 事项 | 状态 | 说明 |
| --- | --- | --- |
| 注册、登录、列出、删除 | ✅ | |

## 4. 关键决策

| 日期 | 决定 | 为什么，以及为什么不选另一种 |
| --- | --- | --- |
| 2026-11-24 | 只作为已有账号的附加登录方式，不能用来注册 | 未记录 |
| 2026-11-24 | 要求可发现凭证 | 登录时用户什么都不用输入 |
| 2026-11-24 | 校验失败只给通用说法，原因只写日志 | 具体哪一步失败的信息会帮到攻击者 |

## 5. 变更史

| 日期 | 语义上变了什么 |
| --- | --- |
| 2026-11-24 | 加入 passkey 注册与登录 |
