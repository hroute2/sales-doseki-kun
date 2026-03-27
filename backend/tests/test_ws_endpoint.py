"""Tests for WebSocket handler logic (Task 3.1)."""
import asyncio
import os
import sys
from unittest.mock import MagicMock, AsyncMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ws_handler import validate_session, build_history_message, get_history_limit


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class TestValidateSession:
    def test_returns_true_for_existing(self):
        sm = MagicMock()
        sm.session_exists.return_value = True
        assert validate_session(sm, "s1") is True

    def test_returns_false_for_missing(self):
        sm = MagicMock()
        sm.session_exists.return_value = False
        assert validate_session(sm, "nope") is False


class TestGetHistoryLimit:
    def test_default_50(self):
        os.environ.pop("WS_HISTORY_LIMIT", None)
        assert get_history_limit() == 50

    def test_custom_value(self, monkeypatch):
        monkeypatch.setenv("WS_HISTORY_LIMIT", "25")
        assert get_history_limit() == 25


class TestBuildHistoryMessage:
    def test_empty_turns(self):
        msg = build_history_message([])
        assert msg == {"type": "history", "turns": []}

    def test_converts_turns(self):
        turn = MagicMock()
        turn.speaker = "customer"
        turn.text = "hello"
        turn.timestamp = 1234567890.0
        msg = build_history_message([turn])
        assert msg["type"] == "history"
        assert len(msg["turns"]) == 1
        assert msg["turns"][0] == {
            "speaker": "customer",
            "text": "hello",
            "timestamp": 1234567890.0,
        }

    def test_multiple_turns(self):
        turns = []
        for i in range(3):
            t = MagicMock()
            t.speaker = "customer" if i % 2 == 0 else "salesperson"
            t.text = f"msg-{i}"
            t.timestamp = float(i)
            turns.append(t)
        msg = build_history_message(turns)
        assert len(msg["turns"]) == 3
