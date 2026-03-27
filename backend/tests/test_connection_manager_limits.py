"""Tests for ConnectionManager limits and PII filtering (Task 2.2)."""
import asyncio
import sys
import os
from unittest.mock import AsyncMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from connection_manager import ConnectionManager


def _run(coro):
    return asyncio.run(coro)


def _make_ws(*, send_ok=True):
    ws = AsyncMock()
    if not send_ok:
        ws.send_json.side_effect = Exception("send failed")
    return ws


class TestConnectionLimit:
    def test_rejects_11th_connection(self):
        cm = ConnectionManager()
        for i in range(10):
            assert _run(cm.connect("s1", _make_ws())) is True
        assert cm.get_connection_count("s1") == 10
        assert _run(cm.connect("s1", _make_ws())) is False
        assert cm.get_connection_count("s1") == 10

    def test_accept_after_disconnect(self):
        cm = ConnectionManager()
        ws_list = []
        for _ in range(10):
            ws = _make_ws()
            ws_list.append(ws)
            _run(cm.connect("s1", ws))
        cm.disconnect("s1", ws_list[0])
        assert _run(cm.connect("s1", _make_ws())) is True

    def test_limit_per_session_not_global(self):
        cm = ConnectionManager()
        for _ in range(10):
            _run(cm.connect("s1", _make_ws()))
        assert _run(cm.connect("s2", _make_ws())) is True


class TestPIIFiltering:
    def test_strips_email_from_top_level(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))
        _run(cm.broadcast_to_session("s1", {
            "type": "transcript",
            "speaker": "user@example.com",
        }))
        sent = ws.send_json.call_args[0][0]
        assert "@" not in sent["speaker"]
        assert "[REDACTED]" in sent["speaker"]

    def test_strips_email_from_nested(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))
        _run(cm.broadcast_to_session("s1", {
            "type": "transcript",
            "data": {"email": "test@foo.com", "name": "Taro"},
        }))
        sent = ws.send_json.call_args[0][0]
        assert "@" not in sent["data"]["email"]
        assert sent["data"]["name"] == "Taro"

    def test_strips_email_from_list(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))
        _run(cm.broadcast_to_session("s1", {
            "type": "transcript",
            "items": ["hello", "a@b.com world"],
        }))
        sent = ws.send_json.call_args[0][0]
        assert "@" not in sent["items"][1]

    def test_preserves_non_email_strings(self):
        cm = ConnectionManager()
        ws = _make_ws()
        _run(cm.connect("s1", ws))
        _run(cm.broadcast_to_session("s1", {
            "type": "transcript",
            "display_name": "田中太郎",
            "participant_uuid": "abc-123",
        }))
        sent = ws.send_json.call_args[0][0]
        assert sent["display_name"] == "田中太郎"
        assert sent["participant_uuid"] == "abc-123"
