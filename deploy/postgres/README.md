# deploy/postgres/

The single-host deployment unit for a self-hosted PostgreSQL, on the same level as `api/`, `worker/` and `traefik/`: its own compose, its own start and stop, its own data volume. It is for setups that run the database in Docker directly on the application server instead of using a managed database such as RDS.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The `postgres:latest` container, the named volume `dexter-postgres-data`, the health check, a loopback-only port mapping |
| `.env.example` | Template for the secrets; copied to `.env` on the server (ignored by `.gitignore`) |
| `initdb/` | Mounted at `/docker-entrypoint-initdb.d`; the `*.sql` / `*.sh` in it run once, in file name order, only while the data volume is empty; it holds only database-level things (extensions, roles), the schema belongs to Alembic |

## First deployment

1. Make sure `dexter-network` exists (start `deploy/traefik` first, or run `docker network create dexter-network` by hand).
2. Write `.env` in `/srv/dexter-python/postgres/` on the server:

   ```dotenv
   POSTGRES_USER=postgres
   POSTGRES_PASSWORD=<strong-password>
   POSTGRES_DB=dexter
   POSTGRES_PORT=5432
   ```

3. Start it and wait for the health check to pass:

   ```bash
   cd /srv/dexter-python/postgres && docker compose up -d --wait
   ```

4. Point `deploy/api/.env` and `deploy/worker/.env` at the container (on the same network it is reached by service name):

   ```dotenv
   DB_HOST=postgres
   DB_PORT=5432
   DB_USER=postgres
   DB_PASSWORD=<same as in .env>
   DB_NAME=dexter
   ```

## Initialize the schema

Alembic creates and upgrades the schema, for an empty database and an existing one alike; run it with the application image:

```bash
cd /srv/dexter-python/api && docker compose run --rm api alembic upgrade heads
```

Or run it from your machine through an SSH tunnel (`DB_HOST=localhost`, `DB_PORT=5432` in `.env` point at the tunnel):

```bash
ssh -L 5432:127.0.0.1:5432 ec2-user@<host>
make migrate
```

For a database created from raw SQL before Alembic, run `alembic stamp baseline` once first, see `migrations/README.md`.

## Access

| From | Address | Notes |
| --- | --- | --- |
| `api` / `worker` containers | `postgres:5432` | Both on `dexter-network`, by compose service name |
| The server itself | `127.0.0.1:5432` | The port is bound to the loopback address only, not exposed to the internet |
| A development machine | SSH tunnel | `ssh -L 5432:127.0.0.1:5432 ec2-user@<host>` |

Inside the container, `docker exec dexter-postgres psql -U postgres` goes over the Unix socket; the image `trust`s local connections by default, so no password is needed; connections from the network always use `scram-sha-256`.

## Day-to-day operations

```bash
docker compose logs -f                                                       # view logs
docker exec dexter-postgres pg_dump -U postgres -Fc dexter > dexter.dump     # logical backup
docker exec -i dexter-postgres pg_restore -U postgres -d dexter --clean --if-exists < dexter.dump  # restore
```

To tune for the machine's size, uncomment the `command:` block in compose and override server parameters with `-c key=value`; they take effect after `docker compose up -d`, with no re-initialization.

## Versions and upgrades

- The image is `postgres:latest` (currently 18.x). PostgreSQL data directories are not compatible across major versions: once `docker compose pull` brings in a new major version, the container fails to start because the data directory version does not match. **Back up before a major upgrade**, then migrate with `pg_dump`/`pg_restore` or `pg_upgrade`; for a minor upgrade just `pull` + `up -d`.
- The 18+ images put `PGDATA` in `/var/lib/postgresql/<major>/docker`, so compose mounts the volume on the parent directory `/var/lib/postgresql`, which is also the layout the official image reserves for `pg_upgrade`. Do not change it back to `/var/lib/postgresql/data`, or the data lands in an anonymous volume and is lost when the container is recreated.
- `POSTGRES_INITDB_ARGS=--data-checksums` takes effect only at the first initialization.

## How it relates to releases

- This repository has no automated deployment workflow yet; if `deploy/` is ever synced with rsync, always exclude `.env`, and do not let the pipeline restart this unit automatically: starting, stopping and upgrading the database are done by hand.
- The data is in the named volume `dexter-postgres-data`, not in this directory, so syncing the directory never affects it, with or without `--delete`.
