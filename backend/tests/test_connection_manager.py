"""Tests for ConnectionManager (Task 2.1).

Covers:
- Session-based WebSocket connection grouping
- Broadcast to all clients in a session
- Copy-iteration on broadcast with auto-disconnect of failed clients
- Common fields (type, timestamp ISO 8601) in messages
- Connection count methods (per session and total)
"""
import asyncio
import sys
import os
from datetime import datetime
from unittest.mock import AsyncMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from connection_manager import ConnectionManager


def _run(coro):
    """Run an async coroutine synchronously."""
    return asyncio.run(coro)


def _make_ws(*, send_ok: bool = True) -> AsyncMock:
    """Create a mock WebSocket. If send_ok=False, send_json raises."""
    ws = AsyncMock()
    if not send_ok:
        ws.send_json.side_effect = Exception("send failed")
    return ws


# ---------------------------------------------------------------------------
# Connection grouping
# ---------------------------------------------------------------------------
class TestConnectionGrouping:
    def test_connect_adds_to_session(self):
        cm = ConnectionManager()
        ws = _make_ws()
        result = _run(cm.connect("s1", ws))
        assert result is True
        assert cm.get_connection_count("s1") == 1

    def test_connect_multiple_sessions(self):
        cm = ConnectionManager()
        ws1, ws2 = _make_ws(), _make_ws()
        _run(cm.connect("s1", ws1))
        _run(cm.connect("s2", ws2))
        assert cm.get_connection_count("s1") == 1
        assert cm.get_connection_count("s2") == 1
        assert cm.get_connection_count() == 2

    def test_connect_multiple_clients_same_session(self):
        cm = ConnectionManager()
        ws1, ws2, ws3 = _make_ws(), _make_ws(), _make_ws()
        _run(cm.connect("s1", ws1))
        _run(cm.connect("s1", ws2))
        _run(cm.connect("s1", ws3))
        assert cm.get_connection_count("s1") == 3

    def test_disconnect_removes_from_session(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))
        cm.disconnect("s1", ws)
        assert cm.get_connection_count("s1") == 0

    def test_disconnect_nonexistent_is_safe(self):
        cm = ConnectionManager()
        ws = _make_ws()
        # Should not raise
        cm.disconnect("s1", ws)
        cm.disconnect("nonexistent", ws)


# ---------------------------------------------------------------------------
# Broadcast
# ---------------------------------------------------------------------------
class TestBroadcast:
    def test_broadcast_sends_to_all_clients_in_session(self):
        cm = ConnectionManager()
        ws1, ws2 = _make_ws(), _make_ws()
        _run(cm.connect("s1", ws1))
        _run(cm.connect("s1", ws2))

        _run(cm.broadcast_to_session("s1", {"type": "transcript", "text": "hello"}))

        ws1.send_json.assert_called_once()
        ws2.send_json.assert_called_once()

    def test_broadcast_does_not_send_to_other_sessions(self):
        cm = ConnectionManager()
        ws1, ws2 = _make_ws(), _make_ws()
        _run(cm.connect("s1", ws1))
        _run(cm.connect("s2", ws2))

        _run(cm.broadcast_to_session("s1", {"type": "transcript", "text": "hello"}))

        ws1.send_json.assert_called_once()
        ws2.send_json.assert_not_called()

    def test_broadcast_to_empty_session_is_safe(self):
        cm = ConnectionManager()
        # Should not raise
        _run(cm.broadcast_to_session("nonexistent", {"type": "status"}))

    def test_broadcast_auto_disconnects_failed_client(self):
        cm = ConnectionManager()
        ws_ok = _make_ws(send_ok=True)
        ws_fail = _make_ws(send_ok=False)
        _run(cm.connect("s1", ws_ok))
        _run(cm.connect("s1", ws_fail))
        assert cm.get_connection_count("s1") == 2

        _run(cm.broadcast_to_session("s1", {"type": "transcript", "text": "hello"}))

        # Failed client should be auto-disconnected
        assert cm.get_connection_count("s1") == 1
        # Successful client should still be connected
        ws_ok.send_json.assert_called_once()


# ---------------------------------------------------------------------------
# Common fields (type, timestamp)
# ---------------------------------------------------------------------------
class TestCommonFields:
    def test_broadcast_adds_timestamp_if_missing(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))

        _run(cm.broadcast_to_session("s1", {"type": "transcript", "text": "hello"}))

        sent = ws.send_json.call_args[0][0]
        assert "timestamp" in sent
        # Validate ISO 8601 format
        datetime.fromisoformat(sent["timestamp"])

    def test_broadcast_preserves_existing_timestamp(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))

        ts = "2026-03-26T12:00:00+00:00"
        _run(cm.broadcast_to_session("s1", {"type": "transcript", "timestamp": ts}))

        sent = ws.send_json.call_args[0][0]
        assert sent["timestamp"] == ts

    def test_broadcast_preserves_type_field(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))

        _run(cm.broadcast_to_session("s1", {"type": "suggestion", "data": {}}))

        sent = ws.send_json.call_args[0][0]
        assert sent["type"] == "suggestion"


# ---------------------------------------------------------------------------
# Connection count
# ---------------------------------------------------------------------------
class TestConnectionCount:
    def test_count_no_sessions(self):
        cm = ConnectionManager()
        assert cm.get_connection_count() == 0
        assert cm.get_connection_count("nonexistent") == 0

    def test_count_total_across_sessions(self):
        cm = ConnectionManager()
        for i in range(3):
            ws = _make_ws()
            _run(cm.connect(f"s{i}", ws))
        assert cm.get_connection_count() == 3

    def test_count_after_disconnect(self):
        cm = ConnectionManager()
        ws1, ws2 = _make_ws(), _make_ws()
        _run(cm.connect("s1", ws1))
        _run(cm.connect("s1", ws2))
        cm.disconnect("s1", ws1)
        assert cm.get_connection_count("s1") == 1
        assert cm.get_connection_count() == 1
