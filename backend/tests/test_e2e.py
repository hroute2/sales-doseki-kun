"""E2E integration tests (Tasks 9.1, 9.2).

Tests full flows through WebSocket + HTTP endpoints:
- RTMS POST → WS transcript delivery
- WS connect → history → transcript → suggest_now → suggestion
- Trigger mode switching via WS
- Session lifecycle (create → connect → end → session ended notification)
- RTMS disconnection detection
"""
import asyncio
import json
import os
import sys
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from httpx import AsyncClient, ASGITransport
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


@pytest.fixture(autouse=True)
def clear_env():
    """Clear env vars that affect behavior."""
    for key in ("RTMS_INGEST_TOKEN", "SESSION_TTL_MINUTES"):
        os.environ.pop(key, None)
    yield
    for key in ("RTMS_INGEST_TOKEN", "SESSION_TTL_MINUTES"):
        os.environ.pop(key, None)


@pytest.fixture
def app():
    """Create a fresh app with mocked Claude client."""
    with patch.dict(os.environ, {"RTMS_INGEST_TOKEN": ""}):
        import importlib
        import main as main_module
        importlib.reload(main_module)

        # Mock the suggestion function to avoid real API calls
        mock_result = {
            "detected_attributes": {
                "age_group": "20代後半",
                "gender": "女性（推測）",
                "occupation": "営業職",
                "mode": "標準",
            },
            "current_phase": "ステップ1: 関係構築",
            "signal_detected": "テストシグナル",
            "suggestions": [{"type": "question", "label": "次に聞く", "content": "テスト提案"}],
        }
        main_module.auto_suggestion_trigger._suggestion_fn = MagicMock(return_value=mock_result)

        yield main_module


class TestRealTimeTranscriptDelivery:
    """9.1: RTMS POST → WS transcript delivery."""

    def test_transcript_delivered_via_websocket(self, app):
        """Full flow: create session → connect WS → POST transcript → receive via WS."""
        client = TestClient(app.app)

        # Create session
        res = client.post("/session", json={"session_id": "e2e-1"})
        assert res.status_code == 201

        # Connect WebSocket
        with client.websocket_connect("/ws/e2e-1") as ws:
            # Should receive history first
            history = ws.receive_json()
            assert history["type"] == "history"

            # POST a transcript via RTMS endpoint
            res = client.post("/session/e2e-1/rtms/transcript", json={
                "text": "こんにちは、お世話になります",
                "speaker": "customer",
                "source": "rtms-relay",
                "role_source": "registered",
            })
            assert res.status_code == 200

            # Should receive transcript via WS
            transcript = ws.receive_json()
            assert transcript["type"] == "transcript"
            assert transcript["speaker"] == "customer"
            assert transcript["text"] == "こんにちは、お世話になります"
            assert transcript["role_source"] == "registered"

    def test_multiple_transcripts_in_order(self, app):
        """Multiple transcripts arrive in order."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-2"})

        with client.websocket_connect("/ws/e2e-2") as ws:
            ws.receive_json()  # history

            messages = [
                ("customer", "御社のサービスについて教えてください"),
                ("salesperson", "ありがとうございます。まず弊社の特徴ですが..."),
                ("customer", "なるほど、料金はどうですか？"),
            ]

            for speaker, text in messages:
                client.post("/session/e2e-2/rtms/transcript", json={
                    "text": text,
                    "speaker": speaker,
                    "source": "rtms-relay",
                })

            for speaker, text in messages:
                msg = ws.receive_json()
                assert msg["type"] == "transcript"
                assert msg["speaker"] == speaker
                assert msg["text"] == text


class TestSuggestNowFlow:
    """9.1: suggest_now via WS → suggestion response."""

    def test_suggest_now_triggers_suggestion(self, app):
        """WS suggest_now → generating status → suggestion."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-3"})

        # Add some conversation first
        client.post("/session/e2e-3/rtms/transcript", json={
            "text": "転職を考えているんですが...",
            "speaker": "customer",
            "source": "test",
        })

        with client.websocket_connect("/ws/e2e-3") as ws:
            ws.receive_json()  # history

            # Send suggest_now
            ws.send_json({"type": "suggest_now"})

            # Should get generating status, then suggestion
            received = []
            for _ in range(3):
                try:
                    msg = ws.receive_json(mode="text")
                    received.append(msg)
                    if msg["type"] == "suggestion":
                        break
                except Exception:
                    break

            types = [m["type"] for m in received]
            assert "status" in types  # generating
            assert "suggestion" in types


class TestTriggerModeSwitch:
    """9.1: Trigger mode switching via WS."""

    def test_set_manual_mode(self, app):
        """Switching to manual mode prevents auto-trigger."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-4"})

        with client.websocket_connect("/ws/e2e-4") as ws:
            ws.receive_json()  # history

            # Set manual mode and flush with ping/pong
            ws.send_json({"type": "set_trigger_mode", "mode": "manual"})
            ws.send_json({"type": "ping"})
            ws.receive_json()  # pong
            assert app.auto_suggestion_trigger.get_mode("e2e-4") == "manual"

    def test_set_count_mode_with_threshold(self, app):
        """Setting count mode with custom threshold."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-5"})

        with client.websocket_connect("/ws/e2e-5") as ws:
            ws.receive_json()

            ws.send_json({"type": "set_trigger_mode", "mode": "count", "value": 5})
            # Give the message time to process
            ws.send_json({"type": "ping"})
            ws.receive_json()  # pong

            assert app.auto_suggestion_trigger._get_threshold("e2e-5") == 5


class TestSessionLifecycle:
    """9.2: Session create → connect → end → notification."""

    def test_session_end_notifies_ws_clients(self, app):
        """Ending a session sends status:ended to all WS clients."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-6"})

        with client.websocket_connect("/ws/e2e-6") as ws:
            ws.receive_json()  # history

            # End session via HTTP
            res = client.post("/session/e2e-6/end")
            assert res.status_code == 200

            # Should receive session ended status
            msg = ws.receive_json()
            assert msg["type"] == "status"
            assert msg["component"] == "session"
            assert msg["state"] == "ended"

    def test_ws_connect_to_nonexistent_session_rejected(self, app):
        """WS connection to nonexistent session is rejected."""
        client = TestClient(app.app)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/nonexistent") as ws:
                pass

    def test_ws_history_on_reconnect(self, app):
        """Reconnecting to a session receives history."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-7"})

        # Add some turns
        for text in ["発言1", "発言2", "発言3"]:
            client.post("/session/e2e-7/rtms/transcript", json={
                "text": text,
                "speaker": "customer",
                "source": "test",
            })

        # Connect and verify history
        with client.websocket_connect("/ws/e2e-7") as ws:
            history = ws.receive_json()
            assert history["type"] == "history"
            assert len(history["turns"]) == 3
            assert history["turns"][-1]["text"] == "発言3"


class TestErrorHandling:
    """9.2: Error scenarios."""

    def test_ws_ping_pong(self, app):
        """Client ping → server pong."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-8"})

        with client.websocket_connect("/ws/e2e-8") as ws:
            ws.receive_json()  # history

            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"

    def test_unknown_message_ignored(self, app):
        """Unknown message types are ignored without error."""
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-9"})

        with client.websocket_connect("/ws/e2e-9") as ws:
            ws.receive_json()  # history

            # Send unknown message
            ws.send_json({"type": "unknown_type", "data": "test"})

            # Should still be able to communicate
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"


class TestHealthWithWebSocket:
    """Health endpoint reflects WebSocket connections."""

    def test_health_shows_ws_connections(self, app):
        client = TestClient(app.app)
        client.post("/session", json={"session_id": "e2e-10"})

        with client.websocket_connect("/ws/e2e-10") as ws:
            ws.receive_json()  # history

            res = client.get("/health")
            data = res.json()
            assert data["websocket_connections"] >= 1
