# migrations/

Only Alembic manages the database schema: the application creates no tables at startup, and a model change needs a revision. All services share one database and this one Alembic setup, and each service's revisions form a branch of their own. The configuration is in `[tool.alembic]` of `pyproject.toml` (there is no `alembic.ini`); which database to connect to is read from `app/config/settings.py`, the same database the services' APIs and workers use.

| Location | What it is |
| --- | --- |
| `env.py` | The migration environment: takes the connection from the configuration, collects each service's models (the `Base` exported by `services/<name>/models`) for autogenerate, ignores Procrastinate's tables |
| `services/<name>/migrations/versions/` | That service's revisions, in one line; the branch name is the service name. The auth service's branch is `auth`, and its first revision is `baseline` |
| `procrastinate.contrib.alembic:versions` | The revisions Procrastinate ships (branch name `procrastinate`), which create its job tables; new ones appear automatically as the dependency is upgraded |

These directories are all listed in `version_locations` of `[tool.alembic]`. The branches do not depend on each other, so upgrades use `heads` (plural).

`-x service=<name>` (which `make migration SERVICE=<name>` passes) makes autogenerate and `alembic check` compare only this service's models with the database: only the tables in its models and the tables whose names start with `<name>_` are looked at, so another service's tables are not taken as tables to drop. Without it, the comparison uses the models of every service.

## Common commands

```bash
make migrate                                   # alembic upgrade heads: bring every branch to the latest
make migration SERVICE=auth NAME=add_orders    # generate a new revision from the difference between this service's models and the database (make migrate the database first)
uv run alembic current                         # which version the database is at now
uv run alembic heads                           # the head of each branch
uv run alembic -x service=auth check           # compare only the auth service's models with the database
uv run alembic downgrade auth@-1               # step the auth service's branch back by one (Procrastinate's revisions cannot be downgraded)
uv run alembic upgrade heads --sql             # print the SQL only, do not run it
```

## Changing the schema

1. Change the models in the service's `models/` (such as `services/auth/models/`): give columns a `comment=`, put indexes and unique constraints in `__table_args__`, and name them like the existing ones (`idx_<table>_<column>`). A new service's table names start with `<service>_`; the auth service's `users`, `passkeys` and `api_keys` keep their original names.
2. `make migrate` brings the local database to the latest, then `make migration SERVICE=<service> NAME=<slug>`.
3. Read the generated file before committing it: autogenerate does not see renames (it writes them as dropping a column and adding one), server-side defaults, triggers and CHECK constraints; write those into `upgrade()` / `downgrade()` by hand. When a new table needs `updated_at` updated automatically, attach the `update_updated_at_column()` trigger in the revision, the way `baseline` does.
4. `make test-db`: `alembic check` confirms the models and the migrations agree (for all services together, and for each service on its own), and the auth service's branch can be downgraded and upgraded again.

One revision per change. When two git branches each add a revision to the same service and the merge leaves that service with two heads, `tests/test_architecture.py` fails: find the two heads with `uv run alembic heads` and join them with `uv run alembic merge -m "merge" <head1> <head2>`.

## A new service's first revision

1. The service's `models/__init__.py` exports its own `Base` (its own `DeclarativeBase` subclass) and all its models.
2. Create the directory `services/<name>/migrations/versions/` and add the line `"%(here)s/services/<name>/migrations/versions"` to `version_locations` in `pyproject.toml` (checked by `tests/test_architecture.py`).
3. `make migrate`, then `make migration SERVICE=<name> NAME=<slug>`: while the directory has no revision yet, it starts a new branch from `base` labeled with the service name, and every later revision follows the head of that branch.

## Rules

- Primary keys are `UUID`, with UUIDv7 values generated in the application (model column `default=uuid.uuid7`); no auto-increment, sequences or `Identity` (checked by `tests/test_architecture.py`).
- Time is always `TIMESTAMPTZ` (`DateTime(timezone=True)`), defaulting to `now()`; `updated_at` gets the `update_updated_at_column()` trigger.
- Tables and columns have comments (`comment=`, in English); next to the `WHERE` condition of a partial index, a sentence says why.
- Uniqueness is expressed with database constraints (the application maps it to `ConflictException` and does no pre-check).
- Sensitive fields store only ciphertext or hashes (such as `totp_secret` stored encrypted and `secret_hash` storing bcrypt); plain text is forbidden.
- On a live database, the old and new versions of each service's API and worker run side by side for a while: dropping or renaming a column takes two releases (add the new one and switch the code over first, drop the old one in the next release).
- Data the system needs to run (seed data) is also written as `op.bulk_insert` / `op.execute` in a revision.

## Deployment

Migrate first, then start the new version of the API and the worker. The image carries the migrations of every service; the same image brings them all to the latest at once:

```bash
docker compose run --rm api alembic upgrade heads   # in deploy/api
```

A database created from raw SQL before Alembic (`users`, `passkeys` and `api_keys` already exist) must not run `baseline` again; claim it first, then upgrade:

```bash
uv run alembic stamp baseline && make migrate
```

The schema `baseline` creates is byte-identical to the original SQL (compared with `pg_dump --schema-only`); `stamp` only records the version and does not change any table.
