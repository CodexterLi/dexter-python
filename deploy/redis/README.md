# deploy/redis/

The single-host deployment unit for a self-hosted Redis, on the same level as `api/`, `worker/` and `traefik/`: its own compose, its own start and stop, its own data volume. It is for setups that run Redis in Docker directly on the application server instead of using a managed cache such as ElastiCache.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The `redis:7-alpine` container, the named volume `dexter-redis-data`, the ACL user injection, the health check, a loopback-only port mapping |
| `redis.conf` | Persistence (RDB + AOF), memory policy, network parameters; contains no secrets |
| `.env.example` | Template for the secrets; copied to `.env` on the server (ignored by `.gitignore`) |

## First deployment

1. Make sure `dexter-network` exists (start `deploy/traefik` first, or run `docker network create dexter-network` by hand).
2. Write `.env` in `/srv/dexter-python/redis/` on the server:

   ```dotenv
   REDIS_USER=admin
   REDIS_PASSWORD=<strong-password>
   REDIS_PORT=6379
   ```

3. Start it and wait for the health check to pass:

   ```bash
   cd /srv/dexter-python/redis && docker compose up -d --wait
   ```

4. Point `deploy/api/.env` and `deploy/worker/.env` at the container:

   ```dotenv
   REDIS_HOST=redis
   REDIS_PORT=6379
   REDIS_USERNAME=admin
   REDIS_PASSWORD=<same as in .env>
   ```

## Authentication model

- Uses the Redis 6+ ACL: the built-in `default` user is disabled, and `REDIS_USER` has every key, channel and command permission; it matches `REDIS_USERNAME` / `REDIS_PASSWORD` on the application side (`app/db/redis.py` uses ACL authentication when both are set).
- The user and password are injected through the compose `command` as a `--user ...` directive; the secrets exist only in `.env`, so `redis.conf` can safely be committed to the repository.
- The health check uses `redis-cli --user $REDIS_USER ping`; the password comes from the container's environment variable `REDISCLI_AUTH` and never appears on the command line.

## Access

| From | Address | Notes |
| --- | --- | --- |
| `api` / `worker` containers | `redis:6379` | Both on `dexter-network`, by compose service name |
| The server itself | `127.0.0.1:6379` | The port is bound to the loopback address only, not exposed to the internet |
| A development machine | SSH tunnel | `ssh -L 6379:127.0.0.1:6379 ec2-user@<host>` |

Interactive access inside the container (the password is taken from `REDISCLI_AUTH` automatically):

```bash
docker exec -it dexter-redis redis-cli --user admin
```

## Persistence and memory

- `redis.conf` turns on both RDB snapshots and AOF (`appendfsync everysec`), so messages in Redis Streams that are not consumed yet survive a restart.
- `maxmemory-policy noeviction`, and no `maxmemory` by default: Streams and cache keys must not be evicted silently. To limit memory, first size up the machine and set up monitoring, then turn on `maxmemory` in `redis.conf`.

## Day-to-day operations

```bash
docker compose logs -f                                                 # view logs
docker exec dexter-redis redis-cli --user admin INFO persistence        # view persistence status
docker exec dexter-redis redis-cli --user admin BGSAVE                  # trigger a snapshot by hand
docker run --rm -v dexter-redis-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/redis-data.tgz -C /data .                             # back up the data volume
```

- After changing `redis.conf`: `docker compose up -d --force-recreate` (the configuration is mounted read-only, so `CONFIG REWRITE` is unavailable; this is expected).
- Rotating the password: change `.env`, recreate the container with `docker compose up -d`, then update `api/.env` and `worker/.env` too and restart the application.

## How it relates to releases

- This repository has no automated deployment workflow yet; if `deploy/` is ever synced with rsync, always exclude `.env`, and do not let the pipeline restart this unit automatically.
- The data is in the named volume `dexter-redis-data`, not in this directory, so syncing the directory never affects it, with or without `--delete`.
