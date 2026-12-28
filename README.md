# dexter-python

English | [简体中文](README.zh-CN.md)

A Python backend scaffold: the template new projects start from (`make new-project`). <!-- scaffold-only -->
dexter-python is a Python backend: a shared kernel (`app/`) and business services (`services/<name>/`), each deployed as an API and a worker of its own. The auth service (`services/auth`) handles users, sign-in, sessions, API keys and MCP, and is the only one that signs tokens; `services/example` is the template a new business service is copied from.

A pure infrastructure core backend (no AI/agent runtime). The frontend lives in a separate repository.

> Project docs under [docs/](./docs/README.md) are written in Chinese; code, comments, and API copy are in English.

## Features

- **Authentication**: password login, EVM wallet login (Sign-In with Ethereum, EIP-4361), passkeys (WebAuthn), JWT, HTTP-only cookies, revocable sessions (logout, logout everywhere, single-use refresh tokens), TOTP two-factor auth, API keys
- **Rate limiting**: per-client-IP limits counted in Redis, with a stricter one on the endpoints that hand out tokens (`429` + `Retry-After`)
- **MCP endpoint**: `POST /mcp` lets AI agents call the service's tools (Model Context Protocol, stateless streamable HTTP), with its own OAuth 2.1 authorization server for MCP clients
- **Errors**: Google's API error model (AIP-193): every error carries a canonical status and a stable `reason` clients branch on
- **Database**: async PostgreSQL, SQLAlchemy 2.1 ORM, application-generated UUIDv7 primary keys, Alembic migrations (`alembic check` keeps the models and the migrations in step)
- **Cache**: async Redis, session cache, centralized key namespaces
- **Scheduled jobs**: Procrastinate, stored in PostgreSQL: cron schedules, and any number of workers run each job once
- **Queue**: Redis Streams consumer framework (retry / dead-letter queue)
- **Services**: `create_api()` and `create_worker()` give every service the same shell (middleware, errors, `/health`, telemetry, Redis and PostgreSQL); any service knows the signed-in user through `CurrentUserId` (token verified with the auth service's public keys, session checked in Redis)
- **WebSocket**: connections, broadcast, heartbeat (in the example service)
- **Type checking**: mypy in strict mode, part of `make lint`
- **Misc**: Loguru logging, unified exception handling, Google-style API responses, CORS, a request ID on every response (`X-Request-ID`) and log record, W3C trace context (`traceparent`) carried into the logs as `trace_id`

## Quick Start

### Requirements

- Python >= 3.14 and [uv](https://docs.astral.sh/uv/)
- PostgreSQL
- Redis 6.2 or later

### Install & Run

```bash
# Install dependencies and link the official FastAPI and Typer skills
make install

# Configure environment
cp .env.example .env
# Edit .env: database / Redis / secrets
# No token signing key is needed for development: the first start creates jwt.dev.pem (git-ignored) and reuses it.

# Create or upgrade the database schema (Alembic)
make migrate

# Run the auth service's API with hot reload (http://localhost:8000)
make dev

# Another service: make dev SERVICE=example PORT=8100

# Optional: run a service's background worker (default: auth; SERVICE=example for the template).
# No role is enabled by default; set SCHEDULER_ENABLED or QUEUE_WORKER_ENABLED in .env first.
make worker
```

`make dev` uses the FastAPI CLI with hot reload. Production runs Uvicorn.

### Official skills for coding agents

`make install` and `make upgrade` use [Library Skills](https://github.com/tiangolo/library-skills) to link the skills bundled with [FastAPI](https://fastapi.tiangolo.com/ai-development/) and [Typer](https://typer.tiangolo.com/ai-development/) into `.agents/skills/` and `.claude/skills/`. The links stay local. Run `make skills-scan` to scan installed dependencies, `make skills` to repair the selected links and `make skills-check` to verify them. When upgrading FastAPI, follow its `references/upgrading.md` and compare the OpenAPI exports.

<!-- scaffold-only:begin -->
### Start a new project from it

```bash
make new-project NAME=acme-shop DIR=~/code/acme-shop TITLE="Acme Shop"
```

`DIR` gets a copy of the scaffold's working tree (nothing git ignores: no `.env`, keys or caches), renamed throughout (`pyproject.toml`, `uv.lock`, configuration, Docker resources, database name, the error `domain`, documentation) and with a fresh git repository. Nothing of the scaffold is left in it: what only the scaffold needs is marked `scaffold-only` and stays behind, and the project starts with an empty changelog. The scaffold itself is not touched, and the Python package stays `app`. Then, in the new project: `make install && make test`, review the domains (now `example.com`) and the database name, and say in `README.md`, `AGENTS.md` and `docs/product/` what the project is for. After changing the scaffold's documents or comments, `make check-new-project` (also run by `make lint`) checks that a new project is still clean.

<!-- scaffold-only:end -->

### Docker

Every service's API and worker share a single image; only the start command differs:

```bash
# Build the image
make docker-build

# Run the auth service's API and worker
docker compose up -d api worker

# Add the example service (API on port 8100, and its worker); containers share no jwt.dev.pem,
# so first put the keys `make jwt-key` prints into JWT_PRIVATE_KEY and JWT_PUBLIC_KEYS in .env
docker compose --profile example up -d
```

See [docker-compose.yaml](./docker-compose.yaml) — every container runs the same `dexter-python:latest` image.

### Deployment

Single-host production deployment lives in [deploy/](./deploy/README.md): one compose project per runtime unit (`traefik`, the auth service's `api` and `worker`, `postgres`, `redis`) on a shared Docker network. Another service gets compose projects of its own, and traefik sends it the requests under `/api/v1/<name>/`. Secrets stay in server-side `.env` files; only `.env.example` templates are committed.

### Secrets

`SECRET_KEY` encrypts data at rest (TOTP secrets, credentials stored through `app/core/security/encryption.py`). Development runs on a built-in placeholder; with `ENVIRONMENT=production` the API and the worker refuse to start when it is the placeholder or shorter than 32 characters. Generate one with `openssl rand -hex 32`.

### Token signing

Tokens are JWTs signed with an Ed25519 key (EdDSA) and carry `iss`, `sub` (the user ID), `exp`, `iat`, `token_type` and `sid` (the session; refresh tokens also carry `jti`). Only the auth service holds the private key. The other services verify tokens locally with its public keys, listed in `JWT_PUBLIC_KEYS` (also served at `GET /.well-known/jwks.json`), so no secret is shared between services.

- Development: nothing to set up, see above.
- Production (`ENVIRONMENT=production`): the auth API refuses to start without a valid key. Run `make jwt-key` and put the single-line form in `JWT_PRIVATE_KEY`, or mount a PEM file and set `JWT_PRIVATE_KEY_FILE`. Every other service lists the public key on one line (`make jwt-key` prints it too) in `JWT_PUBLIC_KEYS`; outside production, with none listed, they use the public half of `jwt.dev.pem`.
- Rotation: first add the new public key to `JWT_PUBLIC_KEYS` of every other service; then set the new key as `JWT_PRIVATE_KEY` of the auth service and list its old **public** key in the auth service's `JWT_PUBLIC_KEYS` (the PEM `make jwt-key` printed, or `openssl pkey -in old.pem -pubout`; in `.env` use its base64 body on one line). Tokens signed with the old key keep verifying and stay revocable: they still need a live session, and the JWK Set serves both keys. Remove the old key once `REFRESH_TOKEN_EXPIRE_DAYS` have passed since the rotation; by then every token it signed has expired. Without this step the rotation logs everyone out.
- `JWT_TRUSTED_PUBLIC_KEYS` is for the keys of *other* issuers (another backend that signs tokens). Their tokens have no session here and are accepted on the signature alone, so a rotated-out key of the auth service goes in `JWT_PUBLIC_KEYS`, where its tokens stay revocable.
- The key formats, the claims and the key ID are fixed by `docs/api/contract.yaml`, so another backend that follows it verifies these tokens once it trusts the public key, and the other way round.

### Sessions and logout

Every login starts a session kept in Redis; the access and refresh tokens name it in their `sid` claim.

- `POST /api/v1/auth/logout` ends the session of the presented tokens. It needs no valid token, so a client whose tokens expired can still log out. `POST /api/v1/auth/logout-all` ends every session of the current user. The tokens of an ended session stop working at once.
- Refresh tokens are single use: refreshing replaces the one the session accepts. A replaced refresh token that shows up again ends the whole session, except within 10 seconds of the replacement, which is taken for two requests racing (two tabs, a retry) and answered with the current tokens.
- Every service built on the kernel checks the session in Redis on each request (`CurrentUserId`), so a logout in the auth service takes effect everywhere at once. A service outside this repository that verifies tokens with the public key alone keeps accepting a revoked access token until it expires, so keep `ACCESS_TOKEN_EXPIRE_MINUTES` short (default 30). An access token signed with a key from `JWT_TRUSTED_PUBLIC_KEYS` (another issuer) has no session here and is accepted on its signature alone; tokens signed with a key from `JWT_PUBLIC_KEYS` are the auth service's own and are checked against their session like any other.
- If Redis is unreachable, authenticated requests answer 500, not 401: the session may well be valid.

### Wallet login

Wallet login is Sign-In with Ethereum (EIP-4361). `POST /api/v1/auth/wallet/nonce` returns the message to sign, built by the server; the frontend hands it to the wallet unchanged (`personal_sign`) and submits the message and the signature to `POST /api/v1/auth/wallet/login`. Each message works once, whether the login succeeds or not, and expires after 5 minutes.

Set `SIWE_DOMAIN` and `SIWE_URI` to the frontend's host and origin (wallets warn when the page asking for the signature is not the one named in the message) and `SIWE_CHAIN_ID` to the chain shown to the user. A value that would render a malformed message stops the startup.

### Passkeys

A passkey (WebAuthn) is an additional way to sign in to an existing account: the user signs in some other way, registers a passkey under `/api/v1/passkeys`, and can then sign in with it alone through `/api/v1/auth/passkey/options` and `/api/v1/auth/passkey/login`. A passkey sign-in starts an ordinary session, like every other login.

Set `PASSKEY_RP_ID` to the site's domain (a bare domain, no scheme or port; changing it later orphans every passkey) and `PASSKEY_ORIGINS` to the pages allowed to create and use passkeys. Each ceremony's challenge works once and expires after 5 minutes.

### MCP endpoint

`POST /mcp` is FastAPI's built-in MCP server (`app.mcp()`, on FastMCP). It speaks the Model Context Protocol over streamable HTTP, stateless: every POST is one complete JSON-RPC exchange answered with JSON, so any worker can serve any request. It exists when `MCP_ENABLED` is true (the default). The tools (`get_current_user`, `list_api_keys`, both read-only) always act for the authenticated user and never return a secret. Add tools in `services/auth/api/mcp/server.py`.

An agent brings one of two credentials: an API key (`X-Api-Key` + `X-Api-Secret`; a request that names one is judged on that key alone), or an OAuth access token a user granted it. The browser's session token is not accepted there, as a cookie or as a bearer token.

### MCP authorization (OAuth 2.1)

The API is its own OAuth 2.1 authorization server for the MCP endpoint (MCP authorization, revision 2026-07-28), so a third-party MCP client can discover it, send the user's browser to a consent page and get tokens. Public clients only: authorization code with PKCE (S256), no client secrets, no dynamic registration.

- Discovery: a `401` from `/mcp` carries `WWW-Authenticate: Bearer resource_metadata="<issuer>/.well-known/oauth-protected-resource/mcp", scope="mcp"`; that document names the authorization server, described at `/.well-known/oauth-authorization-server`.
- Clients: pre-registered in `MCP_OAUTH_CLIENTS`, or identified by a Client ID Metadata Document (the https URL the client uses as its `client_id`). Documents are fetched from public addresses only, without redirects, at most 5 KB in 5 seconds, and cached for 5 minutes to 24 hours. A pre-registered entry always wins, also when its `client_id` is such a URL. Redirect URIs must be https, or http on `localhost` / `127.0.0.1` / `[::1]` (any port), and match exactly.
- Consent: `GET /oauth/authorize` needs the browser's session cookie; without one it redirects to `MCP_OAUTH_LOGIN_URL?return_to=<the authorization request>`, and the sign-in page must come back to `return_to`. The consent page is answered once, by the user it was shown to.
- Tokens: `POST /oauth/token` trades the code (one attempt, 60 seconds) for an access token and a single-use refresh token. They are JWTs of the same signer with `token_type` `mcp_access` / `mcp_refresh` and `aud` = `<issuer>/mcp`: they open the MCP endpoint and nothing else. A grant is a session of the user, so `logout-all` ends it.
- Set `MCP_OAUTH_ISSUER` to the API's public base URL (https in production; unusable values stop the startup). `MCP_OAUTH_ENABLED=false` removes the OAuth endpoints and leaves `/mcp` with API keys only.

### Errors

Every error has the same body, Google's API error model (AIP-193):

```json
{
  "error": {
    "code": 404,
    "message": "Passkey not found",
    "status": "NOT_FOUND",
    "details": [{ "@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter" }]
  }
}
```

`code` is the HTTP status, `status` the canonical status, and the `reason` in the one `ErrorInfo` is the stable name clients branch and key translations on; `message` is for developers. The reasons live in `app/core/errors.py`; the generic ones are pinned by `docs/api/contract.yaml`.

### Rate limiting

Requests are counted per client IP in Redis, so all workers and replicas share the count:

| Rule | Covers | Default |
| --- | --- | --- |
| `api` | every route under `/api/v1`, `POST /mcp` and the OAuth endpoints | 600 per minute |
| `auth` | password login, wallet nonce, wallet login, passkey sign-in, token refresh, the OAuth consent endpoint `/oauth/authorize` (on top of `api`) | 20 per minute |

Over the limit the API answers `429` with reason `RATE_LIMIT_EXCEEDED` and a `Retry-After` header. `/health` and `/.well-known/jwks.json` are not limited. Tune the limits with `RATE_LIMIT_*` (`api` in `app/config/settings.py`, `auth` in `services/auth/config.py`); `RATE_LIMIT_ENABLED=false` turns them off. If Redis is unreachable, or does not answer within `RATE_LIMIT_TIMEOUT_MS` (default 200), requests are let through and a warning is logged. Cross-origin scripts can read `Retry-After` and `X-Request-ID` (both are in `Access-Control-Expose-Headers`).

The client IP is only meaningful when the server is told which proxy to trust. Behind a reverse proxy, start uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy address>` (or set `FORWARDED_ALLOW_IPS`); otherwise every client shares the proxy's address and its one counter. `deploy/api` already does this for traefik, see [deploy/README.md](./deploy/README.md).

### Observability

Traces and metrics are OpenTelemetry's, sent over OTLP/HTTP when `TELEMETRY_ENABLED=true` (`TELEMETRY_ENDPOINT` is the collector's base URL, e.g. `http://localhost:4318`; enabled without a well-formed one, the API and the worker refuse to start).

- Every HTTP request is one server span named by method and route template (`GET /api/v1/api-keys/{api_key_id}`); SQL statements, Redis commands and MCP tool calls are its children. A valid inbound `traceparent` (W3C Trace Context) is joined, anything else starts a new trace. `/health` is not traced. In the worker, a job run and a consumed message are spans of their own.
- Metrics: `http.server.request.duration`, the database connection pool, and the process runtime (CPU, memory, GC).
- Every log line carries `trace_id` and `span_id`, whether or not anything is exported.
- Never exported: request and response bodies, headers, query strings, SQL parameters, Redis keys and values, exception messages (a failed span carries the exception type and stack; the message is in the log under the same trace ID).
- `TELEMETRY_SAMPLE_RATIO` (default 1.0) is the share of traces started here that are recorded; a caller's sampling decision is followed. Exporting runs on background threads and is flushed on shutdown for at most 5 seconds: a collector that is down costs dropped telemetry, not failed requests.

### API Docs

Every service serves its own; for the auth service on `make dev`:

- Swagger UI: http://localhost:8000/docs
- Scalar API Reference: http://localhost:8000/scalar
- ReDoc: http://localhost:8000/redoc

## Project Structure

```
app/                       # Shared kernel: used by every service, imports none of them
├── http/                  # HTTP building blocks for every service (no routes): create_api(), GET /health, CurrentUserId, rate limit and paging dependencies
├── worker/                # create_worker(), create_task_app() (Procrastinate), Redis Streams consumers
├── config/                # Kernel settings (pydantic-settings)
├── core/                  # Cross-cutting: errors, logging, tracing, rate limiting, time; security/ (token verification, CSRF, encryption)
└── db/                    # PostgreSQL + Redis connections, redis_keys namespaces
services/
├── auth/                  # Auth service, the only token signer
│   ├── main.py            # API entrypoint (services.auth.main:app)
│   ├── worker.py          # Worker entrypoint and jobs (python -m services.auth.worker)
│   ├── config.py          # The service's settings
│   ├── api/               # Routes: routes/ (/api/v1), mcp/, oauth/, JWKS
│   ├── services/          # Business logic
│   ├── repositories/      # Data access
│   ├── models/            # ORM models (User, ApiKey, Passkey)
│   ├── schemas/           # Request / response schemas
│   ├── security/          # Token signing, passwords, TOTP, wallet messages, API keys, cookies
│   └── migrations/        # The service's Alembic branch
└── example/               # Template for a new business service
migrations/                # Alembic env.py shared by every service (see migrations/README.md)
deploy/                    # Single-host Docker deployment, one compose per runtime unit
scripts/                   # Ops scripts (OpenAPI export, signing keys, version sync)
tests/                     # pytest, packaged by service and domain (tests/auth/, tests/example/, ...); tests/repositories/ runs against a real PostgreSQL (make test-db)
```

The kernel never imports a service, and services never import each other: they talk over HTTP or Redis Streams. Within a service, the API and the worker call the same business logic directly; neither imports the other.

## Documentation

| Path | Purpose |
| --- | --- |
| [docs/README.md](./docs/README.md) | Index of the docs and where each kind of content goes |
| [docs/architecture.md](./docs/architecture.md) | Architecture: runtime units, module boundaries, layers, deployment |
| [docs/product/](./docs/product/README.md) | Product: what it is, who it is for, business rules |
| [docs/features/](./docs/features/README.md) | One document per feature: how it works now, where the code is, what is left |
| [docs/api/](./docs/api/README.md) | API docs, with the exported OpenAPI definitions |
| [docs/api/contract.yaml](./docs/api/contract.yaml) | The part of the API that must stay stable, in machine-readable form; the contract tests check the backend against it |
| [docs/dev/](./docs/dev/README.md) | Local development, configuration, code style guide |
| [docs/changelog/](./docs/changelog/README.md) | What changed when, and what downstream has to do |
| [docs/todo/](./docs/todo/README.md) | What is to be done, and what is deliberately deferred |

Engineering conventions for AI-assisted work live in [AGENTS.md](./AGENTS.md); `CLAUDE.md` only imports it. When a change affects interfaces, config, data structures, or service boundaries, update the matching docs.

## Main APIs

### Auth (`/api/v1/auth`)

| Method | Path | Description |
|--------|------|-------------|
| POST | /api/v1/auth/register | Register a new user (admin required) |
| POST | /api/v1/auth/login | Password login |
| POST | /api/v1/auth/refresh | Refresh tokens (a refresh token works once) |
| POST | /api/v1/auth/logout | Logout: end the current session |
| POST | /api/v1/auth/logout-all | End every session of the current user |
| GET | /api/v1/auth/me | Current user profile |
| POST | /api/v1/auth/wallet/nonce | Get the wallet sign-in message (EIP-4361) |
| POST | /api/v1/auth/wallet/login | Wallet login |
| POST | /api/v1/auth/passkey/options | Get options for signing in with a passkey |
| POST | /api/v1/auth/passkey/login | Sign in with a passkey |
| POST | /api/v1/auth/totp/setup | Set up TOTP |
| POST | /api/v1/auth/totp/verify | Verify and enable TOTP |
| POST | /api/v1/auth/totp/disable | Disable TOTP |

### API Keys (`/api/v1/api-keys`)

| Method | Path | Description |
|--------|------|-------------|
| POST | /api/v1/api-keys | Create an API key |
| GET | /api/v1/api-keys | List API keys |
| PUT | /api/v1/api-keys/{id}/revoke | Revoke an API key |
| DELETE | /api/v1/api-keys/{id} | Delete an API key |

### Passkeys (`/api/v1/passkeys`)

| Method | Path | Description |
|--------|------|-------------|
| POST | /api/v1/passkeys/registration/options | Get options for creating a passkey |
| POST | /api/v1/passkeys | Register a passkey |
| GET | /api/v1/passkeys | List passkeys |
| DELETE | /api/v1/passkeys/{id} | Delete a passkey |

### Common (`/api/docs`)

| Method | Path | Description |
|--------|------|-------------|
| GET | /health | Health check (every service) |
| GET | /.well-known/jwks.json | Public keys for verifying tokens (JWK Set) |
| GET | /api/v1/info | Service info |
| POST | /mcp | MCP endpoint for AI agents (when `MCP_ENABLED`) |
| GET | /.well-known/oauth-protected-resource[/mcp] | Which authorization server grants access to `/mcp` (when `MCP_OAUTH_ENABLED`) |
| GET | /.well-known/oauth-authorization-server | OAuth authorization server metadata |
| GET, POST | /oauth/authorize | Consent page and its answer |
| POST | /oauth/token | Authorization code or refresh token for tokens |

### Example service (`/api/v1/example`)

| Method | Path | Description |
|--------|------|-------------|
| GET | /api/v1/example/me | Greets the signed-in user (a token of the auth service) |
| WebSocket | /api/v1/example/ws | WebSocket connection |
| WebSocket | /api/v1/example/ws/broadcast | Broadcast channel |
