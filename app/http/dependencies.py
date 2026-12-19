"""
API-layer dependencies shared by every service

The database session, pagination, and the rate limit every route under
API_PREFIX is mounted with. Who the caller is: app.http.auth.
"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Any

from fastapi import Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.core.exceptions import TooManyRequestsException
from app.core.logging import logger
from app.core.rate_limit import RateLimiter
from app.db.postgres import get_db
from app.db.redis import get_redis

DBSessionDep = Annotated[AsyncSession, Depends(get_db)]

DEFAULT_PAGE_SIZE = 20


class PageParams(BaseModel):
    """Pagination query parameters: `?page=1&page_size=20`.

    The names and the default page size are shared with the Go backends
    (docs/api/contract.yaml). Pair it with app.core.responses.page_response.
    """

    page: int = Field(1, ge=1, description="Page number, starting from 1")
    page_size: int = Field(DEFAULT_PAGE_SIZE, ge=1, description="Items per page")

    @property
    def offset(self) -> int:
        """Number of rows to skip for this page."""
        return (self.page - 1) * self.page_size


PageParamsDep = Annotated[PageParams, Query()]


# ============ Rate Limiting ============

RATE_LIMIT_API = "api"  # every route under /api/v1


def get_rate_limiter() -> RateLimiter:
    """Return the request counter behind the rate limit rules."""
    return RateLimiter(get_redis())


def rate_limit(rule: str, limits: Callable[[], tuple[int, int]]) -> Callable[[Request], Awaitable[None]]:
    """Build the dependency that limits requests per client IP under one rule.

    `limits` returns (requests, window in seconds); it is read on every request,
    so a changed setting takes effect at once. Each rule keeps its own counters,
    so a stricter rule of a few endpoints does not eat into the general one.

    The client IP is the peer address the server reports. Behind a reverse proxy
    the server must be told to trust the proxy's forwarded headers (uvicorn
    --proxy-headers --forwarded-allow-ips), or every client shares the proxy's
    address and its one counter. When the limiter itself fails, or does not
    answer within RATE_LIMIT_TIMEOUT_MS, the request is let through: a Redis
    that is unreachable or hangs must not take the API down with it.
    """

    async def enforce(request: Request) -> None:
        requests, window_seconds = limits()
        if not settings.RATE_LIMIT_ENABLED or requests <= 0 or window_seconds <= 0:
            return

        client = request.client.host if request.client else "unknown"
        try:
            async with asyncio.timeout(settings.RATE_LIMIT_TIMEOUT_MS / 1000):
                allowed, retry_after = await get_rate_limiter().allow(
                    rule, client, requests, timedelta(seconds=window_seconds)
                )
        except TimeoutError:
            logger.warning(
                f"Rate limiter timed out after {settings.RATE_LIMIT_TIMEOUT_MS} ms; request allowed, rule={rule}"
            )
            return
        except Exception as e:
            logger.warning(f"Rate limiter unavailable; request allowed, rule={rule}: {e}")
            return

        if not allowed:
            # A client told to wait 0 seconds retries at once.
            raise TooManyRequestsException(retry_after=max(math.ceil(retry_after.total_seconds()), 1))

    return enforce


limit_api_requests = rate_limit(
    RATE_LIMIT_API, lambda: (settings.RATE_LIMIT_API_REQUESTS, settings.RATE_LIMIT_API_WINDOW_SECONDS)
)

# The versioned prefix of every business route (the contract shared with the Go backends
# and the frontends). Each service mounts its routes under a path of its own below it.
API_PREFIX = "/api/v1"

# What every router mounted under API_PREFIX is created or included with: the
# general rate limit, and the response a limited client gets
# (tests/test_rate_limit.py checks every route of every service).
API_ROUTER_OPTIONS: dict[str, Any] = {
    "dependencies": [Depends(limit_api_requests)],
    "responses": {
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "description": "Too many requests; the Retry-After header gives the seconds to wait",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
        }
    },
}
