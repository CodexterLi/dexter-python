"""
Example service: the background worker

One periodic job and one Redis Streams consumer, run by the roles switched on in
the configuration (SCHEDULER_ENABLED; QUEUE_WORKER_ENABLED with "example" in
QUEUE_WORKER_CONSUMERS). A job's name starts with the service's name and a dot
and it runs on the service's queue (app.worker.scheduler).
Run with: make worker SERVICE=example (python -m services.example.worker).
"""

from app.core.logging import logger
from app.worker import create_task_app, create_worker
from services.example.consumers import ExampleConsumer

SERVICE = "example"

tasks = create_task_app()


@tasks.periodic(cron="*/10 * * * *")
@tasks.task(name="example.tick", queue=SERVICE, lock="example.tick", queueing_lock="example.tick")
async def tick(timestamp: int) -> None:
    """A thin trigger: a real job calls into the service layer here."""
    logger.info(f"Example tick {timestamp}")


worker = create_worker(SERVICE, tasks=tasks, consumers={"example": ExampleConsumer})

if __name__ == "__main__":
    worker.main()
