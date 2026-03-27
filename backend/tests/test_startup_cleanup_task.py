"""Tests for startup cleanup task integration (Task 1.2)."""
import sys
import os
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from unittest.mock import patch
from session_manager import SessionManager


class TestCleanupExpiredIntegration:
    """Integration tests for cleanup_expired with on_cleanup callback."""

    def test_cleanup_expired_with_callback_removes_and_notifies(self):
        sm = SessionManager()
        sm.create_session("old-session")
        sm.get_or_create("old-session").ended_at = time.time() - 31 * 60
        notified = []
        deleted = sm.cleanup_expired(on_cleanup=lambda sid: notified.append(sid))
        assert "old-session" in deleted
        assert "old-session" in notified
        assert not sm.session_exists("old-session")

    def test_cleanup_preserves_active_and_recent_ended(self):
        sm = SessionManager()
        sm.create_session("active")
        sm.create_session("recent-ended")
        sm.create_session("old-ended")
        sm.get_or_create("recent-ended").ended_at = time.time() - 5 * 60
        sm.get_or_create("old-ended").ended_at = time.time() - 31 * 60
        deleted = sm.cleanup_expired()
        assert deleted == ["old-ended"]
        assert sm.session_exists("active")
        assert sm.session_exists("recent-ended")

    def test_end_session_with_callback_and_subsequent_cleanup(self):
        """Simulates full lifecycle: end_session with cleanup, then TTL cleanup."""
        sm = SessionManager()
        sm.create_session("s1")
        sm.get_or_create("s1").add_turn("customer", "hello")

        end_cleanups = []
        sm.end_session("s1", on_cleanup=lambda sid: end_cleanups.append(sid))
        assert end_cleanups == ["s1"]
        assert sm.session_exists("s1")  # Still preserved

        # Simulate TTL expiry
        sm.get_or_create("s1").ended_at = time.time() - 31 * 60
        ttl_cleanups = []
        deleted = sm.cleanup_expired(on_cleanup=lambda sid: ttl_cleanups.append(sid))
        assert "s1" in deleted
        assert "s1" in ttl_cleanups
        assert not sm.session_exists("s1")
