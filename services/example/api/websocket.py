"""
The example service's WebSocket routes: an echo with a heartbeat, and a broadcast channel.

Connections are kept in this process's memory only.
"""

import asyncio
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.core.logging import logger
from app.http.dependencies import API_PREFIX
from app.http.routing import api_router


class WSMessageType:
    """WebSocket message types"""

    PING = "ping"
    PONG = "pong"
    MESSAGE = "message"
    WELCOME = "welcome"
    ECHO = "echo"
    BROADCAST = "broadcast"
    ERROR = "error"


class ConnectionManager:
    """WebSocket connection manager"""

    def __init__(self) -> None:
        self.active_connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.add(websocket)
        logger.info(f"WebSocket client connected, active connections: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket) -> None:
        self.active_connections.discard(websocket)
        logger.info(f"WebSocket client disconnected, active connections: {len(self.active_connections)}")

    async def send_personal_message(self, message: dict[str, Any], websocket: WebSocket) -> None:
        await websocket.send_json(message)

    async def broadcast(self, message: dict[str, Any]) -> None:
        disconnected: set[WebSocket] = set()
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                disconnected.add(connection)
        self.active_connections -= disconnected


manager = ConnectionManager()

# Under the service's own prefix, without the HTTP rate limit (a WebSocket has no request to count).
router = api_router(prefix=f"{API_PREFIX}/example", tags=["WebSocket"])


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Basic WebSocket endpoint."""
    await manager.connect(websocket)

    try:
        await manager.send_personal_message(
            {
                "type": WSMessageType.WELCOME,
                "message": "Welcome to the WebSocket service!",
                "connectionCount": len(manager.active_connections),
            },
            websocket,
        )

        while True:
            try:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=60.0)

                msg_type = message.get("type")

                if msg_type == WSMessageType.PING:
                    await manager.send_personal_message({"type": WSMessageType.PONG}, websocket)

                elif msg_type == WSMessageType.MESSAGE:
                    content = message.get("content", "")
                    await manager.send_personal_message({"type": WSMessageType.ECHO, "content": content}, websocket)

                else:
                    await manager.send_personal_message(
                        {
                            "type": WSMessageType.ERROR,
                            "message": f"Unknown message type: {msg_type}",
                        },
                        websocket,
                    )

            except TimeoutError:
                await manager.send_personal_message({"type": WSMessageType.PING}, websocket)

    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        manager.disconnect(websocket)
        logger.error(f"WebSocket error: {e}")


@router.websocket("/ws/broadcast")
async def websocket_broadcast_endpoint(websocket: WebSocket) -> None:
    """Broadcast WebSocket endpoint."""
    await manager.connect(websocket)

    try:
        await manager.send_personal_message(
            {
                "type": WSMessageType.WELCOME,
                "message": "Connected to the broadcast channel",
                "connectionCount": len(manager.active_connections),
            },
            websocket,
        )

        await manager.broadcast(
            {
                "type": WSMessageType.BROADCAST,
                "content": f"A new user joined, currently online: {len(manager.active_connections)}",
            }
        )

        while True:
            try:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=60.0)

                msg_type = message.get("type")

                if msg_type == WSMessageType.PING:
                    await manager.send_personal_message({"type": WSMessageType.PONG}, websocket)

                elif msg_type == WSMessageType.MESSAGE:
                    content = message.get("content", "")
                    await manager.broadcast({"type": WSMessageType.BROADCAST, "content": content})

            except TimeoutError:
                await manager.send_personal_message({"type": WSMessageType.PING}, websocket)

    except WebSocketDisconnect:
        manager.disconnect(websocket)
        await manager.broadcast(
            {
                "type": WSMessageType.BROADCAST,
                "content": f"A user left, currently online: {len(manager.active_connections)}",
            }
        )
    except Exception as e:
        manager.disconnect(websocket)
        logger.error(f"WebSocket broadcast endpoint error: {e}")
