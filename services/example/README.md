# services/example

The **template** for a business service: a new business starts by copying this directory, renaming it and adding or removing what it needs. It is built on the shared kernel `app/` and demonstrates the few things a business service needs, with no business of its own.

```bash
make dev SERVICE=example PORT=8100   # http://localhost:8100/docs
make worker SERVICE=example          # first switch on SCHEDULER_ENABLED or QUEUE_WORKER_ENABLED in .env
docker compose --profile example up  # runs its API (port 8100) and worker in containers; first fill in JWT_PRIVATE_KEY and JWT_PUBLIC_KEYS in .env (make jwt-key)
```

## What the template contains

| File | Role |
| --- | --- |
| `main.py` | API entry point: `create_api()` builds the application and mounts this service's routes; a startup check confirms there is a public key to verify tokens with (production needs `JWT_PUBLIC_KEYS`), and refuses to start without one |
| `worker.py` | Worker entry point: `create_worker("example", ...)`, one scheduled job `example.tick`, registers the consumers |
| `config.py` | This service's Settings, environment variable prefix `EXAMPLE_` (such as `EXAMPLE_GREETING`) |
| `api/routes.py` | `GET /api/v1/example/me`: recognizes the signed-in user with the kernel's `CurrentUserId` |
| `api/websocket.py` | `/api/v1/example/ws` (echo + heartbeat), `/api/v1/example/ws/broadcast` (broadcast) |
| `consumers.py` | A Redis Streams consumer, started when `QUEUE_WORKER_CONSUMERS` lists `"example"` |

The full directory layout of a service (`services/`, `repositories/`, `models/`, `clients/`, `migrations/`, etc.) is in the section on a service's directories in the code style guide `docs/dev/01-代码规范/02-分层与目录.md`: **create each one only when it is used**.

## Turning it into a real service

Follow the steps for adding a service in `docs/dev/01-代码规范/02-分层与目录.md` one by one. The main points:

1. Replace `SERVICE`, the route prefix `/api/v1/example`, the job names `example.*`, the consumer name and the `EXAMPLE_` prefix with the new name.
2. Recognize users only with `CurrentUserId`, which gives only the user ID; for anything else about the user, call the auth service's API, wrapped in `clients/auth.py`.
3. When it has tables, `models/__init__.py` exports this service's `Base`, table names start with the service name, `version_locations` in `pyproject.toml` gets this service's migration directory, and then `make migration SERVICE=<name> NAME=<slug>`.
4. Tests go in `tests/<name>/`; `docker-compose.yaml`, the `openapi` target of the `Makefile` and `deploy/` each get an entry modeled on example and auth.
