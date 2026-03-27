"""RTMSStatusMonitor: detect RTMS disconnection and notify via WebSocket.

Monitors active sessions for RTMS data reception. If no data is received
within thresholds, broadcasts a disconnected status message.
"""
from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

# Seconds after session creation with no RTMS data to flag as disconnected
NO_DATA_THRESHOLD = 60
# Seconds since last RTMS data to flag as stale/disconnected
STALE_THRESHOLD = 120

GUIDANCE_TEXT = "RTMSが開始されていません。Webhook URLとZoomアプリ設定を確認してください"


class RTMSStatusMonitor:
    def __init__(self, connection_manager: Any, session_manager: Any) -> None:
        self._connection_manager = connection_manager
        self._session_manager = session_manager
        self._disconnected_sessions: set[str] = set()

    async def check_sessions(self) -> None:
        """Check all active sessions for RTMS connectivity."""
        now = time.time()
        sessions = self._session_manager._sessions

        for sid, session in list(sessions.items()):
            if session.ended_at is not None:
                continue

            is_disconnected = False
            if session.last_rtms_received_at is None:
                # Never received RTMS data
                if (now - session.created_at) > NO_DATA_THRESHOLD:
                    is_disconnected = True
            else:
                # Had data but it's stale
                if (now - session.last_rtms_received_at) > STALE_THRESHOLD:
                    is_disconnected = True

            if is_disconnected and sid not in self._disconnected_sessions:
                self._disconnected_sessions.add(sid)
                await self._connection_manager.broadcast_to_session(sid, {
                    "type": "status",
                    "component": "rtms",
                    "state": "disconnected",
                    "message": GUIDANCE_TEXT,
                })
            elif not is_disconnected and sid in self._disconnected_sessions:
                self._disconnected_sessions.discard(sid)
                await self._connection_manager.broadcast_to_session(sid, {
                    "type": "status",
                    "component": "rtms",
                    "state": "streaming",
                })

    def cleanup_session(self, session_id: str) -> None:
        self._disconnected_sessions.discard(session_id)
