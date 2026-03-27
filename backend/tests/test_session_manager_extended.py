"""Extended tests for SessionManager (Task 8.3).

Covers:
- create_session idempotency
- end_session sets ended_at, cleanup_expired uses ended_at basis
- Active sessions not deleted by TTL
- last_rtms_received_at update and read
"""
import time
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from session_manager import Session, SessionManager


class TestCreateSessionIdempotency:
    def test_create_new_returns_true(self):
        sm = SessionManager()
        assert sm.create_session("s1") is True

    def test_create_existing_returns_false(self):
        sm = SessionManager()
        sm.create_session("s1")
        assert sm.create_session("s1") is False

    def test_create_preserves_turns(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.get_or_create("s1").add_turn("customer", "hello")
        sm.create_session("s1")
        assert len(sm.get_or_create("s1").turns) == 1


class TestEndSessionWithCleanup:
    def test_end_session_sets_ended_at(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.end_session("s1")
        assert sm.get_or_create("s1").ended_at is not None

    def test_end_session_calls_on_cleanup(self):
        sm = SessionManager()
        sm.create_session("s1")
        callback = MagicMock()
        sm.end_session("s1", on_cleanup=callback)
        callback.assert_called_once_with("s1")


class TestCleanupExpired:
    def test_active_session_not_deleted(self):
        sm = SessionManager()
        sm.create_session("s1")
        os.environ["SESSION_TTL_MINUTES"] = "0"
        deleted = sm.cleanup_expired()
        assert "s1" not in deleted
        assert sm.session_exists("s1")
        os.environ.pop("SESSION_TTL_MINUTES", None)

    def test_ended_session_deleted_after_ttl(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.ended_at = time.time() - 3600  # 1 hour ago
        os.environ["SESSION_TTL_MINUTES"] = "30"
        deleted = sm.cleanup_expired()
        assert "s1" in deleted
        assert not sm.session_exists("s1")
        os.environ.pop("SESSION_TTL_MINUTES", None)

    def test_recently_ended_session_not_deleted(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.ended_at = time.time()  # Just now
        os.environ["SESSION_TTL_MINUTES"] = "30"
        deleted = sm.cleanup_expired()
        assert "s1" not in deleted
        os.environ.pop("SESSION_TTL_MINUTES", None)

    def test_cleanup_calls_on_cleanup_callback(self):
        sm = SessionManager()
        sm.create_session("s1")
        session = sm.get_or_create("s1")
        session.ended_at = time.time() - 3600
        os.environ["SESSION_TTL_MINUTES"] = "30"
        callback = MagicMock()
        sm.cleanup_expired(on_cleanup=callback)
        callback.assert_called_once_with("s1")
        os.environ.pop("SESSION_TTL_MINUTES", None)


class TestRtmsReceivedAt:
    def test_update_sets_timestamp(self):
        session = Session(session_id="s1")
        assert session.last_rtms_received_at is None
        session.update_rtms_received()
        assert session.last_rtms_received_at is not None
        assert abs(session.last_rtms_received_at - time.time()) < 1

    def test_update_overwrites_previous(self):
        session = Session(session_id="s1")
        session.last_rtms_received_at = 100.0
        session.update_rtms_received()
        assert session.last_rtms_received_at > 100.0
