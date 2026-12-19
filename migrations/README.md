# migrations/

数据库表结构只由 Alembic 管：应用启动时不建表，模型改了要写 revision。所有服务共用一个库和这一套 Alembic，每个服务的 revision 是一条单独的分支。配置在 `pyproject.toml` 的 `[tool.alembic]`（没有 `alembic.ini`），连哪个库读 `app/config/settings.py`，和各服务的 API、worker 是同一个库。

| 位置 | 是什么 |
| --- | --- |
| `env.py` | 迁移环境：从配置取连接、找出每个服务的模型（`services/<名字>/models` 导出的 `Base`）给 autogenerate、忽略 Procrastinate 的表 |
| `services/<名字>/migrations/versions/` | 这个服务的 revision，一条线，分支名就是服务名。认证服务的分支是 `auth`，第一个是 `baseline` |
| `procrastinate.contrib.alembic:versions` | Procrastinate 自带的 revision（分支名 `procrastinate`），建它的任务表，随依赖升级自动多出新的 |

这些目录都登记在 `[tool.alembic]` 的 `version_locations`。分支之间互不依赖，所以升级用 `heads`（复数）。

`-x service=<名字>`（`make migration SERVICE=<名字>` 会带上）让 autogenerate 和 `alembic check` 只拿这个服务的模型和库比：只看它模型里的表和表名带 `<名字>_` 前缀的表，别的服务的表不会被当成要删的。不带时和所有服务的模型比。

## 常用命令

```bash
make migrate                                   # alembic upgrade heads：把所有分支都升到最新
make migration SERVICE=auth NAME=add_orders    # 按这个服务的模型和库的差别生成新 revision（库要先 make migrate）
uv run alembic current                         # 库现在在哪个版本
uv run alembic heads                           # 每条分支的头
uv run alembic -x service=auth check           # 只比认证服务的模型和库
uv run alembic downgrade auth@-1               # 认证服务的分支退一步（Procrastinate 的 revision 不能退）
uv run alembic upgrade heads --sql             # 只打印 SQL，不执行
```

## 改表结构

1. 改服务的 `models/` 里的模型（如 `services/auth/models/`）：列写 `comment=`，索引、唯一约束写进 `__table_args__`，名字照现有的（`idx_<表>_<列>`）。新服务的表名带 `<服务名>_` 前缀；认证服务的 `users`、`passkeys`、`api_keys` 沿用原名。
2. `make migrate` 把本地库升到最新，再 `make migration SERVICE=<服务> NAME=<slug>`。
3. 读一遍生成的文件再提交：autogenerate 看不出改名（会写成删列加列）、服务端默认值、触发器和 CHECK 约束，这些手写进 `upgrade()` / `downgrade()`。新表要 `updated_at` 自动更新，就在 revision 里照 `baseline` 挂 `update_updated_at_column()` 触发器。
4. `make test-db`：`alembic check` 确认模型和迁移一致（所有服务一起比，也每个服务单独比），认证服务的分支能退回去再升上来。

一次改动一个 revision。两个 git 分支给同一个服务各加了 revision、合并后这个服务出现两个头时，`tests/test_architecture.py` 会失败：用 `uv run alembic heads` 找出这两个头，`uv run alembic merge -m "merge" <头1> <头2>` 合成一条。

## 新服务的第一个 revision

1. 服务的 `models/__init__.py` 导出它自己的 `Base`（自己的 `DeclarativeBase` 子类）和所有模型。
2. 建目录 `services/<名字>/migrations/versions/`，并在 `pyproject.toml` 的 `version_locations` 加一行 `"%(here)s/services/<名字>/migrations/versions"`（`tests/test_architecture.py` 检查）。
3. `make migrate` 后 `make migration SERVICE=<名字> NAME=<slug>`：目录里还没有 revision 时，它从 `base` 开出一条以服务名为标签的新分支，之后的 revision 都接在这个分支的头上。

## 规则

- 主键 `UUID`，值由应用层生成 UUIDv7（模型列 `default=uuid.uuid7`），不用自增、序列或 `Identity`（`tests/test_architecture.py` 检查）。
- 时间一律 `TIMESTAMPTZ`（`DateTime(timezone=True)`），默认 `now()`；`updated_at` 挂 `update_updated_at_column()` 触发器。
- 表和列写注释（`comment=`，英文）；部分索引的 `WHERE` 条件旁写一句为什么。
- 唯一性靠数据库约束表达（应用层映射 `ConflictException`，不做预检查）。
- 敏感字段只存密文或哈希（如 `totp_secret` 加密存储、`secret_hash` 存 bcrypt），禁止明文。
- 已上线的库上，各服务的 API 和 worker 新旧版本会同时跑一会儿：删列、改名分两次发布（先加新的、代码切过去，下一次再删旧的）。
- 系统运行必需的数据（种子数据）也写成 revision 里的 `op.bulk_insert` / `op.execute`。

## 部署

先迁移、再起新版本的 API 和 worker。镜像里带着所有服务的迁移，用同一个镜像一次全部迁到最新：

```bash
docker compose run --rm api alembic upgrade heads   # deploy/api 目录下
```

用 Alembic 之前按 raw SQL 建的库（`users`、`passkeys`、`api_keys` 已经在）不要再跑 `baseline`，先认领再升级：

```bash
uv run alembic stamp baseline && make migrate
```

`baseline` 建出的表结构和原来的 SQL 逐字节一致（`pg_dump --schema-only` 对比过），`stamp` 只记版本、不改表。
