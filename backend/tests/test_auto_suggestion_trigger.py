"""Tests for AutoSuggestionTrigger (Task 4.1)."""
import asyncio
import sys
import os
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auto_suggestion_trigger import AutoSuggestionTrigger


def _make_trigger(suggest_return=None):
    cm = AsyncMock()
    sm = MagicMock()
    session = MagicMock()
    session.turns = []
    session.suggestion_history = []
    session.format_conversation.return_value = "お客様：テスト"
    sm.get_or_create.return_value = session

    mock_suggest = MagicMock(return_value=suggest_return or {"suggestions": []})
    trigger = AutoSuggestionTrigger(cm, sm, suggestion_fn=mock_suggest)
    return trigger, cm, sm, session, mock_suggest


class TestCounterIncrement:
    def test_increments_for_customer(self):
        t, *_ = _make_trigger()
        asyncio.run(t.notify_turn("s1", "customer"))
        assert t._counters["s1"] == 1

    def test_no_increment_for_salesperson(self):
        t, *_ = _make_trigger()
        asyncio.run(t.notify_turn("s1", "salesperson"))
        assert t._counters.get("s1", 0) == 0

    def test_increments_across_turns(self):
        async def _test():
            t, *_ = _make_trigger()
            await t.notify_turn("s1", "customer")
            await t.notify_turn("s1", "customer")
            assert t._counters["s1"] == 2
        asyncio.run(_test())


class TestThresholdTrigger:
    def test_triggers_at_threshold(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            turn = MagicMock()
            turn.speaker = "customer"
            turn.text = "テスト"
            session.turns = [turn]

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)
            mock_suggest.assert_called_once()
        asyncio.run(_test())

    def test_counter_resets_after_generation(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            turn = MagicMock()
            turn.speaker = "customer"
            turn.text = "テスト"
            session.turns = [turn]

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)
            assert t._counters.get("s1", 0) == 0
        asyncio.run(_test())

    def test_custom_threshold(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            turn = MagicMock()
            turn.speaker = "customer"
            turn.text = "テスト"
            session.turns = [turn]
            t.set_threshold("s1", 5)

            for _ in range(4):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.1)
            mock_suggest.assert_not_called()

            await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)
            mock_suggest.assert_called_once()
        asyncio.run(_test())


class TestDoubleTriggerPrevention:
    def test_no_double_trigger_when_flag_set(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            session.turns = [MagicMock(speaker="customer", text="テスト")]
            t._generating["s1"] = True
            t._counters["s1"] = 0

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.1)
            mock_suggest.assert_not_called()
            assert t._counters["s1"] == 3
        asyncio.run(_test())


class TestBroadcasts:
    def test_broadcasts_generating_status(self):
        async def _test():
            t, cm, sm, session, _ = _make_trigger()
            session.turns = [MagicMock(speaker="customer", text="テスト")]

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)

            calls = cm.broadcast_to_session.call_args_list
            status_call = calls[0]
            assert status_call[0][1]["type"] == "status"
            assert status_call[0][1]["state"] == "generating"
        asyncio.run(_test())

    def test_broadcasts_suggestion(self):
        async def _test():
            result = {"suggestions": [{"type": "question"}]}
            t, cm, sm, session, _ = _make_trigger(suggest_return=result)
            session.turns = [MagicMock(speaker="customer", text="テスト")]

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)

            calls = cm.broadcast_to_session.call_args_list
            suggestion_call = calls[1]
            assert suggestion_call[0][1]["type"] == "suggestion"
        asyncio.run(_test())

    def test_records_in_history(self):
        async def _test():
            result = {"suggestions": [{"type": "question"}]}
            t, cm, sm, session, _ = _make_trigger(suggest_return=result)
            session.turns = [MagicMock(speaker="customer", text="テスト")]

            for _ in range(3):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)

            assert len(session.suggestion_history) == 1
            assert session.suggestion_history[0] == result
        asyncio.run(_test())


class TestCleanup:
    def test_cleanup_removes_state(self):
        t, *_ = _make_trigger()
        t._counters["s1"] = 5
        t._generating["s1"] = True
        t._thresholds["s1"] = 7
        t.cleanup_session("s1")
        assert "s1" not in t._counters
        assert "s1" not in t._generating
        assert "s1" not in t._thresholds

    def test_cleanup_nonexistent_is_safe(self):
        t, *_ = _make_trigger()
        t.cleanup_session("nope")
