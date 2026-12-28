# AGENTS.md

This file guides AI coding assistants (Claude Code, Codex, etc.) working in this repository. It holds only what every session must remember: **what this project is, how work is done here, and which rules must not be broken**. The full code style guide is in `docs/dev/01-代码规范/` and must be followed before writing or changing code; explanations, examples and how things work are in `docs/`, see "Where to look". `CLAUDE.md` holds a single line, `@AGENTS.md`, which imports this file: rules are written here only, never a second copy in `CLAUDE.md`.

## Project overview

<!-- scaffold-only:begin -->
This is the Python backend scaffold: the template new projects start from (`make new-project`). It follows the same API contract as the Go backend scaffolds `dexter-go` and `dexter-full`, and the frontend scaffolds `dexter-vite` and `dexter-frontend` can be plugged into any of them.
<!-- scaffold-only:end -->
dexter-python is a FastAPI-based Python backend, positioned as an **infrastructure core backend**: `app/` is the shared kernel, business lives in `services/<service>/`, and each service deploys its own API and worker. The existing auth service `services/auth` provides user authentication (JWT sessions, wallet login with SIWE, passkeys, TOTP), API keys, per-IP rate limiting, an MCP endpoint for AI agents (`POST /mcp`) and its OAuth 2.1 authorization server. The business template `services/example` demonstrates an endpoint that requires login, WebSocket, a scheduled job and a queue consumer. The kernel provides PostgreSQL (Alembic migrations) + Redis, Procrastinate scheduled jobs (stored in PostgreSQL, safe with multiple replicas), Redis Streams queues, token verification and the current user. This repository **contains no AI/agent runtime**; the frontend lives in a separate repository.

Tech stack: Python 3.14, FastAPI, SQLAlchemy 2.1 async, asyncpg, Alembic, Redis, Procrastinate (psycopg 3), OpenTelemetry, mypy strict, uv.

**Official skills bundled with dependencies**: read `.agents/skills/fastapi/SKILL.md` before writing or reviewing FastAPI code, and `.agents/skills/typer/SKILL.md` before working on Typer command-line scripts. Claude Code reads the same guides from `.claude/skills/`. Run `make install` when dependencies are missing, `make skills` when the links are broken, and verify with `make skills-check`. For other official guides see [local development](docs/dev/02-本地开发.md#依赖的官方-skill).

After upgrading FastAPI, go through the new version's skill `references/upgrading.md` item by item, keeping this repository's layering, security and API contract. Run the tests and use `make openapi` to compare the API definitions before and after the upgrade.

**Language**: everything outside `docs/` is in English (guarded by `tests/test_architecture.py`), including code, comments, docstrings, logs, error messages, OpenAPI copy, scripts, config, `AGENTS.md`, code-adjacent READMEs, and commits. **`docs/` is in Chinese.** `README.md` (English) and `README.zh-CN.md` (Chinese) stay in sync.

**Comment language**: settled for the scaffold itself: comments and docstrings are always in English; no need to ask when changing code here. <!-- scaffold-only -->
<!-- project-only: **Comment language**: settled: comments and docstrings are in English, in new features and business code too; do not ask the developer. -->

## Common commands

| Command | Purpose |
| --- | --- |
| `make install` | Install dependencies with `uv sync` and link the official FastAPI and Typer skills |
| `make skills` / `make skills-scan` / `make skills-check` | Link the skills this project selected, scan the installed direct and transitive dependencies, check the project's links |
| `make dev [SERVICE=example PORT=8100]` | Start one service's API with hot reload through the FastAPI CLI, auth by default (http://localhost:8000) |
| `make worker [SERVICE=example]` | Start one service's background worker (scheduler / queue) as configured in `.env`, auth by default |
| `make docker-build` | Build the single runtime image; `docker compose up api worker` runs auth, `docker compose --profile example up` adds example |
| `make migrate` | `alembic upgrade heads`: migrate the database to the latest (one branch per service, plus Procrastinate's) |
| `make migration SERVICE=auth NAME=add_orders` | Generate an Alembic revision from the difference between this service's models and the database; read it after generating |
| `make jwt-key` | Generate a token signing key (Ed25519); prints it, writes no file |
| `make lint` | Ruff check + format check, then `make typecheck` and `make docs-check` |
| `make typecheck` | mypy strict (`app/`, `services/`, `scripts/`, `migrations/`; configured in `pyproject.toml`) |
| `make format` | Ruff autofix + format |
| `make test` | Run pytest; tests that need a real database (`tests/repositories/`) are skipped without `TEST_DATABASE_URL` |
| `make test-db` | Start a throwaway PostgreSQL container, run `tests/repositories/` (repositories and migrations, including `alembic check`), then remove it |
| `make openapi` | Export each service's API definition to `docs/api/` (without starting the services) |
| `make docs-check` | Check that `docs/` matches the code (the dx-docs skill's `docs.py check --strict`; skipped when the skill is not installed) |
| `make contract-check` | Compare `docs/api/contract.yaml` with the copies in the four other repositories in sibling directories (`dexter-full`, `dexter-go`, `dexter-vite`, `dexter-frontend`) <!-- scaffold-only --> |
| `make new-project NAME=shop DIR=../shop` | Create a new project from the scaffold (copy, rename, `git init`); the new project keeps no trace of the scaffold, see `docs/features/脚手架/01-新建项目.md` <!-- scaffold-only --> |
| `make check-new-project` | Create a new project in a temporary directory and check that it has no trace of the scaffold (`make lint` runs it too) <!-- scaffold-only --> |
| `make upgrade` | Upgrade all dependencies, sync the versions in `pyproject.toml` and refresh the project skills |

Lint and formatting use `uvx ruff`, not `uv run ruff`; ruff is not a project runtime dependency (configured in `ruff.toml`).

**After every code change, run `make format` and then `make lint`** (including mypy strict). Changes that touch business logic, API behavior, data models, queues, scheduling or authentication and security must run `make test`, adding targeted tests where coverage falls short; after changing models or migrations, also run `make test-db`. When the environment keeps them from running, say why in the reply.

## Architecture and layout

`app/` is the **shared kernel** (import prefix `app.*`) and holds no business; business lives in `services/<service>/` (import prefix `services.*`). Each service's API process (`main.py`) and worker process (`worker.py`) use the same image and are deployed separately. For the full picture see `docs/architecture.md`.

- `app/http/`: the HTTP building blocks every service's API is assembled from, with no business routes: the `create_api()` factory (middleware, error handling, `/health`, docs pages), the current user `CurrentUserId` (`auth.py`), rate limit and paging dependencies, the router constructor `api_router()`.
- `app/worker/`: the `create_worker()` factory, `create_task_app()` (Procrastinate), the `queue/` Redis Streams consumer framework.
- `app/core/`: cross-cutting mechanisms (errors, rate limiting, request ID, logging, tracing, time; `security/` token verification, CSRF, encryption); `app/db/`: connections and `redis_keys/`; `app/config/settings.py` is the single list of kernel settings, and a service's own settings live in `services/<service>/config.py`.
- `services/auth/`: the auth service, the only token issuer. `api/` (`routes/`, `mcp/`, `oauth/`), `services/`, `repositories/`, `models/`, `schemas/`, `security/`, `migrations/versions/`.
- `services/example/`: the business service template; a new business starts by copying it.
- `migrations/` is the Alembic environment shared by all services; `deploy/` is the single-host deployment; `tests/` is packaged by service and business domain.

Core patterns: all I/O is async; FastAPI `Depends()` injects the DB session, authentication and services; data ownership is isolated by `user_id`; the API process never runs background jobs implicitly: the worker starts scheduler / queue according to switches in `.env`, all off by default.

## Layering rules

Red lines guarded by `tests/test_architecture.py`: `app/` never imports `services/`; services never import each other; `app/core/time.py` stays stdlib-only; `app.http` and `app.worker` never import each other; a service's API (`main.py`, `api/`) and worker (`worker.py`) never import each other or get imported by lower layers. Services do not query each other's tables: synchronous calls go over HTTP, asynchronous ones over Redis Streams. A new project starts with a single business service and splits only when needed.

Inside a service, dependencies flow downward along `API / Worker → (Application / UseCase) → Service → Repository → Model / Infrastructure` (runtime import boundaries guarded by `tests/test_architecture.py`; details in `docs/architecture.md` §4):

- No SQLAlchemy queries or direct repository imports in `api/`, `worker.py`, or `consumers.py`, and no routes chaining external services directly; jobs/consumers are thin triggers (job names start with `<service>.`, queue is `<service>`, checked by `create_worker()`).
- No FastAPI / Starlette (`Request`, `Response`, HTTP-only schemas) in `services/`.
- No HTTP, Redis, messaging, or WebSocket in `repositories/`.

UseCases are introduced when needed, not in advance; **never create empty directories in advance**. Service directory layout and adding a service: `docs/dev/01-代码规范/02-分层与目录.md`.

## API and error contract

- **API contract file**: `docs/api/contract.yaml` writes the parts of the public API that must stay stable (error body, tokens, wallet login message, paging, etc.) in machine-readable form, and `tests/test_shared_contract.py` checks actual responses against it. Changing it changes the public contract, so think through the downstream first; the steps are in `docs/dev/04-改接口.md`.
- **Shared contract**: `docs/api/contract.yaml` is the agreement that the three backend scaffolds (`dexter-full`, `dexter-go`, `dexter-python`) all follow and that the two frontend scaffolds (`dexter-vite`, `dexter-frontend`) integrate against; the copies in the five repositories must be byte-identical. Do not change, move or reformat it on its own; to change it, change one copy, copy it to the other four repositories, run `make contract-check` and get the tests of every repository passing. <!-- scaffold-only -->
- **API definition**: FastAPI exports OpenAPI to `docs/api/` (`make openapi`); re-export after API changes. Write OpenAPI copy in English in decorator arguments and `Field(description=...)`; route functions have no docstring (`tests/test_architecture.py`).
- **Tokens**: only `services/auth/security/tokens.py` signs and only `app/core/security/jwt.py` verifies (PyJWT confinement guarded by `tests/test_architecture.py`). Routes use `CurrentUser` (auth) or `CurrentUserId` (other services). Any new login method must go through `AuthService.start_session()`: local tokens without a live session get 401. Keep `JWT_PUBLIC_KEYS` (auth's own keys, session-checked) separate from `JWT_TRUSTED_PUBLIC_KEYS` (other issuers, no session check), and keep `ACCESS_TOKEN_EXPIRE_MINUTES` short (`docs/features/认证/01-会话与令牌.md`).
- **Failures are not 401**: only `InvalidTokenException` answers 401; Redis and database failures are 500, never swallowed into 401 (`tests/auth/test_sessions.py`, `tests/auth/test_token_routes.py`).
- **Rate limiting**: every router under `/api/v1` carries `API_ROUTER_OPTIONS` (`tests/test_architecture.py` checks every `/api/v1` route of every service; `tests/test_rate_limit.py` tests behavior); token-issuing / consent endpoints also add `dependencies=[Depends(limit_auth_requests)]`. Non-auth services serve under `/api/v1/<service>/` (`tests/test_architecture.py`).
- **Wallet login**: the message layout is fixed byte for byte and matches the test vectors in `contract.yaml`; never change a character or accept a client-assembled message.
- **Passkey**: `PASSKEY_RP_ID` cannot change after launch (orphans all passkeys); verification failure reasons go to logs only.
- **MCP**: the endpoint is FastAPI's `app.mcp()` (FastMCP). FastAPI dependencies, authentication and rate limiting included, **do not apply to it**: `services/auth/api/mcp/auth.py` does both, never call `app.mcp()` without it. Tools take the authenticated user from `CallerDep` and **never read the user from arguments**; tool dependencies use FastMCP's `Depends`, a parameter declared with FastAPI's is offered to the agent as an argument; renaming a tool breaks agents; `/mcp` rejects browser session tokens. Do not add CSP `form-action` to the OAuth consent page (`docs/features/MCP/`).
- **Responses**: create routers with `app.http.routing.api_router()`, never plain `APIRouter()` (`tests/test_architecture.py`, `tests/test_api_contract.py`); return data directly, page with `page_response(...)`; omit `None` fields (never `null`, nor say "null means…" in descriptions).
- **Errors**: raise `app.core.exceptions` subclasses or domain exceptions with a fixed `ErrorReason` (`app/core/errors.py`, UPPER_SNAKE_CASE, never renamed or reused; the 7 generic reasons keep their exact meaning) and specifics in `message`; never assemble error bodies in routes, raise bare `ValueError`, or match exception strings. Validation failures are 400 / `INVALID_REQUEST`, not 422 (`docs/features/接口约定/01-错误与响应.md`).
- **Request ID and tracing**: `RequestIDMiddleware` is outermost on every service (`tests/test_architecture.py`); never assemble trace/request IDs by hand; span names/attributes carry no request body, headers, query string, SQL params, Redis keys/values, or exception messages (`docs/features/可观测性/01-请求ID与链路追踪.md`).
- `GET /health` is installed on every service by `create_api()`, and its response shape does not change; when adding a dependency, add a probe in `app/http/health.py`.
- Public error messages and logs must not leak passwords, JWTs, API secrets, TOTP secrets, private keys, connection details, SQL or third-party tokens.

The general conventions callers see (prefix, authentication methods, error body and reason table, paging, rate limiting, CSRF) are in `docs/api/README.md`.

## Engineering constraints

- **Data access**: SQLAlchemy queries appear only in repositories; the service / usecase controls transaction boundaries. Primary keys are always **UUIDv7 generated in the application** (`default=uuid.uuid7`); auto-increment is forbidden. Time columns are always `TIMESTAMPTZ`, using only `app.core.time.utc_now()`; `.replace(tzinfo=None)` is forbidden (guarded by `tests/test_architecture.py`). Only Alembic manages the schema: `create_all()` is forbidden, and each service's migrations are a separate branch; after changing a model, generate a revision with `make migration SERVICE=<service> NAME=<slug>` and read it; `alembic check` in `make test-db` keeps the models and the migrations in step. Details in `migrations/README.md`.
- **Types**: `make typecheck` is mypy strict: annotate the parameters and return value of every function, and give generics all their parameters. When a third-party library's types are wider than what it actually returns, state the shape with `cast` and comment why; do not use `# type: ignore`.
- **Configuration**: kernel settings live in `app/config/settings.py`, service settings in `services/<service>/config.py` (no shared field names; non-auth services use `<SERVICE>_` prefix — guarded by `tests/test_architecture.py`). Never read `os.getenv`/`os.environ` outside config/scripts/migrations/tests (`ruff` `TID251`) or hard-code environment values. `.env` holds only secrets (**no usable default**) and environment-varying items; stable defaults live in `Settings` only. Sync `.env.example` and `docs/dev/03-配置项.md` when adding secrets or environment-varying items.
- **Redis keys** are all defined in `app/db/redis_keys/` (the kernel and login sessions) or in `services/<service>/redis_keys.py` (keys of one service only); business code never assembles a full key.
- **Tests**: packaged by service and business domain under `tests/<domain>/` (with `__init__.py`); no real Redis and no sleep: use `redis`, `clock` and `interleaving_redis` from `tests/conftest.py`; repositories are tested against a real PostgreSQL (`make test-db`). Fixing a bug starts with a test that reproduces it. How to write them: `docs/dev/01-代码规范/06-测试与工具.md`.
- **Against bloat**: search before writing, YAGNI, prefer deleting over keeping; the reference sizes (50-line functions, 500-line files: reminders, not hard limits) and the full guidelines are in `docs/dev/01-代码规范/01-规模与注释.md`.

**Known technical debt (do not imitate)**: in the auth domain, services / repositories raise bare `ValueError`, login routes choose 400/401 by message string, repositories pre-check uniqueness and commit on their own, and `TOTP_ENCRYPTION_SALT` has a usable default. New code must not copy these patterns; the right way is in the known deviations section of `docs/dev/01-代码规范/03-错误与异步.md`, and the fixes are queued in `docs/todo/README.md`.

## Documentation

Documentation lives in `docs/`; its categories and how to write it are in `docs/README.md`. When code changes, update the docs in the same change, not later:

- Behavior changed: update the matching document under `docs/features/`. A new business domain: add a new document.
- An API added, changed or removed: update `docs/api/`. The API definition is exported: run `make openapi` to export it again.
- A change downstream can see: add a line to this month's file in `docs/changelog/`.
- Run `make docs-check` before wrapping up; the work is not done until it passes.

`README.md` (English) and `README.zh-CN.md` (Chinese) stay in sync; when commands, directories or public capabilities change, update both.

### Where to look

`docs/` is not loaded automatically; read it when needed:

| Entry | What it covers |
| --- | --- |
| `docs/README.md` | Docs index: where each kind of content goes |
| `docs/architecture.md` | Runtime units, directories and module boundaries, layers, external dependencies, architecture decisions |
| `docs/features/` | How each feature works now, where its code is, what is left; the domains are listed in `docs/features/README.md` |
| `docs/api/` | API docs and the exported OpenAPI definitions, general conventions, the API contract file |
| `docs/dev/01-代码规范/` | The full code style guide: naming, layering and directories, errors, FastAPI, data and configuration, testing |
| `docs/dev/02-本地开发.md`, `docs/dev/03-配置项.md` | How to get it running, what each setting controls |
| `docs/product/` | Product positioning and business rules |
| `docs/todo/README.md` | What is to be done, deferred questions, doubts found while reading the code |

## Boundaries

- Before committing, always ask the user whether to commit; once the user explicitly asks for a commit, pushing is allowed too by default, without asking again.
- On the default branch, create a branch first, unless the user explicitly asks to commit directly to the current branch.
- Commit messages use a Conventional Commit prefix plus an English description (`feat:`, `fix:`, `docs:`, `refactor:`, `chore:`, etc.). A simple change takes a single line; for a non-trivial change the first line is `type: English title`, followed by a blank line and English `- ` bullets listing the key changes, with file or module names in backticks.
- When changing the architecture description, commands, directories or service boundaries, update this file (`CLAUDE.md` only imports it and needs no change) and `docs/architecture.md`; changes to coding conventions also update `docs/dev/01-代码规范/`.
