"""
Redis Stream consumer base class.

Generic Stream consumer implementation; subclasses only implement process().

Features:
- Automatic consumer group creation
- Blocking reads via XREADGROUP
- Automatic ACK of successfully processed messages
- Pending message recovery (auto-claim after restart)
- Failure retry + dead-letter queue (DLQ)
- Graceful shutdown
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from opentelemetry.trace import SpanKind, Status, StatusCode

from app.core.logging import logger
from app.core.tracing import TRACE_HEADER, record_exception, start_span, untraced
from app.db.redis_keys import QueueKeys

if TYPE_CHECKING:
    from redis import asyncio as aioredis
    from redis.typing import EncodableT, FieldT


@dataclass
class StreamMessage:
    """
    Stream message wrapper.

    Attributes:
        id: message ID (e.g. "1234567890123-0")
        data: message data dict
        stream: source Stream key
        retry_count: number of retries so far
        first_seen: first-processed timestamp (milliseconds)
    """

    id: str
    data: dict[str, str]
    stream: str
    retry_count: int = 0
    first_seen: int = field(default_factory=lambda: int(time.time() * 1000))


class StreamConsumer(ABC):
    """
    Redis Stream consumer base class.

    Subclasses must:
    1. Set the stream_name class attribute
    2. Implement process()

    Example:
        >>> class MyConsumer(StreamConsumer):
        ...     stream_name = "my_queue"
        ...
        ...     async def process(self, message: StreamMessage) -> bool:
        ...         print(f"Processing: {message.data}")
        ...         return True
    """

    # =========================================================================
    # Configuration (overridable by subclasses)
    # =========================================================================

    stream_name: str
    """Queue name, used for logging and internal queue key generation (must be set by subclasses)"""

    # External Stream config (optional; used directly when set, otherwise keys are generated via QueueKeys)
    stream_key: str | None = None
    """Explicit Stream key (for external Streams, e.g. asset:events)"""

    group_name: str | None = None
    """Explicit consumer group name"""

    batch_size: int = 10
    """Number of messages read per XREADGROUP call"""

    block_ms: int = 5000
    """XREADGROUP blocking wait time (milliseconds)"""

    max_retries: int = 3
    """Max retries per message; moved to the DLQ once exceeded"""

    claim_idle_ms: int = 60000
    """Idle threshold for claiming pending messages (milliseconds), default 60 seconds"""

    # =========================================================================
    # Initialization
    # =========================================================================

    def __init__(
        self,
        redis: aioredis.Redis,
        *,
        instance_id: str = "0",
    ):
        """
        Initialize the consumer.

        Args:
            redis: Redis client
            instance_id: instance ID, distinguishes consumers across multi-instance deployments
        """
        self._redis = redis
        self._instance_id = instance_id
        self._running = False
        self._task: asyncio.Task[None] | None = None

        # Build keys and names
        # If stream_key is set, use the external Stream; otherwise use the internal queue
        if self.stream_key:
            # External Stream mode
            self._stream_key = self.stream_key
            self._group_name = self.group_name or f"{self.stream_name}-consumer-group"
        else:
            # Internal queue mode
            self._stream_key = QueueKeys.stream(self.stream_name)
            self._group_name = QueueKeys.consumer_group(self.stream_name)

        # DLQ and consumer name always use internal naming
        self._dlq_key = QueueKeys.dlq(self.stream_name)
        self._consumer_name = QueueKeys.consumer_name(self.stream_name, instance_id)

    # =========================================================================
    # Lifecycle
    # =========================================================================

    async def start(self) -> None:
        """Start the consumer."""
        if self._running:
            logger.warning(f"[{self.stream_name}] Consumer is already running")
            return

        logger.info(f"[{self.stream_name}] Starting consumer: {self._consumer_name}")

        # Ensure the consumer group exists
        await self._ensure_group()

        self._running = True
        self._task = asyncio.create_task(
            self._consumer_loop(),
            name=f"consumer-{self.stream_name}",
        )

        logger.info(f"[{self.stream_name}] Consumer started")

    async def stop(self) -> None:
        """Stop the consumer."""
        if not self._running:
            return

        logger.info(f"[{self.stream_name}] Stopping consumer...")
        self._running = False

        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

        logger.info(f"[{self.stream_name}] Consumer stopped")

    @property
    def is_running(self) -> bool:
        """Whether the consumer is running."""
        return self._running

    # =========================================================================
    # Abstract methods
    # =========================================================================

    @abstractmethod
    async def process(self, message: StreamMessage) -> bool:
        """
        Process a single message.

        Subclasses must implement this method.

        Returns:
            True on success (message is ACKed), False on failure (retried or moved to the DLQ).
        """
        pass

    # =========================================================================
    # Internal methods
    # =========================================================================

    async def _ensure_group(self) -> None:
        """Ensure the consumer group exists."""
        try:
            await self._redis.xgroup_create(
                self._stream_key,
                self._group_name,
                id="0",
                mkstream=True,
            )
            logger.info(f"[{self.stream_name}] Created consumer group: {self._group_name}")
        except Exception as e:
            # BUSYGROUP means the group already exists; ignore it
            if "BUSYGROUP" in str(e):
                logger.debug(f"[{self.stream_name}] Consumer group already exists")
            else:
                raise

    async def _consumer_loop(self) -> None:
        """Main consume loop."""
        logger.debug(f"[{self.stream_name}] Consumer loop started")

        # Handle pending messages first (restart recovery)
        await self._claim_pending()

        while self._running:
            try:
                # Read new messages from the Stream. Polling is kept out of the traces:
                # it would record one span per poll, around the clock.
                with untraced():
                    messages = await self._redis.xreadgroup(
                        groupname=self._group_name,
                        consumername=self._consumer_name,
                        streams={self._stream_key: ">"},
                        count=self.batch_size,
                        block=self.block_ms,
                    )

                if not messages:
                    continue

                # Process the messages. redis-py answers this shape on RESP2 and RESP3 alike,
                # [[stream, [(id, fields), ...]], ...]; its signature is a union of every protocol's.
                for _stream_key, entries in cast("list[list[Any]]", messages):
                    for msg_id, msg_data in entries:
                        await self._handle_message(msg_id, msg_data)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[{self.stream_name}] Consumer loop error: {e}", exc_info=True)
                await asyncio.sleep(1)

        logger.debug(f"[{self.stream_name}] Consumer loop stopped")

    async def _claim_pending(self) -> None:
        """Claim and process pending messages (restart recovery)."""
        try:
            # Fetch pending message info
            # [{"message_id", "consumer", "time_since_delivered", "times_delivered"}, ...]
            pending = cast(
                "list[dict[str, Any]]",
                await self._redis.xpending_range(
                    self._stream_key,
                    self._group_name,
                    min="-",
                    max="+",
                    count=100,
                ),
            )

            if not pending:
                logger.debug(f"[{self.stream_name}] No pending messages")
                return

            logger.info(f"[{self.stream_name}] Found {len(pending)} pending messages")

            # Claim messages idle longer than the threshold
            msg_ids = [p["message_id"] for p in pending if p["time_since_delivered"] >= self.claim_idle_ms]

            if not msg_ids:
                return

            # Claim the messages via XCLAIM
            # [(id, fields), ...]
            claimed = cast(
                "list[tuple[bytes | str, dict[Any, Any]]]",
                await self._redis.xclaim(
                    self._stream_key,
                    self._group_name,
                    self._consumer_name,
                    min_idle_time=self.claim_idle_ms,
                    message_ids=msg_ids,
                ),
            )

            logger.info(f"[{self.stream_name}] Claimed {len(claimed)} pending messages")

            # Process the claimed messages
            for msg_id, msg_data in claimed:
                # Look up pending info to get the retry count
                pending_info = next((p for p in pending if p["message_id"] == msg_id), None)
                retry_count = pending_info["times_delivered"] if pending_info else 0

                await self._handle_message(msg_id, msg_data, retry_count=retry_count)

        except Exception as e:
            logger.error(f"[{self.stream_name}] Failed to claim pending: {e}", exc_info=True)

    async def _handle_message(
        self,
        msg_id: bytes | str,
        msg_data: dict[Any, Any],
        *,
        retry_count: int = 0,
    ) -> None:
        """Decode a raw message (bytes keys/values) and dispatch it to process()."""
        # Decode the message ID
        if isinstance(msg_id, bytes):
            msg_id = msg_id.decode("utf-8")

        # Decode the message data
        decoded_data: dict[str, str] = {}
        for k, v in msg_data.items():
            key = k.decode("utf-8") if isinstance(k, bytes) else k
            value = v.decode("utf-8") if isinstance(v, bytes) else v
            decoded_data[key] = value

        message = StreamMessage(
            id=msg_id,
            data=decoded_data,
            stream=self._stream_key,
            retry_count=retry_count,
        )

        # Handling one message is a span. A producer that put its traceparent into the
        # message has the handling join its trace; otherwise it is a trace of its own.
        with start_span(
            f"process {self.stream_name}",
            kind=SpanKind.CONSUMER,
            attributes={
                "messaging.system": "redis",
                "messaging.operation.type": "process",
                "messaging.destination.name": self._stream_key,
                "messaging.message.id": msg_id,
            },
            traceparent=decoded_data.get(TRACE_HEADER),
        ) as span:
            try:
                # Invoke the subclass handler
                success = await self.process(message)

                if success:
                    # Success: ACK the message
                    await self._redis.xack(self._stream_key, self._group_name, msg_id)
                    logger.debug(f"[{self.stream_name}] Message {msg_id} processed and ACKed")
                else:
                    # Processing failed
                    span.set_status(Status(StatusCode.ERROR))
                    await self._handle_failure(message, "Process returned False")

            except Exception as e:
                record_exception(span, e)
                logger.error(f"[{self.stream_name}] Failed to process message {msg_id}: {e}")
                await self._handle_failure(message, str(e))

    async def _handle_failure(self, message: StreamMessage, error: str) -> None:
        """Handle a failed message: keep it pending for retry, or move it to the DLQ after max retries."""
        if message.retry_count >= self.max_retries:
            # Max retries exceeded; move to the DLQ
            await self._move_to_dlq(message, error)
            # ACK the original message (removes it from pending)
            await self._redis.xack(self._stream_key, self._group_name, message.id)
            logger.warning(
                f"[{self.stream_name}] Message {message.id} moved to DLQ after {message.retry_count} retries"
            )
        else:
            # Keep it pending; it will be claimed again later
            logger.debug(
                f"[{self.stream_name}] Message {message.id} will be retried "
                f"(attempt {message.retry_count + 1}/{self.max_retries})"
            )

    async def _move_to_dlq(self, message: StreamMessage, error: str) -> None:
        """Move a message to the dead-letter queue."""
        # The message's own fields first: the bookkeeping below wins over a field of the same name.
        dlq_data: dict[FieldT, EncodableT] = {}
        dlq_data.update(message.data.items())
        dlq_data |= {
            "_original_id": message.id,
            "_original_stream": message.stream,
            "_error": error,
            "_retry_count": str(message.retry_count),
            "_failed_at": str(int(time.time() * 1000)),
        }

        await self._redis.xadd(self._dlq_key, dlq_data)

    # =========================================================================
    # Status query
    # =========================================================================

    async def get_status(self) -> dict[str, Any]:
        """Get consumer status as a dict."""
        try:
            # Stream length
            stream_len = await self._redis.xlen(self._stream_key)

            # Pending count
            pending_info = await self._redis.xpending(self._stream_key, self._group_name)
            pending_count = pending_info["pending"] if pending_info else 0

            # DLQ length
            dlq_len = await self._redis.xlen(self._dlq_key)

            return {
                "stream_name": self.stream_name,
                "consumer_name": self._consumer_name,
                "running": self._running,
                "stream_length": stream_len,
                "pending_count": pending_count,
                "dlq_length": dlq_len,
            }
        except Exception as e:
            return {
                "stream_name": self.stream_name,
                "consumer_name": self._consumer_name,
                "running": self._running,
                "error": str(e),
            }
