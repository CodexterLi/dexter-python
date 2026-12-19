"""
Redis Stream message queue package.

Provides a unified Redis Stream consumer architecture, supporting:
- Generic StreamConsumer base class
- ConsumerManager for managing multiple consumers
- Automatic consumer group creation
- Pending message recovery
- Dead-letter queue (DLQ)

A service writes its consumers as StreamConsumer subclasses (services/example/consumers.py
is the template) and passes them to app.worker.factory.create_worker by name. Its worker
runs the ones listed in QUEUE_WORKER_CONSUMERS when QUEUE_WORKER_ENABLED is true.

Package layout:
    queue/
    ├── __init__.py           # Public exports
    ├── base.py               # StreamConsumer base class, StreamMessage
    └── manager.py            # ConsumerManager
"""

from app.worker.queue.base import StreamConsumer, StreamMessage
from app.worker.queue.manager import ConsumerManager

__all__ = [
    "ConsumerManager",
    "StreamConsumer",
    "StreamMessage",
]
