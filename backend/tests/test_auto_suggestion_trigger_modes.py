"""Tests for AutoSuggestionTrigger trigger modes and error handling (Tasks 4.2, 4.3, 8.2)."""
import asyncio
import time
import sys
import os
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auto_suggestion_trigger import AutoSuggestionTrigger


def _make_trigger(suggest_return=None, suggest_side_effect=None):
    cm = AsyncMock()
    sm = MagicMock()
    session = MagicMock()
    session.turns = [MagicMock(speaker="customer", text="テスト")]
    session.suggestion_history = []
    session.format_conversation.return_value = "お客様：テスト"
    sm.get_or_create.return_value = session

    mock_suggest = MagicMock(return_value=suggest_return or {"suggestions": []})
    if suggest_side_effect:
        mock_suggest.side_effect = suggest_side_effect
    trigger = AutoSuggestionTrigger(cm, sm, suggestion_fn=mock_suggest)
    return trigger, cm, sm, session, mock_suggest


class TestTriggerModes:
    def test_default_mode_is_count(self):
        t, *_ = _make_trigger()
        assert t.get_mode("s1") == "count"

    def test_set_manual_mode(self):
        asyncio.run(_make_trigger()[0].set_trigger_mode("s1", "manual"))
        # Need to create inside async
        async def _test():
            t, *_ = _make_trigger()
            await t.set_trigger_mode("s1", "manual")
            assert t.get_mode("s1") == "manual"
        asyncio.run(_test())

    def test_manual_mode_ignores_customer_turns(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            await t.set_trigger_mode("s1", "manual")
            for _ in range(5):
                await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.1)
            mock_suggest.assert_not_called()
        asyncio.run(_test())

    def test_count_mode_with_custom_threshold(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            await t.set_trigger_mode("s1", "count", 2)
            assert t._get_threshold("s1") == 2
            await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.05)
            mock_suggest.assert_not_called()
            await t.notify_turn("s1", "customer")
            await asyncio.sleep(0.2)
            mock_suggest.assert_called_once()
        asyncio.run(_test())

    def test_count_threshold_clamped_1_to_10(self):
        t, *_ = _make_trigger()
        t.set_threshold("s1", 0)
        assert t._get_threshold("s1") == 1
        t.set_threshold("s1", 15)
        assert t._get_threshold("s1") == 10

    def test_interval_mode_creates_task(self):
        async def _test():
            t, *_ = _make_trigger()
            await t.set_trigger_mode("s1", "interval", 5)
            assert t.get_mode("s1") == "interval"
            assert "s1" in t._interval_tasks
            t.cleanup_session("s1")
        asyncio.run(_test())

    def test_mode_switch_cancels_interval_task(self):
        async def _test():
            t, *_ = _make_trigger()
            await t.set_trigger_mode("s1", "interval", 1)
            task = t._interval_tasks.get("s1")
            assert task is not None
            await t.set_trigger_mode("s1", "manual")
            await asyncio.sleep(0)  # Let cancellation propagate
            assert task.cancelled() or task.done()
            assert "s1" not in t._interval_tasks
        asyncio.run(_test())

    def test_cleanup_cancels_interval_task(self):
        async def _test():
            t, *_ = _make_trigger()
            await t.set_trigger_mode("s1", "interval", 5)
            task = t._interval_tasks.get("s1")
            t.cleanup_session("s1")
            await asyncio.sleep(0)  # Let cancellation propagate
            assert task.cancelled() or task.done()
            assert "s1" not in t._interval_tasks
        asyncio.run(_test())


class TestRateLimiting:
    def test_rate_limited_skips_generation(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            t._rate_limited_until["s1"] = time.time() + 60
            await t.trigger_suggestion("s1")
            mock_suggest.assert_not_called()
            cm.broadcast_to_session.assert_called()
            call_msg = cm.broadcast_to_session.call_args[0][1]
            assert call_msg["state"] == "rate_limited"
        asyncio.run(_test())

    def test_rate_limit_expires(self):
        t, *_ = _make_trigger()
        t._rate_limited_until["s1"] = time.time() - 1
        assert t._is_rate_limited("s1") is False


class TestDoubleTriggerPrevention:
    def test_generating_flag_prevents_double_trigger(self):
        async def _test():
            t, cm, sm, session, mock_suggest = _make_trigger()
            t._generating["s1"] = True
            await t.trigger_suggestion("s1")
            mock_suggest.assert_not_called()
        asyncio.run(_test())


class TestCleanupCompleteness:
    def test_cleanup_removes_all_state(self):
        async def _test():
            t, *_ = _make_trigger()
            t._counters["s1"] = 5
            t._generating["s1"] = True
            t._thresholds["s1"] = 7
            t._modes["s1"] = "interval"
            t._rate_limited_until["s1"] = time.time() + 100
            await t.set_trigger_mode("s1", "interval", 5)

            t.cleanup_session("s1")

            assert "s1" not in t._counters
            assert "s1" not in t._generating
            assert "s1" not in t._thresholds
            assert "s1" not in t._modes
            assert "s1" not in t._rate_limited_until
            assert "s1" not in t._interval_tasks
        asyncio.run(_test())
