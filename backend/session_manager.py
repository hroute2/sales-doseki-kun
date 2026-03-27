from dataclasses import dataclass, field
from typing import Callable, Optional
import os
import time


@dataclass
class Turn:
    speaker: str  # "customer" or "salesperson"
    text: str
    timestamp: float = field(default_factory=time.time)


@dataclass
class Session:
    session_id: str
    turns: list[Turn] = field(default_factory=list)
    participants: dict[str, dict[str, str]] = field(default_factory=dict)
    detected_age_group: Optional[str] = None
    detected_gender: Optional[str] = None
    detected_occupation: Optional[str] = None
    current_phase: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    ended_at: Optional[float] = None
    last_rtms_received_at: Optional[float] = None
    suggestion_history: list[dict] = field(default_factory=list)

    def add_turn(self, speaker: str, text: str) -> None:
        self.turns.append(Turn(speaker=speaker, text=text))

    def upsert_participant(
        self,
        participant_uuid: str,
        role: str,
        display_name: Optional[str] = None,
    ) -> None:
        self.participants[participant_uuid] = {
            "role": role,
            "display_name": display_name or self.participants.get(participant_uuid, {}).get("display_name", ""),
        }

    def get_participant(self, participant_uuid: str) -> Optional[dict]:
        """Return participant data or None if not registered."""
        return self.participants.get(participant_uuid)

    def update_rtms_received(self) -> None:
        """Update last_rtms_received_at to current time."""
        self.last_rtms_received_at = time.time()

    def resolve_speaker(self, participant_uuid: Optional[str], fallback: str = "customer") -> str:
        if not participant_uuid:
            return fallback
        participant = self.participants.get(participant_uuid)
        if not participant:
            return fallback
        return participant.get("role", fallback)

    def get_recent_turns(self, n: int = 15) -> list[Turn]:
        return self.turns[-n:]

    def format_conversation(self, n: int = 15) -> str:
        turns = self.get_recent_turns(n)
        lines = []
        for turn in turns:
            label = "お客様" if turn.speaker == "customer" else "営業"
            lines.append(f"{label}：{turn.text}")
        return "\n".join(lines)

    def get_turns_by_minutes(self, minutes: int = 10) -> list[Turn]:
        """直近N分のターンを返す。なければ直近10ターンにフォールバック"""
        cutoff = time.time() - minutes * 60
        recent = [t for t in self.turns if t.timestamp >= cutoff]
        return recent if recent else self.turns[-10:]

    def format_recent_conversation(self, minutes: int = 10) -> tuple[str, Optional[str]]:
        """(会話履歴文字列, 最新のお客様発言) を返す"""
        turns = self.get_turns_by_minutes(minutes)
        latest_customer = next(
            (t.text for t in reversed(turns) if t.speaker == "customer"), None
        )
        lines = [
            f"{'お客様' if t.speaker == 'customer' else '営業'}：{t.text}"
            for t in turns
        ]
        return "\n".join(lines), latest_customer


class SessionManager:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def get_or_create(self, session_id: str) -> Session:
        if session_id not in self._sessions:
            self._sessions[session_id] = Session(session_id=session_id)
        return self._sessions[session_id]

    def create_session(self, session_id: str) -> bool:
        """Create a session. Returns True if new, False if already exists (idempotent)."""
        if session_id in self._sessions:
            return False
        self._sessions[session_id] = Session(session_id=session_id)
        return True

    def session_exists(self, session_id: str) -> bool:
        return session_id in self._sessions

    def end_session(
        self,
        session_id: str,
        on_cleanup: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Mark session as ended (set ended_at). Data is preserved for TTL period.
        If on_cleanup is provided, call it with session_id for AutoSuggestionTrigger cleanup."""
        session = self._sessions.get(session_id)
        if session is not None:
            session.ended_at = time.time()
            if on_cleanup is not None:
                on_cleanup(session_id)

    def get_active_session_count(self) -> int:
        """Return count of sessions that have not been ended."""
        return sum(1 for s in self._sessions.values() if s.ended_at is None)

    def cleanup_expired(
        self,
        on_cleanup: Optional[Callable[[str], None]] = None,
    ) -> list[str]:
        """Remove sessions whose ended_at exceeds TTL.
        Active sessions (ended_at is None) are never deleted.
        Returns list of deleted session_ids."""
        ttl_minutes = int(os.environ.get("SESSION_TTL_MINUTES", "30"))
        ttl_seconds = ttl_minutes * 60
        now = time.time()
        to_delete = [
            sid
            for sid, session in self._sessions.items()
            if session.ended_at is not None and (now - session.ended_at) > ttl_seconds
        ]
        for sid in to_delete:
            if on_cleanup is not None:
                on_cleanup(sid)
            del self._sessions[sid]
        return to_delete

    def delete(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)


session_manager = SessionManager()
