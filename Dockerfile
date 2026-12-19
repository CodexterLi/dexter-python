FROM ghcr.io/astral-sh/uv:0.12 AS uv-source

FROM public.ecr.aws/docker/library/python:3.14-slim AS runtime
WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:${PATH}" \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv-source /uv /uvx /usr/local/bin/

# Install dependencies first for better layer caching.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app/ app/
COPY services/ services/
# Migrations run from the same image: alembic upgrade heads (see deploy/README.md).
# The Alembic environment is here; each service's revisions are under services/.
COPY migrations/ migrations/
RUN uv sync --frozen --no-dev \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app \
    && mkdir -p logs \
    && chown -R app:app /app

EXPOSE 8000
USER app

# One image for every service and role; the command picks them. Default: the auth API.
#   docker run --env-file .env dexter-python:latest uvicorn services.<name>.main:app --host 0.0.0.0 --port 8000
#   docker run --env-file .env dexter-python:latest python -m services.<name>.worker
CMD ["uvicorn", "services.auth.main:app", "--host", "0.0.0.0", "--port", "8000"]
