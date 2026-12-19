"""Entidades de dominio del proyecto voice-ai-agent.

Según ADR 0001:
- Compartidas entre Carril A y Carril B: Call, Transfer, CallSummary.
- Específicas de Carril A (o derivadas post-llamada): Turn, ToolCall.

Todas las marcas de tiempo exigen zona horaria explícita (AwareDatetime).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class CallSource(StrEnum):
    BROWSER_AGENT = "browser_agent"
    AIRCALL = "aircall"


class CallDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CallStatus(StrEnum):
    CREATED = "created"
    RINGING = "ringing"
    ANSWERED = "answered"
    TRANSFERRED = "transferred"
    HUNGUP = "hungup"
    ENDED = "ended"
    MISSED = "missed"


class Call(BaseModel):
    """Llamada unificada para Carril A (navegador) y Carril B (Aircall)."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    source: CallSource
    direction: CallDirection = CallDirection.INBOUND
    status: CallStatus = CallStatus.CREATED
    external_call_id: str | None = None
    ai_voice_agent_session_id: str | None = None
    caller_masked: str | None = None
    started_at: AwareDatetime
    answered_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    duration_seconds: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> Call:
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("ended_at no puede ser anterior a started_at")
        if self.answered_at is not None and self.answered_at < self.started_at:
            raise ValueError("answered_at no puede ser anterior a started_at")
        return self


class Transfer(BaseModel):
    """Registro de transferencia o escalamiento de una llamada a un humano."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    call_id: UUID
    reason: str = Field(min_length=1)
    target: str = Field(min_length=1)
    transferred_at: AwareDatetime
    context_summary: str | None = None


class CallSummary(BaseModel):
    """Resumen estructurado post-llamada (compartido entre ambos carriles)."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    call_id: UUID
    summary_text: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    intake_data: dict[str, Any] = Field(default_factory=dict)
    sentiment: str | None = None
    topics: list[str] = Field(default_factory=list)
    action_items: list[str] = Field(default_factory=list)
    created_at: AwareDatetime


class TurnSpeaker(StrEnum):
    CALLER = "caller"
    AGENT = "agent"
    SYSTEM = "system"


class Turn(BaseModel):
    """Turno conversacional (Carril A; incluye métricas de latencia desde F3)."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    call_id: UUID
    sequence_number: int = Field(ge=1)
    speaker: TurnSpeaker
    transcript: str
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    stt_ms: int | None = Field(default=None, ge=0)
    turn_detection_ms: int | None = Field(default=None, ge=0)
    llm_ttft_ms: int | None = Field(default=None, ge=0)
    tts_ttfa_ms: int | None = Field(default=None, ge=0)
    mouth_to_ear_ms: int | None = Field(default=None, ge=0)


class ToolCallStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ToolCall(BaseModel):
    """Invocación de herramienta ejecutada por el agente (Carril A)."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    call_id: UUID
    turn_id: UUID | None = None
    tool_name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    status: ToolCallStatus = ToolCallStatus.PENDING
    started_at: AwareDatetime
    duration_ms: int | None = Field(default=None, ge=0)
