"""Tests for participant API extensions (Task 5.1)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from session_manager import Session


class TestGetParticipant:
    def test_returns_data_for_registered(self):
        s = Session(session_id="s1")
        s.upsert_participant("uuid-1", "customer", "Taro")
        result = s.get_participant("uuid-1")
        assert result is not None
        assert result["role"] == "customer"
        assert result["display_name"] == "Taro"

    def test_returns_none_for_unregistered(self):
        s = Session(session_id="s1")
        assert s.get_participant("no-such") is None

    def test_upsert_overwrites_display_name(self):
        s = Session(session_id="s1")
        s.upsert_participant("uuid-1", "customer", "Old Name")
        s.upsert_participant("uuid-1", "customer", "New Name")
        assert s.get_participant("uuid-1")["display_name"] == "New Name"

    def test_upsert_overwrites_role(self):
        s = Session(session_id="s1")
        s.upsert_participant("uuid-1", "customer", "Taro")
        s.upsert_participant("uuid-1", "salesperson", "Taro")
        assert s.get_participant("uuid-1")["role"] == "salesperson"

    def test_resolve_speaker_stable_after_name_change(self):
        s = Session(session_id="s1")
        s.upsert_participant("uuid-1", "salesperson", "Original")
        assert s.resolve_speaker("uuid-1") == "salesperson"
        s.upsert_participant("uuid-1", "salesperson", "Changed Name")
        assert s.resolve_speaker("uuid-1") == "salesperson"

    def test_uuid_is_key_not_display_name(self):
        s = Session(session_id="s1")
        s.upsert_participant("uuid-1", "customer", "Same Name")
        s.upsert_participant("uuid-2", "salesperson", "Same Name")
        assert s.resolve_speaker("uuid-1") == "customer"
        assert s.resolve_speaker("uuid-2") == "salesperson"
