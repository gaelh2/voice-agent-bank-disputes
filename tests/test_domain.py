"""Pruebas unitarias del modelo de dominio compartido y de Carril A."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from voice_ai_agent.domain import (
    Call,
    CallDirection,
    CallSource,
    CallStatus,
    CallSummary,
    ToolCall,
    ToolCallStatus,
    Transfer,
    Turn,
    TurnSpeaker,
)

CDMX = ZoneInfo("America/Mexico_City")


def test_call_accepts_timezone_aware_datetimes() -> None:
    started = datetime(2026, 12, 14, 10, 0, tzinfo=CDMX)
    answered = datetime(2026, 12, 14, 10, 0, 5, tzinfo=CDMX)
    ended = datetime(2026, 12, 14, 10, 3, 0, tzinfo=CDMX)

    call = Call(
        source=CallSource.BROWSER_AGENT,
        direction=CallDirection.INBOUND,
        status=CallStatus.ENDED,
        caller_masked="+5255****0001",
        started_at=started,
        answered_at=answered,
        ended_at=ended,
        duration_seconds=175,
    )

    assert call.started_at.tzinfo is not None
    assert call.duration_seconds == 175


def test_call_rejects_naive_datetime() -> None:
    with pytest.raises(ValidationError):
        Call(
            source=CallSource.AIRCALL,
            started_at=datetime(2026, 12, 14, 10, 0),
        )


def test_call_rejects_ended_before_started() -> None:
    with pytest.raises(ValidationError):
        Call(
            source=CallSource.BROWSER_AGENT,
            started_at=datetime(2026, 12, 14, 10, 5, tzinfo=UTC),
            ended_at=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
        )


def test_transfer_and_summary_and_track_a_entities() -> None:
    now = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)
    call = Call(source=CallSource.BROWSER_AGENT, started_at=now)

    transfer = Transfer(
        call_id=call.id,
        reason="solicitud_de_reembolso",
        target="recepcion_humana",
        transferred_at=now,
        context_summary="Cliente solicita reembolso por cita previa.",
    )
    summary = CallSummary(
        call_id=call.id,
        summary_text="Se transfirió la llamada por solicitud de reembolso.",
        outcome="transferred",
        intake_data={"customer_name": "Sofía Ramírez"},
        created_at=now,
    )
    turn = Turn(
        call_id=call.id,
        sequence_number=1,
        speaker=TurnSpeaker.CALLER,
        transcript="Hola, quiero pedir un reembolso.",
        started_at=now,
        stt_ms=180,
        llm_ttft_ms=220,
        tts_ttfa_ms=240,
        mouth_to_ear_ms=640,
    )
    tool_call = ToolCall(
        call_id=call.id,
        turn_id=turn.id,
        tool_name="transfer_to_human",
        arguments={"reason": "solicitud_de_reembolso"},
        result={"transferred": True},
        status=ToolCallStatus.SUCCEEDED,
        started_at=now,
        duration_ms=12,
    )

    assert transfer.call_id == call.id
    assert summary.outcome == "transferred"
    assert turn.mouth_to_ear_ms == 640
    assert tool_call.status == ToolCallStatus.SUCCEEDED
