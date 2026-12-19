"""
Consumer manager.

Manages the lifecycle of multiple Redis Stream consumers.

Features:
- Register multiple consumers
- Unified start/stop
- Status query
- Singleton pattern
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.logging import logger

if TYPE_CHECKING:
    from app.worker.queue.base import StreamConsumer


class ConsumerManager:
    """
    Consumer manager.

    Manages the lifecycle of multiple Stream consumers.

    Example:
        >>> manager = ConsumerManager()
        >>> manager.register(EnergyDepositConsumer(redis, session_factory))
        >>> manager.register(OrderNotificationConsumer(redis))
        >>>
        >>> await manager.start_all()
        >>> # ... application runs ...
        >>> await manager.stop_all()
    """

    _instance: ConsumerManager | None = None

    def __init__(self) -> None:
        """Initialize the manager."""
        self._consumers: list[StreamConsumer] = []
        self._running = False

    @classmethod
    def get_instance(cls) -> ConsumerManager:
        """Get the singleton instance."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def register(self, consumer: StreamConsumer) -> None:
        """Register a consumer."""
        # Check for an already-registered consumer with the same stream name
        existing = next(
            (c for c in self._consumers if c.stream_name == consumer.stream_name),
            None,
        )
        if existing:
            logger.warning(f"Consumer for stream '{consumer.stream_name}' already registered, replacing")
            self._consumers.remove(existing)

        self._consumers.append(consumer)
        logger.info(f"Registered consumer: {consumer.stream_name}")

    def unregister(self, stream_name: str) -> bool:
        """Unregister a consumer by stream name."""
        consumer = next(
            (c for c in self._consumers if c.stream_name == stream_name),
            None,
        )
        if consumer:
            self._consumers.remove(consumer)
            logger.info(f"Unregistered consumer: {stream_name}")
            return True
        return False

    async def start_all(self) -> None:
        """Start all consumers."""
        if self._running:
            logger.warning("ConsumerManager is already running")
            return

        if not self._consumers:
            logger.warning("No consumers registered")
            return

        logger.info(f"Starting {len(self._consumers)} consumer(s)...")

        for consumer in self._consumers:
            try:
                await consumer.start()
            except Exception as e:
                logger.error(f"Failed to start consumer {consumer.stream_name}: {e}")

        self._running = True
        logger.info("All consumers started")

    async def stop_all(self) -> None:
        """Stop all consumers."""
        if not self._running:
            return

        logger.info(f"Stopping {len(self._consumers)} consumer(s)...")

        for consumer in self._consumers:
            try:
                await consumer.stop()
            except Exception as e:
                logger.error(f"Failed to stop consumer {consumer.stream_name}: {e}")

        self._running = False
        logger.info("All consumers stopped")

    async def start_one(self, stream_name: str) -> bool:
        """Start a single consumer by stream name."""
        consumer = next(
            (c for c in self._consumers if c.stream_name == stream_name),
            None,
        )
        if not consumer:
            logger.warning(f"Consumer not found: {stream_name}")
            return False

        try:
            await consumer.start()
            return True
        except Exception as e:
            logger.error(f"Failed to start consumer {stream_name}: {e}")
            return False

    async def stop_one(self, stream_name: str) -> bool:
        """Stop a single consumer by stream name."""
        consumer = next(
            (c for c in self._consumers if c.stream_name == stream_name),
            None,
        )
        if not consumer:
            logger.warning(f"Consumer not found: {stream_name}")
            return False

        try:
            await consumer.stop()
            return True
        except Exception as e:
            logger.error(f"Failed to stop consumer {stream_name}: {e}")
            return False

    @property
    def is_running(self) -> bool:
        """Whether the manager is running."""
        return self._running

    @property
    def consumer_count(self) -> int:
        """Number of registered consumers."""
        return len(self._consumers)

    def get_consumer(self, stream_name: str) -> StreamConsumer | None:
        """Get a consumer by stream name, or None if not found."""
        return next(
            (c for c in self._consumers if c.stream_name == stream_name),
            None,
        )

    async def get_status(self) -> dict[str, Any]:
        """Get status of all consumers as a dict."""
        consumers_status = []
        for consumer in self._consumers:
            try:
                status = await consumer.get_status()
                consumers_status.append(status)
            except Exception as e:
                consumers_status.append(
                    {
                        "stream_name": consumer.stream_name,
                        "error": str(e),
                    }
                )

        return {
            "running": self._running,
            "consumer_count": len(self._consumers),
            "consumers": consumers_status,
        }
