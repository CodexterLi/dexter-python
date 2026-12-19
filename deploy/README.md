# deploy/

Single-host Docker production deployment configuration. It is split by runtime unit: each directory is a compose project of its own that can be started, stopped, upgraded and rolled back on its own. What is deployed now is the API and the worker of the auth service (`services/auth`); for another service see [Adding a service](#adding-a-service).

| Directory | Runtime unit | Notes |
| --- | --- | --- |
| `traefik/` | Reverse proxy | Entry on 80/443, Let's Encrypt certificates, security headers, rate limiting; the only unit that creates the shared network `dexter-network` |
| `api/` | The auth service's API | The single image + `uvicorn services.auth.main:app`, exposing 8000 on the internal network only, forwarded by traefik |
| `worker/` | The auth service's worker | The same image + `python -m services.auth.worker`, running scheduler / queue as switched on in `.env` |
| `postgres/` | Self-hosted PostgreSQL | `postgres:latest`, data in a named volume, port bound to the loopback address only |
| `redis/` | Self-hosted Redis | `redis:7-alpine`, an ACL user + RDB/AOF persistence, port bound to the loopback address only |

All containers join the same Docker network `dexter-network` and reach each other by compose service name (`api:8000`, `postgres:5432`, `redis:6379`). Application configuration is injected as environment variables through `.env`.
The directory split, network, named volumes and start order match the Go scaffold's `dexter-go/deploy/`, so the same operating habits carry over; the only difference is how configuration is delivered: the Go service mounts `config.yaml`, this one uses `.env`. <!-- scaffold-only -->

## Configuration and secrets

- All application configuration comes from environment variables (the kernel's `app/config/settings.py` plus the service's own `services/<name>/config.py`), so the `.env` of `api/` and `worker/` does two jobs: it feeds compose's variable interpolation (`IMAGE_REPO`, `IMAGE_TAG`), and it is injected into the container through `env_file`.
- The repository commits only the `.env.example` templates; the real `.env` is written by hand on the server, is ignored by `.gitignore` and never goes into git.
- Stable non-secret items (token lifetimes, timeouts, connection pool sizes) keep their defaults in `Settings` only and are not written into `.env`.
- `JWT_PRIVATE_KEY` in `api/.env` is the token signing key (Ed25519); in production the API refuses to start without it: generate it locally with `make jwt-key` and fill in the single-line form it prints. When rotating the key, put the old **public key** in `JWT_PUBLIC_KEYS` (old tokens stay valid and can still be revoked) and remove it once the refresh token lifetime (7 days by default) has passed; without it, the rotation logs everyone out. The steps are in `docs/dev/05-轮换令牌签名密钥.md`. `JWT_TRUSTED_PUBLIC_KEYS` holds only the public keys of other issuers. The `worker` neither signs nor verifies tokens and does not need it.
- The API of another service does not sign tokens, it only verifies them: `JWT_PUBLIC_KEYS` in its `.env` holds the auth service's current public key (the single-line form `make jwt-key` prints); in production without it, every endpoint that needs login answers 500.
- `SECRET_KEY` (the same in `api/.env` and `worker/.env`) encrypts data stored in the database: in production, when it is missing, is the placeholder or is shorter than 32 characters, both the API and the worker refuse to start. Generate it with `openssl rand -hex 32`.
- A literal `$` in `.env` must be written `$$` (compose's interpolation rules).

## Rate limiting and client IP

The application rate-limits by client IP itself (`RATE_LIMIT_*`, counted in Redis and shared by all replicas); that is a second layer next to traefik's `rate-limit` middleware (which shaves peaks for the entry point as a whole).
The client IP the application sees is the peer address uvicorn reports, and it is the real client only when uvicorn trusts the `X-Forwarded-For` the proxy forwards:

- `api/docker-compose.yaml` starts uvicorn with `--proxy-headers --forwarded-allow-ips=*`; rate limiting depends on it, do not remove it.
  `*` means trusting forwarded headers from any source, so port 8000 must be reachable inside `dexter-network` only (compose uses `expose`; do not change it to `ports`).
- Under `*`, uvicorn takes the leftmost address of `X-Forwarded-For`, so traefik must be the layer that does not trust forwarded headers the client brings along.
  That is traefik's default behavior (the entry point in `traefik.yaml` has no `forwardedHeaders` configured): it drops the `X-Forwarded-For` the client sent and puts in the real peer address.
  Do not set `forwardedHeaders.insecure: true`, or clients can forge their address and get around the rate limit with a new counter for every request.
- When a CDN or load balancer sits in front of traefik, put its egress ranges in `entryPoints.websecure.forwardedHeaders.trustedIPs` in `traefik.yaml`,
  or every user is counted as the CDN's address and they all share one allowance.
- When the image runs behind another proxy instead of traefik (the root `docker-compose.yaml`, the default command of the bare `Dockerfile`), uvicorn by default trusts forwarded headers only from
  `127.0.0.1`: either add `--forwarded-allow-ips=<proxy address>` to the start command, or set the environment variable `FORWARDED_ALLOW_IPS`.
  Without it, all clients share the proxy's address and one counter, and the default of 20 per minute of the `auth` rule soon locks everyone out of signing in.
- How to verify: look at the client address of requests in the api log, or `SCAN` `dexter:ratelimit:*` in Redis: the last segment of a key should be a real client IP, not the address of the traefik container.

Wallet login also needs `SIWE_DOMAIN` / `SIWE_URI` in `api/.env` set to the frontend's domain and origin: wallets show them to the user and warn when they do not match the page that asked for the signature.

## First deployment order

```bash
# 0. Create the deployment directory on the server (/srv needs root; once created it belongs to the login user), then sync this directory to it
#    (example: rsync; exclude .env so the secrets on the server are not overwritten)
ssh ec2-user@<host> 'sudo install -d -o "$(id -un)" -g "$(id -gn)" /srv/dexter-python'
rsync -avz --delete --exclude '.env' deploy/ ec2-user@<host>:/srv/dexter-python/

# 1. Gateway (also creates dexter-network; first change the email in traefik.yaml and the domain in dynamic.yaml to real values)
cd /srv/dexter-python/traefik && docker compose up -d

# 2. Infrastructure: write .env by hand in each directory, then start
cd /srv/dexter-python/postgres && docker compose up -d --wait
cd /srv/dexter-python/redis && docker compose up -d --wait

# 3. Application: log in to the image registry, write .env by hand, pull the image, migrate the database first (Alembic, see migrations/README.md), then start
cd /srv/dexter-python/api && docker compose pull && docker compose run --rm api alembic upgrade heads
docker compose up -d --wait
cd /srv/dexter-python/worker && docker compose pull && docker compose up -d
```

The `worker` enables no role by default; with no role the process exits at once and the restart policy keeps bringing it back, so before deploying, switch on at least one of `SCHEDULER_ENABLED` or `QUEUE_WORKER_ENABLED` in `worker/.env`.

## Image

The API and the worker share the same image, built from the root `Dockerfile`. Locally `make docker-build` produces `dexter-python:latest`; production pulls from the image registry, as given by `IMAGE_REPO` / `IMAGE_TAG` in `api/.env` and `worker/.env`:

```bash
docker build -t <registry>/dexter-python:<tag> . && docker push <registry>/dexter-python:<tag>
```

To release a new version, first migrate the database with the new image, then update `IMAGE_TAG` (or override it on the command line) and run `up -d` again. A migration has to work with the old version that is still running (dropping or renaming a column takes two releases, see `migrations/README.md`):

```bash
IMAGE_TAG=<git-sha> docker compose run --rm api alembic upgrade heads
IMAGE_TAG=<git-sha> docker compose up -d
```

## Adding a service

In production a service is two runtime units: its API and its worker, both on the same image. Taking the service `billing` as an example:

1. Copy `api/` to `billing-api/`: `name: dexter-billing-api`, rename the compose service and `container_name` to `billing-api` / `dexter-billing-api` (service names must be unique on one network), and change the command to `services.billing.main:app`.
2. Copy `worker/` to `billing-worker/`, rename it the same way, and change the command to `python -m services.billing.worker`.
3. Write a `.env` in each of the two directories: `JWT_PUBLIC_KEYS` (for the API), the service's own settings starting with `BILLING_`, `TELEMETRY_SERVICE_NAME`; fill in the database and Redis as in `api/.env`.
4. Add a route in `traefik/dynamic.yaml` that gives this service its path prefix; the route with the longer rule wins, and every other path still goes to the auth service:

   ```yaml
   http:
     routers:
       billing:
         rule: "Host(`api.example.com`) && PathPrefix(`/api/v1/billing/`)"
         service: billing
         entryPoints:
           - websecure
         tls:
           certResolver: letsencrypt
         middlewares:
           - security-headers
           - rate-limit
     services:
       billing:
         loadBalancer:
           servers:
             - url: "http://billing-api:8000"
           healthCheck:
             path: /health
             interval: 30s
             timeout: 5s
   ```

5. Migrations run in `api/` as usual with `alembic upgrade heads`: the image holds the migrations of every service and brings them all to the latest at once.

## Scaling notes

- Both the API and the worker write to the database; primary keys are UUIDv7 generated in the application, so processes need no machine IDs assigned. To scale, add container replicas; do not start several processes with `uvicorn --workers`.
- Both the scheduler and the queue consumer can run as multiple replicas: each run of a scheduled job is executed by only one replica (Procrastinate, recorded in PostgreSQL), and the queue is distributed by the consumer group.
- WebSocket connections (only in the example service for now) are kept in process memory; broadcasting across replicas needs an additional Redis Pub/Sub setup, see `docs/architecture.md`.
- Each service's worker takes only the jobs in its own queue, so the workers of different services can be scaled separately.

## Not included yet

- An automated release pipeline: this repository has no deployment workflow yet. To build one: build and push the image → rsync `deploy/` → `docker compose up -d` for each changed unit; always exclude `.env` from the rsync.
  `dexter-go`'s `.github/workflows/deploy.yml` can serve as a reference. <!-- scaffold-only -->
- Scheduled backups: `postgres/README.md` and `redis/README.md` give manual backup commands; a scheduled job has to be set up separately.
