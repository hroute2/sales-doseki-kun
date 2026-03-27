"""AutoSuggestionTrigger: automatic AI suggestion generation.

Manages per-session trigger modes (manual / count / interval) and
triggers AI suggestion generation accordingly.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD = 3
RATE_LIMIT_SECONDS = 60
API_TIMEOUT_SECONDS = 30


class AutoSuggestionTrigger:
    def __init__(
        self,
        connection_manager: Any,
        session_manager: Any,
        suggestion_fn: Any = None,
    ) -> None:
        self._connection_manager = connection_manager
        self._session_manager = session_manager
        self._suggestion_fn = suggestion_fn
        # Per-session state
        self._counters: dict[str, int] = {}
        self._generating: dict[str, bool] = {}
        self._thresholds: dict[str, int] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        # Trigger modes: "manual" | "count" | "interval"
        self._modes: dict[str, str] = {}
        self._interval_tasks: dict[str, asyncio.Task] = {}
        # Rate limiting
        self._rate_limited_until: dict[str, float] = {}

    def set_threshold(self, session_id: str, threshold: int) -> None:
        self._thresholds[session_id] = max(1, min(10, threshold))

    def _get_threshold(self, session_id: str) -> int:
        return self._thresholds.get(session_id, DEFAULT_THRESHOLD)

    def get_mode(self, session_id: str) -> str:
        return self._modes.get(session_id, "count")

    def _is_rate_limited(self, session_id: str) -> bool:
        until = self._rate_limited_until.get(session_id, 0)
        if time.time() < until:
            return True
        if until > 0:
            self._rate_limited_until.pop(session_id, None)
        return False

    async def set_trigger_mode(
        self, session_id: str, mode: str, value: Any = None
    ) -> None:
        """Switch trigger mode for a session.

        mode: "manual" | "count" | "interval"
        value: threshold (int) for count mode, minutes (int) for interval mode
        """
        # Cancel existing interval task
        self._cancel_interval_task(session_id)

        if mode == "manual":
            self._modes[session_id] = "manual"
        elif mode == "count":
            self._modes[session_id] = "count"
            if value is not None:
                self.set_threshold(session_id, int(value))
        elif mode == "interval":
            self._modes[session_id] = "interval"
            minutes = int(value) if value else 5
            if minutes not in (1, 5, 10):
                minutes = 5
            task = asyncio.create_task(
                self._interval_loop(session_id, minutes)
            )
            self._interval_tasks[session_id] = task
        else:
            logger.warning("Unknown trigger mode: %s", mode)
            return

        logger.info(
            "Trigger mode changed: session=%s mode=%s value=%s",
            session_id,
            mode,
            value,
        )

    def _cancel_interval_task(self, session_id: str) -> None:
        task = self._interval_tasks.pop(session_id, None)
        if task and not task.done():
            task.cancel()

    async def _interval_loop(self, session_id: str, minutes: int) -> None:
        """Periodically trigger suggestions at the given interval."""
        interval = minutes * 60
        try:
            while True:
                await asyncio.sleep(interval)
                if not self._generating.get(session_id, False):
                    await self.trigger_suggestion(session_id)
        except asyncio.CancelledError:
            pass

    async def notify_turn(self, session_id: str, speaker: str) -> None:
        """Called when a new turn is added. Only counts customer turns in count mode."""
        if speaker != "customer":
            return

        mode = self.get_mode(session_id)
        if mode != "count":
            return

        count = self._counters.get(session_id, 0) + 1
        self._counters[session_id] = count

        threshold = self._get_threshold(session_id)
        if count >= threshold and not self._generating.get(session_id, False):
            task = asyncio.create_task(self.trigger_suggestion(session_id))
            self._tasks[session_id] = task

    async def trigger_suggestion(self, session_id: str) -> None:
        """Generate AI suggestion and broadcast via ConnectionManager."""
        if self._is_rate_limited(session_id):
            remaining = int(self._rate_limited_until[session_id] - time.time())
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "status",
                "component": "ai",
                "state": "rate_limited",
                "retry_after": max(remaining, 1),
            })
            return

        if self._generating.get(session_id, False):
            return

        self._generating[session_id] = True
        try:
            # Broadcast generating status
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "status",
                "component": "ai",
                "state": "generating",
            })

            # Get conversation and generate suggestion
            session = self._session_manager.get_or_create(session_id)
            conversation = session.format_conversation(n=14)
            latest_customer = next(
                (t.text for t in reversed(session.turns) if t.speaker == "customer"),
                "",
            )

            if self._suggestion_fn is not None:
                suggest = self._suggestion_fn
            else:
                from claude_client import get_suggestion as suggest

            # Call with timeout
            try:
                result = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(
                        None, suggest, conversation, latest_customer
                    ),
                    timeout=API_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                await self._connection_manager.broadcast_to_session(session_id, {
                    "type": "error",
                    "error_type": "timeout",
                    "message": "AI提案の生成がタイムアウトしました（30秒）",
                })
                return

            # Broadcast suggestion
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "suggestion",
                "data": result,
            })

            # Record in session history
            session.suggestion_history.append(result)

            # Reset counter
            self._counters[session_id] = 0

        except Exception as exc:
            await self._handle_api_error(session_id, exc)
        finally:
            self._generating[session_id] = False

    async def _handle_api_error(self, session_id: str, exc: Exception) -> None:
        """Handle Claude API errors including rate limits and server errors."""
        import anthropic

        if isinstance(exc, anthropic.RateLimitError):
            self._rate_limited_until[session_id] = time.time() + RATE_LIMIT_SECONDS
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "status",
                "component": "ai",
                "state": "rate_limited",
                "retry_after": RATE_LIMIT_SECONDS,
            })
            logger.warning("Rate limited for session=%s", session_id)
        elif isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500:
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "error",
                "error_type": "server_error",
                "message": f"AI APIサーバーエラー（{exc.status_code}）。次のトリガーで再試行します。",
            })
            logger.error("API server error for session=%s: %s", session_id, exc)
        else:
            await self._connection_manager.broadcast_to_session(session_id, {
                "type": "error",
                "error_type": "unknown",
                "message": "AI提案の生成中にエラーが発生しました",
            })
            logger.exception("Suggestion generation failed for session=%s", session_id)

    def cleanup_session(self, session_id: str) -> None:
        """Remove all state for a session."""
        self._counters.pop(session_id, None)
        self._generating.pop(session_id, None)
        self._thresholds.pop(session_id, None)
        self._modes.pop(session_id, None)
        self._rate_limited_until.pop(session_id, None)
        task = self._tasks.pop(session_id, None)
        if task and not task.done():
            task.cancel()
        self._cancel_interval_task(session_id)
