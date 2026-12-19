"""Almacén de llamadas, turnos, tool calls e intenciones de transferencia (Carril A / F3).

Siempre guarda en memoria para inspección inmediata desde la interfaz web (`GET /api/calls`).
Si `database_url` está configurado, también persiste `calls`, `turns` y `tool_calls` en
Postgres usando el esquema existente de `0001_initial_schema.sql`.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from voice_ai_agent.domain import Call, CallDirection, CallSource, CallStatus, ToolCall, Turn
from voice_ai_agent.voice.tools import TransferIntent

logger = logging.getLogger(__name__)


class VoiceCallSnapshot(BaseModel):
    """Vista serializable de una llamada del Carril A con sus métricas y herramientas."""

    model_config = ConfigDict(frozen=True)

    call: Call
    turns: list[Turn] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    transfer_intents: list[TransferIntent] = Field(default_factory=list)
    duration_limit_reached: bool = False


class VoiceCallStore:
    """Repositorio thread-safe en memoria con persistencia opcional en Postgres."""

    def __init__(self, *, database_url: str | None = None) -> None:
        self._database_url = database_url
        self._db_warning_logged = False
        self._lock = threading.Lock()
        self._calls: dict[UUID, Call] = {}
        self._turns: dict[UUID, list[Turn]] = {}
        self._tool_calls: dict[UUID, list[ToolCall]] = {}
        self._transfer_intents: dict[UUID, list[TransferIntent]] = {}
        self._limit_reached: dict[UUID, bool] = {}
        self._persisted_calls: set[UUID] = set()

    def start_call(
        self,
        *,
        call_id: UUID,
        started_at: datetime | None = None,
    ) -> Call:
        now = started_at or datetime.now(tz=UTC)
        call = Call(
            id=call_id,
            source=CallSource.BROWSER_AGENT,
            direction=CallDirection.INBOUND,
            status=CallStatus.ANSWERED,
            started_at=now,
            answered_at=now,
        )
        with self._lock:
            self._calls[call_id] = call
            self._turns.setdefault(call_id, [])
            self._tool_calls.setdefault(call_id, [])
            self._transfer_intents.setdefault(call_id, [])
            self._limit_reached[call_id] = False

        if self._database_url:
            self._safe_persist(self._persist_call, call)
        return call

    def add_turn(self, turn: Turn) -> None:
        with self._lock:
            self._turns.setdefault(turn.call_id, []).append(turn)
        if self._database_url:
            self._safe_persist(self._persist_turn, turn)

    def add_tool_call(self, tool_call: ToolCall) -> None:
        with self._lock:
            self._tool_calls.setdefault(tool_call.call_id, []).append(tool_call)
        if self._database_url:
            self._safe_persist(self._persist_tool_call, tool_call)

    def add_transfer_intent(self, intent: TransferIntent) -> None:
        with self._lock:
            self._transfer_intents.setdefault(intent.call_id, []).append(intent)

    def end_call(
        self,
        *,
        call_id: UUID,
        ended_at: datetime | None = None,
        duration_limit_reached: bool = False,
    ) -> Call | None:
        now = ended_at or datetime.now(tz=UTC)
        with self._lock:
            existing = self._calls.get(call_id)
            if existing is None:
                return None
            safe_end = max(now, existing.started_at)
            duration_s = max(0, int((safe_end - existing.started_at).total_seconds()))
            updated = existing.model_copy(
                update={
                    "status": CallStatus.ENDED,
                    "ended_at": safe_end,
                    "duration_seconds": duration_s,
                }
            )
            self._calls[call_id] = updated
            if duration_limit_reached:
                self._limit_reached[call_id] = True

        if self._database_url:
            self._safe_persist(self._persist_call, updated)
        return updated

    def _safe_persist(self, fn: Any, item: Any) -> None:
        try:
            fn(item)
        except psycopg.Error as exc:
            if not self._db_warning_logged:
                self._db_warning_logged = True
                logger.warning(
                    "Postgres no disponible para persistir métricas del Carril A; "
                    "la llamada continuará en memoria (%s).",
                    exc,
                )

    def get_snapshot(self, call_id: UUID) -> VoiceCallSnapshot | None:
        with self._lock:
            call = self._calls.get(call_id)
            if call is None:
                return None
            return VoiceCallSnapshot(
                call=call,
                turns=list(self._turns.get(call_id, [])),
                tool_calls=list(self._tool_calls.get(call_id, [])),
                transfer_intents=list(self._transfer_intents.get(call_id, [])),
                duration_limit_reached=self._limit_reached.get(call_id, False),
            )

    def list_snapshots(self) -> list[VoiceCallSnapshot]:
        with self._lock:
            call_ids = list(self._calls.keys())
        snapshots = [self.get_snapshot(cid) for cid in call_ids]
        return [s for s in snapshots if s is not None]

    def _persist_call(self, call: Call) -> None:
        assert self._database_url is not None
        with (
            psycopg.connect(self._database_url) as conn,
            conn.transaction(),
            conn.cursor() as cur,
        ):
            cur.execute(
                """
                INSERT INTO calls (
                    id, source, direction, status, started_at, answered_at,
                    ended_at, duration_seconds, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (id) DO UPDATE SET
                    status = EXCLUDED.status,
                    ended_at = COALESCE(EXCLUDED.ended_at, calls.ended_at),
                    duration_seconds = COALESCE(EXCLUDED.duration_seconds, calls.duration_seconds),
                    updated_at = NOW()
                """,
                (
                    call.id,
                    call.source.value,
                    call.direction.value,
                    call.status.value,
                    call.started_at,
                    call.answered_at,
                    call.ended_at,
                    call.duration_seconds,
                ),
            )
        with self._lock:
            self._persisted_calls.add(call.id)

    def _ensure_call_persisted(self, call_id: UUID) -> None:
        with self._lock:
            if call_id in self._persisted_calls:
                return
            call = self._calls.get(call_id)
        if call is not None:
            self._persist_call(call)

    def _persist_turn(self, turn: Turn) -> None:
        assert self._database_url is not None
        self._ensure_call_persisted(turn.call_id)
        with (
            psycopg.connect(self._database_url) as conn,
            conn.transaction(),
            conn.cursor() as cur,
        ):
            cur.execute(
                """
                INSERT INTO turns (
                    id, call_id, sequence_number, speaker, transcript,
                    started_at, ended_at, stt_ms, llm_ttft_ms, tts_ttfa_ms, mouth_to_ear_ms
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (call_id, sequence_number) DO NOTHING
                """,
                (
                    turn.id,
                    turn.call_id,
                    turn.sequence_number,
                    turn.speaker.value,
                    turn.transcript,
                    turn.started_at,
                    turn.ended_at,
                    turn.stt_ms,
                    turn.llm_ttft_ms,
                    turn.tts_ttfa_ms,
                    turn.mouth_to_ear_ms,
                ),
            )

    def _persist_tool_call(self, tool_call: ToolCall) -> None:
        assert self._database_url is not None
        self._ensure_call_persisted(tool_call.call_id)
        result_payload: Any = Jsonb(tool_call.result) if tool_call.result is not None else None
        with (
            psycopg.connect(self._database_url) as conn,
            conn.transaction(),
            conn.cursor() as cur,
        ):
            cur.execute(
                """
                INSERT INTO tool_calls (
                    id, call_id, turn_id, tool_name, arguments, result,
                    status, started_at, duration_ms
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    tool_call.id,
                    tool_call.call_id,
                    tool_call.turn_id,
                    tool_call.tool_name,
                    Jsonb(tool_call.arguments),
                    result_payload,
                    tool_call.status.value,
                    tool_call.started_at,
                    tool_call.duration_ms,
                ),
            )
