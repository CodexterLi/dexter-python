# 限流

按客户端 IP 限制请求频率，挡刷接口和撞库。计数器在 `app/core/rate_limit.py`，通用规则和依赖在内核 `app/http/dependencies.py`，auth 发令牌接口的规则在 `services/auth/api/dependencies.py`。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-按IP限流](01-按IP限流.md) | 两条规则、固定窗口、故障放行、客户端 IP 从哪来 | ✅ 已上线 |
