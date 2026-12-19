# 后台任务

每个服务的 worker 进程承载的两种后台角色：定时任务和队列消费。框架在内核：`create_worker()` 在 `app/worker/factory.py`，定时任务在 `app/worker/scheduler.py`，队列消费在 `app/worker/queue/`；具体的任务和消费者写在各服务的 `worker.py`、`consumers.py`。

## 篇目

| 篇 | 内容 | 状态 |
| --- | --- | --- |
| [01-定时任务](01-定时任务.md) | Procrastinate、job 怎么登记和执行、每个服务只领自己的队列、多副本只跑一次；还没有业务 job | 🔄 部分 |
| [02-队列消费](02-队列消费.md) | Redis Streams 消费组、重试与死信；还没有业务消费者 | 🔄 部分 |
