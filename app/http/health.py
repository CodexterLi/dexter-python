"""
Health check of a service

Every service created with app.http.factory.create_api answers GET /health: load
balancers, container health checks and the frontends probe it directly.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import Response, status
from pydantic import BaseModel, Field

from app.core.logging import logger
from app.db.postgres import check_db_health
from app.db.redis import check_redis_health
from app.http.routing import api_router

# Bounds each probe so a hung dependency cannot stall the endpoint.
HEALTH_CHECK_TIMEOUT_SECONDS = 2.0


class HealthResponse(BaseModel):
    """Health check response."""

    status: Literal["ok", "degraded"] = Field(description="ok when every dependency is reachable")
    checks: dict[str, bool] = Field(description="Dependency name to reachability")


health_router = api_router()


async def _probe(name: str, check: Callable[[], Awaitable[bool]]) -> bool:
    """Run one dependency probe; a probe that does not answer in time counts as unreachable."""
    try:
        async with asyncio.timeout(HEALTH_CHECK_TIMEOUT_SECONDS):
            return await check()
    except TimeoutError:
        logger.warning(f"Health check timed out: {name}")
        return False


@health_router.get(
    "/health",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse, "description": "A dependency is down"}},
    summary="Health check",
)
async def health_check(response: Response) -> HealthResponse:
    async with asyncio.TaskGroup() as tg:
        db_task = tg.create_task(_probe("db", check_db_health))
        redis_task = tg.create_task(_probe("redis", check_redis_health))
    checks = {"db": db_task.result(), "redis": redis_task.result()}

    if not all(checks.values()):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="degraded", checks=checks)
    return HealthResponse(status="ok", checks=checks)
