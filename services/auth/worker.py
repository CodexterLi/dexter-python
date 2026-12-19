"""
Authentication service: the background worker

Runs the service's jobs when SCHEDULER_ENABLED is true. The heartbeat logs a
liveness message every five minutes, once whatever the number of replicas.
It doubles as the reference implementation for new jobs: keep the job function
a thin trigger (schedule, resource acquisition, a call into the service layer,
logging); business logic belongs in services or usecases. Pure infrastructure
maintenance like this heartbeat may live inline.
Run with: make worker (python -m services.auth.worker).
"""

from app.core.logging import logger
from app.worker import create_task_app, create_worker

SERVICE = "auth"

tasks = create_task_app()


@tasks.periodic(cron="*/5 * * * *")
@tasks.task(name="auth.heartbeat", queue=SERVICE, lock="auth.heartbeat", queueing_lock="auth.heartbeat")
async def heartbeat(timestamp: int) -> None:
    """Log a heartbeat message to confirm the scheduler is running."""
    logger.info(f"Scheduler heartbeat (tick {timestamp})")


worker = create_worker(SERVICE, tasks=tasks)

if __name__ == "__main__":
    worker.main()
