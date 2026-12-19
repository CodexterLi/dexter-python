"""
Scheduled and deferred jobs, run by Procrastinate: the schedule and every run are rows in PostgreSQL.

Each service creates its own task app with `create_task_app()` and declares its jobs on it
(services/<name>/worker.py). Its worker runs them when SCHEDULER_ENABLED is true, and any
number of replicas may: each tick of a periodic job is deferred once, whichever replica
gets there first, and each run is executed by exactly one.

    tasks = create_task_app()

    @tasks.periodic(cron="*/10 * * * *")
    @tasks.task(name="billing.close_day", queue="billing", lock="billing.close_day", queueing_lock="billing.close_day")
    async def close_day(timestamp: int) -> None:
        ...  # a thin trigger: call a service or usecase

Every service shares Procrastinate's tables, so a job belongs to its service by name and
queue: the name starts with the service's name and a dot, the queue is the service's
name. A service's worker listens to its own queue only (check_tasks, run by
app.worker.factory.create_worker, refuses anything else). `lock` keeps two runs of the job
from overlapping; `queueing_lock` skips a tick while the previous one is still waiting to run.

A run whose worker died (killed, out of memory, cut off from the database) stays "doing"
and keeps its lock, so its job would never run again: every service's worker also runs
`<service>.retry_stalled_jobs` (add_stalled_job_retry), which puts such runs back in the queue.

Procrastinate's tables are created by its own Alembic revisions (`make migrate`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import procrastinate
from psycopg_pool import AsyncConnectionPool

from app.core.logging import logger
from app.core.tracing import record_exception, start_span
from app.db.postgres import get_psycopg_conninfo

if TYPE_CHECKING:
    from procrastinate.job_context import JobContext
    from procrastinate.middleware import AsyncCallNext
    from procrastinate.worker import Worker

# Jobs run at the same time on one worker; two runs of the same job never overlap
# when it sets `lock` (see the package docstring).
WORKER_CONCURRENCY = 4

# How the names of Procrastinate's own tasks start; they are registered on every app.
BUILTIN_TASK_PREFIX = "builtin:"

# How often a service looks for runs whose worker stopped sending heartbeats.
STALLED_JOB_RETRY_CRON = "*/10 * * * *"


def _create_pool(**kwargs: Any) -> AsyncConnectionPool:
    """Build the connection pool when the worker opens the app, from the same settings as the API."""
    return AsyncConnectionPool(conninfo=get_psycopg_conninfo(), **kwargs)


async def trace_job(call_next: AsyncCallNext, context: JobContext, worker: Worker) -> Any:
    """Make each run a span, and a trace of its own.

    What the job does (SQL, Redis) hangs below it, and its log records carry the
    trace ID. Only the task name, queue and job ID go into the span: never the
    arguments.
    """
    job = context.job
    attributes: dict[str, str | int] = {"job.name": job.task_name, "job.queue": job.queue}
    if job.id is not None:
        attributes["job.id"] = job.id
    with start_span(f"job {job.task_name}", attributes=attributes) as span:
        try:
            return await call_next()
        except Exception as e:
            record_exception(span, e)
            logger.error(f"Job failed: {job.task_name} (id={job.id}), error: {e}")
            raise


def create_task_app() -> procrastinate.App:
    """Return a new task app on the shared PostgreSQL, with the defaults every worker runs with."""
    return procrastinate.App(
        connector=procrastinate.PsycopgConnector(pool_factory=_create_pool),
        worker_defaults={
            "concurrency": WORKER_CONCURRENCY,
            # Finished runs leave the table; failed ones stay for inspection
            # (`procrastinate --app=services.<name>.worker.tasks shell`).
            "delete_jobs": "successful",
            # The worker (app.worker.factory) owns SIGINT / SIGTERM and stops it by cancelling it.
            "install_signal_handlers": False,
            "worker_middleware": [trace_job],
        },
    )


def check_tasks(tasks: procrastinate.App, service: str) -> None:
    """Refuse a job that is not the service's own by name and queue.

    Procrastinate tells periodic ticks apart by job name alone, across every
    queue: two services with a job of the same name would skip each other's
    ticks. And a job outside the service's queue would never run, since its
    worker listens to that queue only.

    Raises:
        ValueError: a job's name does not start with "<service>." or its queue is not the service's.
    """
    for task in tasks.tasks.values():
        name = task.name
        if name.startswith(BUILTIN_TASK_PREFIX):
            continue  # Procrastinate's own maintenance tasks, which no worker runs unless deferred by hand
        if not name.startswith(f"{service}."):
            raise ValueError(f"Job {name!r} of service {service!r}: its name must start with {service!r} and a dot")
        if task.queue != service:
            raise ValueError(f"Job {name!r} of service {service!r} is on queue {task.queue!r}, not {service!r}")


def add_stalled_job_retry(tasks: procrastinate.App, service: str) -> None:
    """Register `<service>.retry_stalled_jobs`: put back in the queue the service's runs whose worker died.

    A run is stalled once its worker has sent no heartbeat for 30 seconds (Procrastinate's
    default). Only the service's own queue is searched, so each service mends its own jobs.
    """
    name = f"{service}.retry_stalled_jobs"
    if name in tasks.tasks:
        return

    @tasks.periodic(cron=STALLED_JOB_RETRY_CRON)
    @tasks.task(name=name, queue=service, queueing_lock=name)
    async def retry_stalled_jobs(timestamp: int) -> None:
        for job in await tasks.job_manager.get_stalled_jobs(queue=service):
            logger.warning(f"Retrying stalled job: {job.task_name} (id={job.id})")
            await tasks.job_manager.retry_job(job)
