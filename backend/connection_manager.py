"""ConnectionManager: session-based WebSocket connection management and broadcast.

Manages WebSocket connections grouped by session_id. Provides broadcast
to all clients within a session, auto-disconnect of failed clients, and
ensures common fields (type, timestamp) on all outgoing messages.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from fastapi import WebSocket

logger = logging.getLogger(__name__)

MAX_CONNECTIONS_PER_SESSION = 10


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: dict[str, set[Any]] = {}

    async def connect(self, session_id: str, websocket: Any) -> bool:
        """Add a WebSocket connection to a session.

        Returns True on success. Returns False if the session has reached
        the maximum number of simultaneous connections (10).
        """
        conns = self._connections.setdefault(session_id, set())
        if len(conns) >= MAX_CONNECTIONS_PER_SESSION:
            return False
        conns.add(websocket)
        logger.info(
            "WS connected: session=%s connections=%d", session_id, len(conns)
        )
        return True

    def disconnect(self, session_id: str, websocket: Any) -> None:
        """Remove a WebSocket connection from a session."""
        conns = self._connections.get(session_id)
        if conns is None:
            return
        conns.discard(websocket)
        if not conns:
            del self._connections[session_id]

    @staticmethod
    def _sanitize_value(value: Any) -> Any:
        """Recursively strip email addresses from string values."""
        import re
        email_re = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
        if isinstance(value, str):
            return email_re.sub("[REDACTED]", value)
        if isinstance(value, dict):
            return {k: ConnectionManager._sanitize_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [ConnectionManager._sanitize_value(item) for item in value]
        return value

    @staticmethod
    def _sanitize_message(message: dict) -> dict:
        """Strip PII (email addresses) from a message dict."""
        return ConnectionManager._sanitize_value(message)

    async def broadcast_to_session(self, session_id: str, message: dict) -> None:
        """Send a JSON message to all WebSocket clients in a session.

        Iterates over a copy of the connection set to avoid mutation during
        iteration. Clients that fail to receive are automatically disconnected.
        Ensures that `timestamp` (ISO 8601) is present in the message.
        Strips email addresses from message payloads (PII filtering).
        """
        conns = self._connections.get(session_id)
        if not conns:
            return

        # Ensure common fields
        if "timestamp" not in message:
            message["timestamp"] = datetime.now(timezone.utc).isoformat()

        # PII filtering
        message = self._sanitize_message(message)

        # Iterate over a copy to allow safe removal
        failed: list[Any] = []
        for ws in list(conns):
            try:
                await ws.send_json(message)
            except Exception:
                logger.warning(
                    "WS send failed: session=%s, auto-disconnecting client",
                    session_id,
                )
                failed.append(ws)

        for ws in failed:
            conns.discard(ws)
        if not conns:
            del self._connections[session_id]

    def get_connection_count(self, session_id: Optional[str] = None) -> int:
        """Return the number of active WebSocket connections.

        If session_id is given, return the count for that session only.
        Otherwise, return the total across all sessions.
        """
        if session_id is not None:
            conns = self._connections.get(session_id)
            return len(conns) if conns else 0
        return sum(len(conns) for conns in self._connections.values())
