# Redis Key 管理

Redis key 只在两处命名：几个服务共用的 key 在本目录（登录会话 `session.py`，缓存、限流、队列 `cache.py`，公共前缀和 TTL `base.py`）；只有一个服务用的 key 在那个服务的 `redis_keys.py`（如 `services/auth/redis_keys.py` 的一次性挑战、OAuth 客户端文档和用户的会话索引）。两处都用 `base.py` 的 `PREFIX`、`Namespace` 和 `build_key()` 拼。业务代码只负责读写数据，key、前缀和扫描 pattern 都从这两处拿。

## 约定

- 固定 key 使用模块级常量；动态 key 使用带类型注解的具名函数或静态方法。
- 已上线 key 的字符串属于持久化契约，重构只能移动定义，不能静默改名。
- 必须同时集中管理 `SCAN` pattern、Stream、消费组、分布式锁、幂等、缓存 generation 和资源 key。
- 构造函数只做确定性标准化与必要校验，不访问 Redis，不包含业务流程。
- 新增 key 时按归属放：只有一个服务用就放那个服务的 `redis_keys.py`，两个以上服务要用才放本目录；都要补充字符串兼容测试。

Redis key 的过期策略、故障语义和数据敏感性仍由调用方负责；集中命名不代表所有数据都适合使用 Redis 主存。
