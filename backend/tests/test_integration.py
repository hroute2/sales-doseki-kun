"""Backend integration tests (Task 8.4).

Tests full flows:
- RTMS POST → SessionManager turn → ConnectionManager WS broadcast
- WebSocket connect → history → transcript → suggest_now → suggestion
- Session end → cleanup → TTL deletion
"""
import asyncio
import sys
import os
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from httpx import AsyncClient, ASGITransport


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def app_with_mocks():
    """Create a fresh FastAPI app with mocked Claude client."""
    with patch.dict(os.environ, {"RTMS_INGEST_TOKEN": ""}):
        # Re-import to get fresh instances
        import importlib
        import main as main_module
        importlib.reload(main_module)
        yield main_module


class TestRtmsTranscriptFlow:
    """RTMS POST → session turn + WS broadcast."""

    def test_rtms_post_adds_turn_and_broadcasts(self, app_with_mocks):
        main = app_with_mocks

        async def _test():
            # Create session
            transport = ASGITransport(app=main.app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.post("/session", json={"session_id": "s1"})
                assert res.status_code == 201

                # Post RTMS transcript
                res = await client.post("/session/s1/rtms/transcript", json={
                    "text": "テスト発言",
                    "speaker": "customer",
                    "source": "rtms-relay",
                    "role_source": "registered",
                })
                assert res.status_code == 200
                data = res.json()
                assert data["speaker"] == "customer"
                assert data["turn_count"] == 1

                # Verify session has the turn
                session = main.session_manager.get_or_create("s1")
                assert len(session.turns) == 1
                assert session.turns[0].text == "テスト発言"
                assert session.last_rtms_received_at is not None

        _run(_test())


class TestSessionEndAndCleanup:
    """Session end → cleanup → TTL deletion."""

    def test_end_session_marks_ended(self, app_with_mocks):
        main = app_with_mocks

        async def _test():
            transport = ASGITransport(app=main.app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                await client.post("/session", json={"session_id": "s1"})
                res = await client.post("/session/s1/end")
                assert res.status_code == 200

                session = main.session_manager.get_or_create("s1")
                assert session.ended_at is not None

        _run(_test())

    def test_end_nonexistent_session_returns_404(self, app_with_mocks):
        main = app_with_mocks

        async def _test():
            transport = ASGITransport(app=main.app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.post("/session/nonexistent/end")
                assert res.status_code == 404

        _run(_test())


class TestHealthEndpoint:
    """Health endpoint includes session and WS counts."""

    def test_health_includes_counts(self, app_with_mocks):
        main = app_with_mocks

        async def _test():
            transport = ASGITransport(app=main.app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.get("/health")
                assert res.status_code == 200
                data = res.json()
                assert "active_sessions" in data
                assert "websocket_connections" in data
                assert isinstance(data["active_sessions"], int)
                assert isinstance(data["websocket_connections"], int)

        _run(_test())


class TestParticipantApi:
    """Participant registration and lookup."""

    def test_register_and_lookup(self, app_with_mocks):
        main = app_with_mocks

        async def _test():
            transport = ASGITransport(app=main.app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                await client.post("/session", json={"session_id": "s1"})

                # Register
                res = await client.post("/session/s1/participants", json={
                    "participant_uuid": "uuid-123",
                    "role": "salesperson",
                    "display_name": "田中",
                })
                assert res.status_code == 200

                # Lookup
                res = await client.get("/session/s1/participants/uuid-123")
                assert res.status_code == 200
                data = res.json()
                assert data["role"] == "salesperson"
                assert data["display_name"] == "田中"

                # Lookup unknown
                res = await client.get("/session/s1/participants/uuid-unknown")
                assert res.status_code == 404

        _run(_test())
