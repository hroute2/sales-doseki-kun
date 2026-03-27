"""Tests for SessionManager session lifecycle (Task 1.1)."""
import time
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from session_manager import Session, SessionManager


class TestSessionNewFields:
    """Session dataclass should have new fields for lifecycle management."""

    def test_session_has_ended_at_field_default_none(self):
        session = Session(session_id="test-1")
        assert session.ended_at is None

    def test_session_has_last_rtms_received_at_field_default_none(self):
        session = Session(session_id="test-1")
        assert session.last_rtms_received_at is None

    def test_session_has_suggestion_history_field_default_empty(self):
        session = Session(session_id="test-1")
        assert session.suggestion_history == []


class TestCreateSession:
    """SessionManager.create_session should be idempotent."""

    def test_create_session_returns_true_for_new_session(self):
        sm = SessionManager()
        result = sm.create_session("zoom-abc123")
        assert result is True

    def test_create_session_returns_false_for_existing_session(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        result = sm.create_session("zoom-abc123")
        assert result is False

    def test_create_session_initializes_session_object(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        session = sm.get_or_create("zoom-abc123")
        assert session.session_id == "zoom-abc123"
        assert session.ended_at is None
        assert session.turns == []
        assert session.suggestion_history == []

    def test_create_session_preserves_existing_data(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        session = sm.get_or_create("zoom-abc123")
        session.add_turn("customer", "hello")
        # Second create should not reset data
        sm.create_session("zoom-abc123")
        session2 = sm.get_or_create("zoom-abc123")
        assert len(session2.turns) == 1


class TestSessionExists:
    """SessionManager.session_exists should check session existence."""

    def test_session_exists_returns_false_for_unknown(self):
        sm = SessionManager()
        assert sm.session_exists("unknown") is False

    def test_session_exists_returns_true_for_created_session(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        assert sm.session_exists("zoom-abc123") is True


class TestEndSession:
    """SessionManager.end_session should mark session as ended without deleting."""

    def test_end_session_sets_ended_at(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        before = time.time()
        sm.end_session("zoom-abc123")
        after = time.time()
        session = sm.get_or_create("zoom-abc123")
        assert session.ended_at is not None
        assert before <= session.ended_at <= after

    def test_end_session_preserves_session_data(self):
        sm = SessionManager()
        sm.create_session("zoom-abc123")
        session = sm.get_or_create("zoom-abc123")
        session.add_turn("customer", "hello")
        sm.end_session("zoom-abc123")
        # Session should still exist with data
        session2 = sm.get_or_create("zoom-abc123")
        assert len(session2.turns) == 1

    def test_end_session_nonexistent_is_noop(self):
        sm = SessionManager()
        # Should not raise
        sm.end_session("nonexistent")


class TestGetActiveSessions:
    """SessionManager should provide active session count."""

    def test_active_session_count(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.create_session("s2")
        sm.create_session("s3")
        sm.end_session("s2")
        active = sm.get_active_session_count()
        assert active == 2

    def test_active_sessions_excludes_ended(self):
        sm = SessionManager()
        sm.create_session("s1")
        sm.end_session("s1")
        assert sm.get_active_session_count() == 0
