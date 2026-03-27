"""Tests for session lifecycle HTTP endpoints (Task 1.1)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from httpx import AsyncClient, ASGITransport
from main import app
from session_manager import session_manager


@pytest.fixture(autouse=True)
def reset_session_manager():
    """Reset session manager state between tests."""
    session_manager._sessions.clear()
    yield
    session_manager._sessions.clear()


@pytest.mark.anyio
async def test_create_session_new():
    """POST /session should create a new session and return 201."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/session", json={"session_id": "zoom-abc123"})
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "created"
    assert data["session_id"] == "zoom-abc123"


@pytest.mark.anyio
async def test_create_session_idempotent():
    """POST /session for existing session should return 200."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp1 = await client.post("/session", json={"session_id": "zoom-abc123"})
        assert resp1.status_code == 201
        resp2 = await client.post("/session", json={"session_id": "zoom-abc123"})
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "exists"


@pytest.mark.anyio
async def test_create_session_missing_session_id():
    """POST /session without session_id should return 422."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/session", json={})
    assert resp.status_code == 422


@pytest.mark.anyio
async def test_end_session_success():
    """POST /session/{id}/end should mark session as ended."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/session", json={"session_id": "zoom-abc123"})
        resp = await client.post("/session/zoom-abc123/end")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ended"
    # Session should still exist but have ended_at set
    session = session_manager.get_or_create("zoom-abc123")
    assert session.ended_at is not None


@pytest.mark.anyio
async def test_end_session_nonexistent():
    """POST /session/{id}/end for nonexistent session should return 404."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/session/nonexistent/end")
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_end_session_preserves_data():
    """After ending a session, data should still be accessible."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/session", json={"session_id": "zoom-abc123"})
        # Add some transcript data
        await client.post(
            "/session/zoom-abc123/transcript",
            json={"speaker": "customer", "text": "hello"},
        )
        # End session
        await client.post("/session/zoom-abc123/end")
    # Data should still exist
    session = session_manager.get_or_create("zoom-abc123")
    assert len(session.turns) == 1
    assert session.ended_at is not None
