"""Guard tests for the worker kernel and the services' jobs."""

import asyncio
from types import SimpleNamespace
from typing import Any

import procrastinate
import pytest
from procrastinate.testing import InMemoryConnector

from app.config.settings import settings
from app.worker import create_task_app, create_worker
from app.worker import factory as worker
from services.auth.worker import heartbeat
from services.auth.worker import tasks as auth_tasks
from services.example.worker import tasks as example_tasks
from services.example.worker import tick


def test_heartbeat_runs_every_five_minutes() -> None:
    periodic = auth_tasks.periodic_registry.periodic_tasks[("auth.heartbeat", "")]

    assert periodic.task is heartbeat
    assert periodic.cron == "*/5 * * * *"


def test_heartbeat_runs_never_overlap_nor_pile_up() -> None:
    # lock: one run at a time; queueing_lock: a tick is skipped while the last one waits.
    assert (heartbeat.lock, heartbeat.queueing_lock) == ("auth.heartbeat", "auth.heartbeat")


def test_each_service_jobs_are_on_its_own_queue() -> None:
    assert heartbeat.queue == "auth"
    assert tick.queue == "example"


@pytest.mark.asyncio
async def test_heartbeat_runs_on_a_worker() -> None:
    connector = InMemoryConnector()
    with auth_tasks.replace_connector(connector) as app:
        await heartbeat.defer_async(timestamp=0)
        await app.run_worker_async(wait=False)

    # Successful runs are deleted from the table, failed ones are kept.
    assert connector.jobs == {}


@pytest.mark.parametrize(("service", "tasks"), [("auth", auth_tasks), ("example", example_tasks)])
def test_each_service_looks_for_stalled_runs_on_its_own_queue(service: str, tasks: procrastinate.App) -> None:
    periodic = tasks.periodic_registry.periodic_tasks[(f"{service}.retry_stalled_jobs", "")]

    assert periodic.cron == "*/10 * * * *"
    assert (periodic.task.queue, periodic.task.queueing_lock) == (service, f"{service}.retry_stalled_jobs")


@pytest.mark.asyncio
async def test_runs_whose_worker_died_go_back_in_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    # A run left "doing" by a dead worker keeps its lock: without a retry, a job with a lock never runs again.
    stalled = [SimpleNamespace(task_name="auth.heartbeat", id=7)]
    searched: list[str] = []
    retried: list[object] = []

    async def get_stalled_jobs(*, queue: str) -> list[SimpleNamespace]:
        searched.append(queue)
        return stalled

    async def retry_job(job: object) -> None:
        retried.append(job)

    monkeypatch.setattr(auth_tasks.job_manager, "get_stalled_jobs", get_stalled_jobs)
    monkeypatch.setattr(auth_tasks.job_manager, "retry_job", retry_job)

    await auth_tasks.tasks["auth.retry_stalled_jobs"](timestamp=0)

    assert searched == ["auth"]
    assert retried == stalled


@pytest.mark.parametrize(
    ("name", "queue", "problem"),
    [
        ("tick", "billing", "must start with 'billing'"),
        ("example.tick", "billing", "must start with 'billing'"),
        ("billing.tick", "default", "is on queue 'default'"),
    ],
)
def test_a_job_that_is_not_the_service_own_is_refused(name: str, queue: str, problem: str) -> None:
    # Periodic ticks are told apart by job name across every queue, and a worker
    # listens to its service's queue only: either mistake would lose runs silently.
    tasks = create_task_app()

    @tasks.task(name=name, queue=queue)
    async def job() -> None: ...

    with pytest.raises(ValueError, match=problem):
        create_worker("billing", tasks=tasks)


@pytest.mark.asyncio
async def test_a_worker_takes_jobs_from_its_own_queue_only(monkeypatch: pytest.MonkeyPatch) -> None:
    started: dict[str, Any] = {}

    async def run_worker_async(**options: Any) -> None:
        started.update(options)

    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", True)
    with example_tasks.replace_connector(InMemoryConnector()) as app:
        monkeypatch.setattr(app, "run_worker_async", run_worker_async)
        scheduler = await create_worker("example", tasks=app)._start_scheduler("instance-1")
        assert scheduler is not None
        await scheduler

    assert started["queues"] == ["example"]
    assert started["name"] == "instance-1"


@pytest.mark.asyncio
async def test_a_worker_without_jobs_refuses_the_scheduler_role(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", True)

    with pytest.raises(ValueError, match="has no jobs"):
        await create_worker("billing")._start_scheduler("instance-1")


@pytest.mark.asyncio
async def test_a_scheduler_that_stops_on_its_own_stops_the_worker() -> None:
    async def lost_the_database() -> None:
        raise ConnectionError("database is gone")

    scheduler = asyncio.create_task(lost_the_database())

    with pytest.raises(ConnectionError):
        await worker._wait_for_stop(asyncio.Event(), scheduler)


@pytest.mark.asyncio
async def test_a_shutdown_signal_stops_the_wait() -> None:
    stop_event = asyncio.Event()
    scheduler = asyncio.create_task(asyncio.Event().wait())
    stop_event.set()

    await worker._wait_for_stop(stop_event, scheduler)

    assert not scheduler.done()
    scheduler.cancel()
