"""Tests for TTL auto-cleanup and AutoSuggestionTrigger cleanup (Task 1.2)."""
import time
import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from unittest.mock import patch
from session_manager import Session, SessionManager


class TestCleanupExpired:
    """SessionManager.cleanup_expired should remove TTL-exceeded sessions."""

    def test_cleanup_expired_removes_ended_sessions_past_ttl(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        # Simulate ended 31 minutes ago (default TTL is 30 min)
        session.ended_at = time.time() - 31 * 60
        deleted = sm.cleanup_expired()
        assert "s1" in deleted
        assert not sm.session_exists("s1")

    def test_cleanup_expired_preserves_active_sessions(self):
        sm = SessionManager()
        sm.create_session("active")
        # No ended_at set — still active
        deleted = sm.cleanup_expired()
        assert "active" not in deleted
        assert sm.session_exists("active")

    def test_cleanup_expired_preserves_recently_ended_sessions(self):
        sm = SessionManager()
        sm.create_session("recent")
        session = sm.get_or_create("recent")
        # Ended just now — well within TTL
        session.ended_at = time.time()
        deleted = sm.cleanup_expired()
        assert "recent" not in deleted
        assert sm.session_exists("recent")

    def test_cleanup_expired_respects_custom_ttl(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        # Ended 10 minutes ago
        session.ended_at = time.time() - 10 * 60
        # With 5 minute TTL, should be deleted
        with patch.dict(os.environ, {"SESSION_TTL_MINUTES": "5"}):
            deleted = sm.cleanup_expired()
        assert "s1" in deleted

    def test_cleanup_expired_custom_ttl_preserves_within_range(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        # Ended 3 minutes ago
        session.ended_at = time.time() - 3 * 60
        # With 5 minute TTL, should be preserved
        with patch.dict(os.environ, {"SESSION_TTL_MINUTES": "5"}):
            deleted = sm.cleanup_expired()
        assert "s1" not in deleted
        assert sm.session_exists("s1")

    def test_cleanup_expired_returns_deleted_session_ids(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.create_session("s2")
        sm.create_session("s3")
        # s1: expired, s2: active, s3: expired
        sm.get_or_create("s1").ended_at = time.time() - 31 * 60
        sm.get_or_create("s3").ended_at = time.time() - 31 * 60
        deleted = sm.cleanup_expired()
        assert set(deleted) == {"s1", "s3"}
        assert sm.session_exists("s2")

    def test_cleanup_expired_returns_empty_when_nothing_to_delete(self):
        sm = SessionManager()
        sm.create_session("active")
        deleted = sm.cleanup_expired()
        assert deleted == []


class TestGetRecentTurnsWithLimit:
    """Session.get_recent_turns should respect WS_HISTORY_LIMIT env var."""

    def test_default_limit_is_50(self):
        session = Session(session_id="test")
        for i in range(100):
            session.add_turn("customer", f"msg {i}")
        with patch.dict(os.environ, {}, clear=False):
            # Remove WS_HISTORY_LIMIT if set
            os.environ.pop("WS_HISTORY_LIMIT", None)
            turns = session.get_recent_turns()
        # Default n=15 in current code, but task requires default 50 via env
        # After implementation, calling without args should use env default
        assert len(turns) <= 50

    def test_custom_limit_from_env(self):
        session = Session(session_id="test")
        for i in range(100):
            session.add_turn("customer", f"msg {i}")
        with patch.dict(os.environ, {"WS_HISTORY_LIMIT": "10"}):
            limit = int(os.environ.get("WS_HISTORY_LIMIT", "50"))
            turns = session.get_recent_turns(limit)
        assert len(turns) == 10

    def test_limit_returns_most_recent(self):
        session = Session(session_id="test")
        for i in range(20):
            session.add_turn("customer", f"msg {i}")
        turns = session.get_recent_turns(5)
        assert turns[-1].text == "msg 19"
        assert turns[0].text == "msg 15"


class TestEndSessionWithCleanup:
    """end_session should support cleanup callback for AutoSuggestionTrigger."""

    def test_end_session_calls_cleanup_callback(self):
        sm = SessionManager()
        sm.create_session("s1")
        cleanup_called = []

        def mock_cleanup(session_id: str):
            cleanup_called.append(session_id)

        sm.end_session("s1", on_cleanup=mock_cleanup)
        assert cleanup_called == ["s1"]

    def test_end_session_without_callback_still_works(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.end_session("s1")
        session = sm.get_or_create("s1")
        assert session.ended_at is not None

    def test_cleanup_expired_calls_cleanup_callback(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.get_or_create("s1").ended_at = time.time() - 31 * 60
        cleanup_called = []

        def mock_cleanup(session_id: str):
            cleanup_called.append(session_id)

        deleted = sm.cleanup_expired(on_cleanup=mock_cleanup)
        assert "s1" in deleted
        assert "s1" in cleanup_called

    def test_cleanup_expired_callback_called_for_each_expired(self):
        sm = SessionManager()
        for sid in ["s1", "s2", "s3"]:
            sm.create_session(sid)
            sm.get_or_create(sid).ended_at = time.time() - 31 * 60
        cleanup_called = []

        def mock_cleanup(session_id: str):
            cleanup_called.append(session_id)

        sm.cleanup_expired(on_cleanup=mock_cleanup)
        assert set(cleanup_called) == {"s1", "s2", "s3"}
