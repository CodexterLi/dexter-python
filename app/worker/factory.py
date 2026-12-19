"""
create_worker: the one way a service builds its background worker

A service's worker runs the roles switched on in its configuration: its
scheduled and deferred jobs (Procrastinate, SCHEDULER_ENABLED) and its Redis
Streams consumers (QUEUE_WORKER_ENABLED, the names in QUEUE_WORKER_CONSUMERS).
No role is enabled by default, so a worker never runs anything by accident.
The kernel brings up telemetry, Redis and PostgreSQL, stops everything in order
on SIGINT / SIGTERM, and stops the process when the job worker dies.

    # services/billing/worker.py
    tasks = create_task_app()
    ...  # the jobs, see app.worker.scheduler
    worker = create_worker("billing", tasks=tasks, consumers={"invoices": InvoiceConsumer})

    if __name__ == "__main__":
        worker.main()  # python -m services.billing.worker
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
from typing import TYPE_CHECKING, Protocol

from app.config.settings import require_secret_key, settings
from app.core.logging import logger, setup_logging
from app.core.telemetry import Telemetry, start_telemetry
from app.db.postgres import close_db, get_engine, get_session_factory
from app.db.redis import close_redis, get_redis, init_redis
from app.worker.queue import ConsumerManager, StreamConsumer
from app.worker.scheduler import add_stalled_job_retry, check_tasks

if TYPE_CHECKING:
    from collections.abc import Mapping

    import procrastinate
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class ConsumerFactory(Protocol):
    """What builds a consumer: a StreamConsumer subclass taking these arguments."""

    def __call__(
        self, redis: Redis, session_factory: async_sessionmaker[AsyncSession], *, instance_id: str
    ) -> StreamConsumer: ...


class Worker:
    """The background worker of one service."""

    def __init__(
        self,
        name: str,
        tasks: procrastinate.App | None,
        consumers: Mapping[str, ConsumerFactory],
    ) -> None:
        self.name = name
        self.tasks = tasks
        self.consumers = dict(consumers)

    def main(self) -> None:
        """CLI entrypoint: run until SIGINT / SIGTERM."""
        asyncio.run(self.run())

    async def run(self) -> None:
        """Run the enabled roles until a shutdown signal, then stop them in order."""
        setup_logging()
        if not (settings.SCHEDULER_ENABLED or settings.QUEUE_WORKER_ENABLED):
            logger.warning("No worker role enabled; set SCHEDULER_ENABLED or QUEUE_WORKER_ENABLED to true")
            return

        # Jobs and consumers read the same encrypted data as the API, with the same key.
        require_secret_key(settings)
        # The same telemetry as the API: a job run or a consumed message is a trace of its own.
        telemetry = start_telemetry(settings)
        await init_redis()
        telemetry.instrument(engine=get_engine().sync_engine, redis=get_redis())

        instance_id = _get_instance_id()
        logger.info(f"Worker of {self.name} starting, instance_id={instance_id}")

        stop_event = asyncio.Event()
        _install_signal_handlers(stop_event)

        manager = await self._start_queue_worker(instance_id)
        scheduler = await self._start_scheduler(instance_id)

        logger.info(f"Worker of {self.name} started")
        try:
            await _wait_for_stop(stop_event, scheduler)
        finally:
            await self._shutdown(manager, scheduler, telemetry)

    async def _start_scheduler(self, instance_id: str) -> asyncio.Task[None] | None:
        """Start the Procrastinate worker that runs this service's jobs, if enabled by configuration."""
        if not settings.SCHEDULER_ENABLED:
            logger.info("Scheduler worker disabled")
            return None
        if self.tasks is None:
            raise ValueError(f"SCHEDULER_ENABLED is true, but {self.name} has no jobs")

        await self.tasks.open_async()
        periodic_count = len(self.tasks.periodic_registry.periodic_tasks)
        task = asyncio.create_task(
            self.tasks.run_worker_async(
                name=instance_id,
                # Only this service's queue: the tables are shared with every other service's jobs.
                queues=[self.name],
                shutdown_graceful_timeout=settings.WORKER_SHUTDOWN_TIMEOUT_SECONDS,
            ),
            name="scheduler",
        )
        logger.info(f"Scheduler worker started, queue: {self.name}, periodic jobs: {periodic_count}")
        return task

    async def _start_queue_worker(self, instance_id: str) -> ConsumerManager:
        """Start this service's Redis Streams consumers if enabled by configuration."""
        manager = ConsumerManager.get_instance()
        if not settings.QUEUE_WORKER_ENABLED:
            logger.info("Queue worker disabled")
            return manager

        redis = get_redis()
        session_factory = get_session_factory()
        for consumer_name in settings.QUEUE_WORKER_CONSUMERS:
            consumer_class = self.consumers.get(consumer_name)
            if consumer_class is None:
                raise ValueError(
                    f"Unknown queue consumer of {self.name}: {consumer_name} "
                    f"(QUEUE_WORKER_CONSUMERS of this worker names {self.name}'s consumers only: {sorted(self.consumers)})"
                )
            manager.register(consumer_class(redis, session_factory, instance_id=instance_id))

        await manager.start_all()
        logger.info(f"Queue worker started, consumers: {settings.QUEUE_WORKER_CONSUMERS}")
        return manager

    async def _stop_scheduler(self, scheduler: asyncio.Task[None]) -> None:
        """Stop the scheduler: running jobs get WORKER_SHUTDOWN_TIMEOUT_SECONDS to finish, then are aborted."""
        scheduler.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await scheduler
        if self.tasks is not None:
            await self.tasks.close_async()

    async def _shutdown(
        self, manager: ConsumerManager, scheduler: asyncio.Task[None] | None, telemetry: Telemetry
    ) -> None:
        """Shut down background roles and infrastructure connections, then flush the telemetry."""
        try:
            await asyncio.wait_for(manager.stop_all(), timeout=settings.WORKER_SHUTDOWN_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning("Queue worker shutdown timed out")

        if scheduler is not None:
            await self._stop_scheduler(scheduler)
        await close_redis()
        await close_db()
        await telemetry.shutdown()
        logger.info(f"Worker of {self.name} stopped")


def create_worker(
    name: str,
    *,
    tasks: procrastinate.App | None = None,
    consumers: Mapping[str, ConsumerFactory] | None = None,
) -> Worker:
    """Build the worker of the service `name` from its task app and its consumers.

    `consumers` maps the names QUEUE_WORKER_CONSUMERS selects from to what builds
    each consumer.

    With jobs, the worker also runs `<name>.retry_stalled_jobs`
    (app.worker.scheduler.add_stalled_job_retry).

    Raises:
        ValueError: a job of `tasks` is not the service's own (see app.worker.scheduler.check_tasks).
    """
    if tasks is not None:
        add_stalled_job_retry(tasks, name)
        check_tasks(tasks, name)
    return Worker(name, tasks, consumers or {})


def _get_instance_id() -> str:
    """Return the current worker instance ID."""
    if settings.WORKER_INSTANCE_ID:
        return settings.WORKER_INSTANCE_ID
    return f"{socket.gethostname()}-{os.getpid()}"


async def _wait_for_stop(stop_event: asyncio.Event, scheduler: asyncio.Task[None] | None) -> None:
    """Wait for a shutdown signal; a scheduler that stops on its own (it lost the database) stops the process."""
    stop = asyncio.create_task(stop_event.wait(), name="stop signal")
    waiting: set[asyncio.Task[object]] = {stop} if scheduler is None else {stop, scheduler}
    done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
    if stop not in done:
        stop.cancel()
    if scheduler is not None and scheduler in done:
        # Raises what stopped it; a clean return still means the jobs no longer run.
        scheduler.result()
        raise RuntimeError("Scheduler worker stopped unexpectedly")


def _install_signal_handlers(stop_event: asyncio.Event) -> None:
    """Install shutdown signal handlers."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)
