"""
create_api: the one way a service builds its FastAPI application

Every service gets the same shell: settings checked before anything connects,
telemetry, Redis and PostgreSQL brought up and closed in order, the shared
error body, CSRF and CORS, request IDs and trace context, GET /health, and the
API docs (/docs, /scalar). The service brings its routers and, optionally, the
checks its own configuration must pass before the process may serve.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config.settings import require_secret_key, settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import logger, setup_logging
from app.core.request_id import REQUEST_ID_HEADER, RequestIDMiddleware
from app.core.security.csrf import CrossOriginProtectionMiddleware
from app.core.telemetry import start_telemetry
from app.core.tracing import TraceContextMiddleware, http_telemetry
from app.db.postgres import close_db, get_engine
from app.db.redis import close_redis, get_redis, init_redis
from app.http.docs import register_api_docs
from app.http.health import health_router

# Response headers browsers let cross-origin scripts read (Access-Control-Expose-Headers).
CORS_EXPOSE_HEADERS = [REQUEST_ID_HEADER, "Retry-After"]


def create_api(
    *,
    title: str,
    description: str,
    routers: Sequence[APIRouter],
    version: str = "0.1.0",
    startup_checks: Sequence[Callable[[], object]] = (),
) -> FastAPI:
    """Build the FastAPI application of one service.

    `startup_checks` run first at startup, after the kernel's own check of
    SECRET_KEY: each one raises when the service's configuration cannot work
    (a missing signing key, a malformed URL), so the process stops before it
    serves a request instead of failing the first one that needs it.
    """
    setup_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Check the secrets first: a production deployment on the placeholder SECRET_KEY, or
        # with a setting the service cannot work with, stops here instead of failing later.
        require_secret_key(settings)
        for check in startup_checks:
            check()
        # Telemetry comes up before the first connection is made: enabled with a malformed
        # endpoint it stops the startup, and from here on every request has a trace ID.
        telemetry = start_telemetry(settings)
        # The schema is not touched here: `make migrate` (Alembic) brings it up to date before a deploy.
        await init_redis()
        telemetry.instrument(engine=get_engine().sync_engine, redis=get_redis())
        logger.info(f"{title} startup complete")

        yield

        await close_redis()
        await close_db()
        # Last, so the spans of the shutdown itself are flushed too.
        await telemetry.shutdown()
        logger.info(f"{title} shut down")

    app = FastAPI(
        title=title,
        description=description,
        version=version,
        lifespan=lifespan,
        # One server span and one duration measurement per request, see app.core.tracing.
        telemetry=http_telemetry(),
    )

    register_exception_handlers(app)

    # CSRF: reject state-changing cross-origin requests unless the origin is in the CORS
    # allow-list. Registered before CORS so CORS stays outermost and a rejection still
    # carries the CORS headers a trusted frontend needs to read it.
    app.add_middleware(CrossOriginProtectionMiddleware, trusted_origins=settings.CORS_ORIGINS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Response headers a cross-origin script may read: the request ID, e.g. to show it in
        # error reports, and how long a rate-limited client should wait.
        expose_headers=CORS_EXPOSE_HEADERS,
    )

    # Trace context: FastAPI has joined the caller's trace (traceparent header) or started one;
    # this covers the requests it does not trace and records unhandled exceptions on the span.
    app.add_middleware(TraceContextMiddleware)

    # Request ID: registered last so it is outermost and every response carries the ID,
    # including CORS preflights and CSRF rejections.
    app.add_middleware(RequestIDMiddleware)

    for router in routers:
        app.include_router(router)
    # /health sits at the root, outside the versioned prefix: load balancers,
    # container health checks and the frontends probe it directly.
    app.include_router(health_router, tags=["Common"])
    register_api_docs(app)
    return app
