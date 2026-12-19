# 接口约定

所有接口共用的行为：错误体和响应外壳怎么生成，跨源的写请求怎么拦。调用方看到的约定写在 [api/README](../../api/README.md#通用约定)，这里写系统怎么做到。代码在 `app/core/errors.py`、`app/core/exceptions.py`、`app/core/responses.py`、`app/http/routing.py`、`app/core/security/csrf.py`。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-错误与响应](01-错误与响应.md) | AIP-193 错误体、reason、校验失败 400、省略 `null`、OpenAPI 的改正 | ✅ 已上线 |
| [02-跨源防护](02-跨源防护.md) | 按来源拦截跨源写请求，与 CORS 的关系 | ✅ 已上线 |
