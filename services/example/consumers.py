"""
Example consumer.

A basic Stream consumer example showing how to implement a custom consumer.

Usage:
    1. Copy this file and rename it after your consumer
    2. Change stream_name to your queue name
    3. Implement process() with your business logic
    4. Pass the class to create_worker in the service's worker.py, under the name
       QUEUE_WORKER_CONSUMERS selects it by
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.logging import logger
from app.worker.queue.base import StreamConsumer, StreamMessage

if TYPE_CHECKING:
    from redis import asyncio as aioredis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class ExampleConsumer(StreamConsumer):
    """
    Example consumer.

    Demonstrates basic StreamConsumer usage.

    Features:
    - Inherits from the StreamConsumer base class
    - Sets queue configuration
    - Implements process()

    Example:
        >>> consumer = ExampleConsumer(redis, session_factory)
        >>> await consumer.start()
    """

    # =========================================================================
    # Configuration
    # =========================================================================

    stream_name = "example"
    """Queue name (used for logging and key generation)"""

    # Optional: explicit external Stream key (defaults to QueueKeys-generated)
    # stream_key = "external:events"
    # group_name = "my-consumer-group"

    batch_size = 10
    """Number of messages read per batch"""

    block_ms = 5000
    """Blocking wait time (milliseconds)"""

    max_retries = 3
    """Max retry count"""

    # =========================================================================
    # Initialization
    # =========================================================================

    def __init__(
        self,
        redis: aioredis.Redis,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        instance_id: str = "0",
    ):
        """
        Initialize the consumer.

        Args:
            redis: Redis client
            session_factory: database session factory
            instance_id: instance ID (distinguishes multi-instance deployments)
        """
        super().__init__(redis, instance_id=instance_id)
        self._session_factory = session_factory

    # =========================================================================
    # Message processing
    # =========================================================================

    async def process(self, message: StreamMessage) -> bool:
        """
        Process a message.

        Returns:
            True on success (message is ACKed), False on failure (retried).
        """
        logger.info(f"[{self.stream_name}] Processing message: {message.id}")
        logger.debug(f"[{self.stream_name}] Message data: {message.data}")

        try:
            # TODO: implement your business logic here
            # For example:
            # async with self._session_factory() as session:
            #     # perform database operations
            #     await session.commit()

            # Example: print the message contents
            for key, value in message.data.items():
                logger.debug(f"  {key}: {value}")

            logger.info(f"[{self.stream_name}] Message {message.id} processed successfully")
            return True

        except Exception as e:
            logger.error(f"[{self.stream_name}] Failed to process message {message.id}: {e}")
            return False
