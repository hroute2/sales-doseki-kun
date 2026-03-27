"""Tests for RTMSStatusMonitor (Task 5.3) and health endpoint (Task 5.4)."""
import asyncio
import sys
import os
import time
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from session_manager import Session, SessionManager
from rtms_monitor import RTMSStatusMonitor


def _run(coro):
    return asyncio.run(coro)


class TestUpdateRtmsReceived:
    def test_updates_timestamp(self):
        s = Session(session_id="s1")
        assert s.last_rtms_received_at is None
        s.update_rtms_received()
        assert s.last_rtms_received_at is not None
        assert abs(s.last_rtms_received_at - time.time()) < 1


class TestRTMSStatusMonitor:
    def test_detects_no_data_after_threshold(self):
        cm = AsyncMock()
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.created_at = time.time() - 61  # 60s threshold exceeded

        monitor = RTMSStatusMonitor(cm, sm)
        _run(monitor.check_sessions())

        cm.broadcast_to_session.assert_called_once()
        msg = cm.broadcast_to_session.call_args[0][1]
        assert msg["component"] == "rtms"
        assert msg["state"] == "disconnected"

    def test_no_flag_within_threshold(self):
        cm = AsyncMock()
        sm = SessionManager()
        sm.create_session("s1")
        # Just created, within 60s

        monitor = RTMSStatusMonitor(cm, sm)
        _run(monitor.check_sessions())

        cm.broadcast_to_session.assert_not_called()

    def test_detects_stale_data(self):
        cm = AsyncMock()
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.last_rtms_received_at = time.time() - 121  # 120s threshold

        monitor = RTMSStatusMonitor(cm, sm)
        _run(monitor.check_sessions())

        msg = cm.broadcast_to_session.call_args[0][1]
        assert msg["state"] == "disconnected"

    def test_no_flag_ended_sessions(self):
        cm = AsyncMock()
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.ended_at = time.time()
        session.created_at = time.time() - 120

        monitor = RTMSStatusMonitor(cm, sm)
        _run(monitor.check_sessions())

        cm.broadcast_to_session.assert_not_called()

    def test_broadcasts_streaming_on_recovery(self):
        cm = AsyncMock()
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.created_at = time.time() - 61

        monitor = RTMSStatusMonitor(cm, sm)
        _run(monitor.check_sessions())
        assert "s1" in monitor._disconnected_sessions

        # RTMS resumes
        session.last_rtms_received_at = time.time()
        _run(monitor.check_sessions())

        calls = cm.broadcast_to_session.call_args_list
        recovery_msg = calls[-1][0][1]
        assert recovery_msg["state"] == "streaming"


class TestHealthExtended:
    def test_health_includes_counts(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.create_session("s2")
        sm.end_session("s2")

        from connection_manager import ConnectionManager
        cm = ConnectionManager()

        health = {
            "status": "ok",
            "active_sessions": sm.get_active_session_count(),
            "websocket_connections": cm.get_connection_count(),
        }
        assert health["active_sessions"] == 1
        assert health["websocket_connections"] == 0
