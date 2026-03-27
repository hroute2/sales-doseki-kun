from dotenv import load_dotenv
load_dotenv()

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, HTTPException, Header, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from session_manager import session_manager
from connection_manager import ConnectionManager
from ws_handler import validate_session, build_history_message, get_history_limit
from claude_client import get_suggestion
from auto_suggestion_trigger import AutoSuggestionTrigger
from rtms_monitor import RTMSStatusMonitor

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle. Launches periodic tasks."""
    cleanup_task = asyncio.create_task(_periodic_cleanup())
    rtms_task = asyncio.create_task(_periodic_rtms_check())
    yield
    cleanup_task.cancel()
    rtms_task.cancel()
    for t in (cleanup_task, rtms_task):
        try:
            await t
        except asyncio.CancelledError:
            pass


async def _periodic_cleanup():
    """Run cleanup_expired every 60 seconds."""
    while True:
        await asyncio.sleep(60)
        try:
            def _cleanup(sid: str):
                auto_suggestion_trigger.cleanup_session(sid)
                rtms_monitor.cleanup_session(sid)

            deleted = session_manager.cleanup_expired(on_cleanup=_cleanup)
            if deleted:
                logger.info("TTL cleanup: removed sessions %s", deleted)
        except Exception:
            logger.exception("Error in periodic cleanup")


async def _periodic_rtms_check():
    """Check RTMS connectivity every 30 seconds."""
    while True:
        await asyncio.sleep(30)
        try:
            await rtms_monitor.check_sessions()
        except Exception:
            logger.exception("Error in RTMS monitor check")


app = FastAPI(title="Sales Doseki-kun API", lifespan=lifespan)
connection_manager = ConnectionManager()
auto_suggestion_trigger = AutoSuggestionTrigger(
    connection_manager=connection_manager,
    session_manager=session_manager,
)
rtms_monitor = RTMSStatusMonitor(
    connection_manager=connection_manager,
    session_manager=session_manager,
)
RTMS_INGEST_TOKEN = os.getenv("RTMS_INGEST_TOKEN")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 本番では Zoom Apps のドメインに限定する
    allow_methods=["*"],
    allow_headers=["*"],
)


class TranscriptRequest(BaseModel):
    speaker: str  # "customer" or "salesperson"
    text: str


class ParticipantRequest(BaseModel):
    participant_uuid: str
    role: str  # "customer" or "salesperson"
    display_name: Optional[str] = None


class RTMSTranscriptRequest(BaseModel):
    text: str
    participant_uuid: Optional[str] = None
    display_name: Optional[str] = None
    speaker: Optional[str] = None
    is_final: bool = True
    source: str = "rtms"
    timestamp: Optional[float] = None
    role_source: str = "default"


class CreateSessionRequest(BaseModel):
    session_id: str


class SuggestRequest(BaseModel):
    minutes: int = 10  # 直近何分を対象にするか


class SuggestionResponse(BaseModel):
    detected_attributes: dict
    current_phase: str
    signal_detected: str
    suggestions: list[dict]


@app.post("/session/{session_id}/transcript")
async def add_transcript(session_id: str, body: TranscriptRequest) -> dict:
    """文字起こしをセッションに追加するだけ（提案は生成しない）"""
    if body.speaker not in ("customer", "salesperson"):
        raise HTTPException(status_code=400, detail="speaker must be 'customer' or 'salesperson'")

    session = session_manager.get_or_create(session_id)
    session.add_turn(body.speaker, body.text)
    return {"status": "ok", "turn_count": len(session.turns)}


@app.post("/session/{session_id}/participants")
async def upsert_participant(session_id: str, body: ParticipantRequest) -> dict:
    """participantUUID と商談上の役割の対応を登録する"""
    if body.role not in ("customer", "salesperson"):
        raise HTTPException(status_code=400, detail="role must be 'customer' or 'salesperson'")

    session = session_manager.get_or_create(session_id)
    session.upsert_participant(body.participant_uuid, body.role, body.display_name)
    return {
        "status": "ok",
        "participant_count": len(session.participants),
        "participant_uuid": body.participant_uuid,
    }


@app.post("/session/{session_id}/rtms/transcript")
async def add_rtms_transcript(
    session_id: str,
    body: RTMSTranscriptRequest,
    authorization: Optional[str] = Header(default=None),
) -> dict:
    """RTMS など外部リレーから字幕本文を取り込むための受け口"""
    if RTMS_INGEST_TOKEN:
        expected = f"Bearer {RTMS_INGEST_TOKEN}"
        if authorization != expected:
            raise HTTPException(status_code=401, detail="invalid RTMS ingest token")

    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text must not be empty")

    session = session_manager.get_or_create(session_id)

    speaker = body.speaker
    if speaker is None:
        speaker = session.resolve_speaker(body.participant_uuid, fallback="customer")

    if speaker not in ("customer", "salesperson"):
        raise HTTPException(status_code=400, detail="speaker must be 'customer' or 'salesperson'")

    if body.display_name and body.participant_uuid:
        session.upsert_participant(body.participant_uuid, speaker, body.display_name)

    session.add_turn(speaker, text)
    session.update_rtms_received()

    # Broadcast transcript to all WS clients + SLO monitoring
    slo_start = time.monotonic()
    await connection_manager.broadcast_to_session(session_id, {
        "type": "transcript",
        "speaker": speaker,
        "text": text,
        "display_name": body.display_name or "",
        "participant_uuid": body.participant_uuid or "",
        "is_final": body.is_final,
        "role_source": body.role_source,
    })
    slo_elapsed = time.monotonic() - slo_start
    if slo_elapsed > 3.0:
        logger.warning(
            "Transcript broadcast SLO exceeded: %.2fs for session=%s",
            slo_elapsed,
            session_id,
        )

    # Notify AutoSuggestionTrigger
    await auto_suggestion_trigger.notify_turn(session_id, speaker)

    return {
        "status": "ok",
        "speaker": speaker,
        "source": body.source,
        "is_final": body.is_final,
        "turn_count": len(session.turns),
    }


@app.post("/session/{session_id}/analyze", response_model=SuggestionResponse)
async def analyze(session_id: str, body: TranscriptRequest) -> SuggestionResponse:
    """文字起こしを追加し、AIの提案を返す（お客様の発言時のみ呼び出す）"""
    if body.speaker not in ("customer", "salesperson"):
        raise HTTPException(status_code=400, detail="speaker must be 'customer' or 'salesperson'")

    session = session_manager.get_or_create(session_id)
    session.add_turn(body.speaker, body.text)

    conversation = session.format_conversation(n=14)  # 最新発言の直前まで
    result = get_suggestion(conversation, body.text)

    # 推測属性をセッションに保存（次回以降の精度向上のため）
    attrs = result.get("detected_attributes", {})
    if attrs.get("age_group") != "不明":
        session.detected_age_group = attrs.get("age_group")
    if attrs.get("gender") != "不明":
        session.detected_gender = attrs.get("gender")
    if attrs.get("occupation") != "不明":
        session.detected_occupation = attrs.get("occupation")

    return SuggestionResponse(**result)


@app.post("/session/{session_id}/suggest", response_model=SuggestionResponse)
async def suggest(session_id: str, body: SuggestRequest) -> SuggestionResponse:
    """直近N分の会話からAI提案を生成（新規発言は追加しない）"""
    session = session_manager.get_or_create(session_id)
    conversation, latest_customer = session.format_recent_conversation(body.minutes)
    if not latest_customer:
        raise HTTPException(status_code=400, detail="お客様の発言がまだありません")
    result = get_suggestion(conversation, latest_customer)
    attrs = result.get("detected_attributes", {})
    if attrs.get("age_group") != "不明":
        session.detected_age_group = attrs.get("age_group")
    if attrs.get("gender") != "不明":
        session.detected_gender = attrs.get("gender")
    if attrs.get("occupation") != "不明":
        session.detected_occupation = attrs.get("occupation")
    return SuggestionResponse(**result)


@app.post("/session")
async def create_session(body: CreateSessionRequest) -> JSONResponse:
    """Create a new session. Idempotent: returns existing session if already created."""
    is_new = session_manager.create_session(body.session_id)
    if is_new:
        return JSONResponse(
            status_code=201,
            content={"status": "created", "session_id": body.session_id},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "exists", "session_id": body.session_id},
    )


@app.post("/session/{session_id}/end")
async def end_session_lifecycle(session_id: str) -> dict:
    """Mark session as ended. Data is preserved until TTL expiry."""
    if not session_manager.session_exists(session_id):
        raise HTTPException(status_code=404, detail="session not found")

    def _cleanup(sid: str):
        auto_suggestion_trigger.cleanup_session(sid)
        rtms_monitor.cleanup_session(sid)

    session_manager.end_session(session_id, on_cleanup=_cleanup)
    await connection_manager.broadcast_to_session(session_id, {
        "type": "status",
        "component": "session",
        "state": "ended",
    })
    return {"status": "ended", "session_id": session_id}


@app.delete("/session/{session_id}")
async def end_session(session_id: str) -> dict:
    """商談終了時にセッションを削除する"""
    session_manager.delete(session_id)
    return {"status": "ok"}


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "active_sessions": session_manager.get_active_session_count(),
        "websocket_connections": connection_manager.get_connection_count(),
    }


@app.get("/session/{session_id}/participants/{participant_uuid}")
async def get_participant(session_id: str, participant_uuid: str) -> dict:
    """Lookup a participant by UUID."""
    if not session_manager.session_exists(session_id):
        raise HTTPException(status_code=404, detail="session not found")
    session = session_manager.get_or_create(session_id)
    participant = session.get_participant(participant_uuid)
    if participant is None:
        raise HTTPException(status_code=404, detail="participant not found")
    return {
        "participant_uuid": participant_uuid,
        "role": participant["role"],
        "display_name": participant.get("display_name", ""),
    }


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """WebSocket endpoint for real-time communication with frontend."""
    # Validate session exists before accepting
    if not validate_session(session_manager, session_id):
        await websocket.close(code=4404, reason="session not found")
        return

    # Check connection limit
    accepted = await connection_manager.connect(session_id, websocket)
    if not accepted:
        await websocket.close(code=4503, reason="connection limit exceeded")
        return

    await websocket.accept()
    try:
        # Send history
        limit = get_history_limit()
        session = session_manager.get_or_create(session_id)
        turns = session.get_recent_turns(limit)
        history_msg = build_history_message(turns)
        await websocket.send_json(history_msg)

        # Dual-task pattern: receive + server-side ping
        receive_task = asyncio.create_task(
            _ws_receive_loop(websocket, session_id)
        )
        ping_task = asyncio.create_task(
            _ws_ping_loop(websocket)
        )

        done, pending = await asyncio.wait(
            {receive_task, ping_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        # Re-raise any exception from the completed task
        for t in done:
            t.result()
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:
        logger.exception("WS error: session=%s", session_id)
    finally:
        connection_manager.disconnect(session_id, websocket)


async def _ws_ping_loop(websocket: WebSocket):
    """Send WebSocket ping frames every 30s; close if no pong within 60s."""
    last_pong = asyncio.get_event_loop().time()
    PING_INTERVAL = 30
    PONG_TIMEOUT = 60

    while True:
        await asyncio.sleep(PING_INTERVAL)
        now = asyncio.get_event_loop().time()
        if (now - last_pong) > PONG_TIMEOUT:
            await websocket.close(code=1008, reason="pong timeout")
            return
        try:
            await websocket.send_json({"type": "ping"})
            last_pong = asyncio.get_event_loop().time()
        except Exception:
            return


async def _ws_receive_loop(websocket: WebSocket, session_id: str):
    """Handle incoming WebSocket messages."""
    while True:
        data = await websocket.receive_text()
        try:
            msg = json.loads(data)
            msg_type = msg.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
            elif msg_type == "suggest_now":
                await auto_suggestion_trigger.trigger_suggestion(session_id)
            elif msg_type == "set_trigger_mode":
                mode = msg.get("mode", "manual")
                value = msg.get("value")
                await auto_suggestion_trigger.set_trigger_mode(session_id, mode, value)
            else:
                logger.info("Unknown WS message type: %s", msg_type)
        except json.JSONDecodeError:
            logger.warning("Invalid JSON from WS client")


@app.get("/session/{session_id}")
async def get_session_debug(session_id: str) -> dict:
    """現在のセッション状態を簡易確認するデバッグ用API"""
    session = session_manager.get_or_create(session_id)
    return {
        "session_id": session.session_id,
        "turn_count": len(session.turns),
        "participants": session.participants,
        "recent_turns": [
            {
                "speaker": turn.speaker,
                "text": turn.text,
                "timestamp": turn.timestamp,
            }
            for turn in session.get_recent_turns(10)
        ],
    }
