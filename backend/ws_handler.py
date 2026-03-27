"""WebSocket handler helpers (Task 3.1).

Pure functions for WS endpoint logic, separated for testability.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from session_manager import SessionManager


def validate_session(session_manager: Any, session_id: str) -> bool:
    """Check if a session exists."""
    return session_manager.session_exists(session_id)


def get_history_limit() -> int:
    """Return the WS_HISTORY_LIMIT from env (default 50)."""
    return int(os.environ.get("WS_HISTORY_LIMIT", "50"))


def build_history_message(turns: list) -> dict:
    """Build a history message dict from a list of Turn objects."""
    return {
        "type": "history",
        "turns": [
            {
                "speaker": t.speaker,
                "text": t.text,
                "timestamp": t.timestamp,
            }
            for t in turns
        ],
    }
