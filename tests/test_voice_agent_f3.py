"""Pruebas de F3 (Carril A — Agente de voz en el navegador) 100% sin claves externas.

Cubre:
- Configuración desde entorno y validación de claves faltantes sin exponer valores.
- Saludo inicial con aviso de IA/grabación y prompt de recepcionista derivado de config/spa.json.
- SpaToolset sobre FakeCrmClient: catálogo, disponibilidad, agendar, homónimos sin fuga de
  datos de otros clientes, reagendar/cancelar por ID y 3 supuestos de transferencia.
- CallDurationGuard (aviso previo y cierre automático con EndFrame).
- Pipeline real de Pipecat con TurnMetricsProcessor midiendo stt_ms, llm_ttft_ms,
  tts_ttfa_ms y mouth_to_ear_ms.
- Aplicación FastAPI (`GET /`, `GET /health`, `GET /api/calls`, `POST /api/offer` sin claves).
- Persistencia opcional de calls, turns y tool_calls en Postgres (`0001_initial_schema.sql`).
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient
from pipecat.frames.frames import (
    AggregatedTextFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    MetricsFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    TTFAMetricsData,
    TTFBMetricsData,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask

from voice_ai_agent.config import load_spa_config
from voice_ai_agent.crm import FakeCrmClient
from voice_ai_agent.db import apply_migrations
from voice_ai_agent.domain import CallSource, CallStatus, ToolCallStatus, TurnSpeaker
from voice_ai_agent.voice.app import create_voice_app
from voice_ai_agent.voice.config import MissingProviderKeysError, VoiceAgentSettings
from voice_ai_agent.voice.duration_guard import CallDurationGuard
from voice_ai_agent.voice.metrics import (
    TurnMetricsProcessor,
    TurnMetricsRecorder,
    UserMetricsProcessor,
)
from voice_ai_agent.voice.prompt import (
    build_disclosure_greeting,
    build_receptionist_system_prompt,
)
from voice_ai_agent.voice.store import VoiceCallStore
from voice_ai_agent.voice.tools import SpaToolset, TransferReason

SPA_TZ = ZoneInfo("America/Mexico_City")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, tzinfo=SPA_TZ)  # Lunes


def _url_with_search_path(database_url: str, schema: str) -> str:
    parsed = urlparse(database_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params["options"] = f"-c search_path={schema}"
    return urlunparse(parsed._replace(query=urlencode(params, quote_via=quote)))


def test_settings_from_env_reports_missing_keys_without_exposing_values() -> None:
    secret_sentinel = "sk-fake-super-secret-value"
    settings = VoiceAgentSettings.from_env(
        {
            "DEEPGRAM_API_KEY": secret_sentinel,
            "MAX_CALL_DURATION_SECONDS": "180",
            "ANTHROPIC_THINKING": "disabled",
            "ANTHROPIC_EFFORT": "low",
        }
    )
    assert settings.max_call_duration_seconds == 180
    assert settings.cartesia_model == "sonic-3.6"
    assert settings.missing_provider_keys() == [
        "ANTHROPIC_API_KEY",
        "CARTESIA_API_KEY",
        "CARTESIA_VOICE_ID",
    ]
    assert settings.provider_status() == {
        "deepgram_configured": True,
        "anthropic_configured": False,
        "cartesia_configured": False,
        "cartesia_voice_configured": False,
    }
    with pytest.raises(MissingProviderKeysError) as exc_info:
        settings.require_provider_keys()
    assert secret_sentinel not in str(exc_info.value)
    assert "ANTHROPIC_API_KEY" in str(exc_info.value)


def test_prompt_and_greeting_include_disclosure_catalog_homonyms_and_transfers() -> None:
    spa = load_spa_config()
    greeting = build_disclosure_greeting(spa)
    assert "inteligencia artificial" in greeting.lower()
    assert "grabada" in greeting.lower()
    assert "transcrita" in greeting.lower()
    assert spa.business_name in greeting

    prompt = build_receptionist_system_prompt(spa, current_time=FIXED_NOW)
    assert "Manicure" in prompt
    assert "Pedicure" in prompt
    assert "Masaje de cuerpo completo" in prompt
    assert "Facial" in prompt
    assert "domingo: cerrado" in prompt
    assert "2 citas simultáneas" in prompt
    assert "needs_disambiguation" in prompt
    assert "NUNCA menciones ni leas datos de otras reservaciones" in prompt
    assert "reason='refund'" in prompt
    assert "reason='explicit_human_request'" in prompt
    assert "reason='unresolvable'" in prompt


def test_toolset_booking_availability_reschedule_cancel_and_capacity() -> None:
    spa = load_spa_config()
    crm = FakeCrmClient(spa, clock=lambda: FIXED_NOW)
    toolset = SpaToolset(crm=crm, spa=spa, call_id=uuid4(), clock=lambda: FIXED_NOW)

    services_res = toolset.dispatch("list_services", {})
    assert services_res["status"] == "ok"
    assert len(services_res["services"]) == 4

    # Domingo cerrado (2026-12-20 es domingo)
    sunday_avail = toolset.dispatch(
        "check_availability", {"service_code": "facial", "date": "2026-12-20"}
    )
    assert sunday_avail["status"] == "ok"
    assert sunday_avail["available_count"] == 0

    sunday_book = toolset.dispatch(
        "book_appointment",
        {
            "customer_name": "Lucía Méndez",
            "service_code": "facial",
            "starts_at": "2026-12-20T11:00:00-06:00",
        },
    )
    assert sunday_book["status"] == "error"
    assert sunday_book["error_code"] == "outside_business_hours"

    # Capacidad 2 simultáneas en martes 2026-12-15 11:00
    b1 = toolset.dispatch(
        "book_appointment",
        {
            "customer_name": "Lucía Méndez",
            "service_code": "facial",
            "starts_at": "2026-12-15T11:00:00-06:00",
        },
    )
    b2 = toolset.dispatch(
        "book_appointment",
        {
            "customer_name": "Carlos Ruiz",
            "service_code": "facial",
            "starts_at": "2026-12-15T11:00:00-06:00",
        },
    )
    b3 = toolset.dispatch(
        "book_appointment",
        {
            "customer_name": "Elena Soto",
            "service_code": "facial",
            "starts_at": "2026-12-15T11:00:00-06:00",
        },
    )
    assert b1["status"] == "booked"
    assert b2["status"] == "booked"
    assert b3["status"] == "error"
    assert b3["error_code"] == "slot_unavailable"

    appt_id = b1["appointment"]["appointment_id"]
    resched = toolset.dispatch(
        "reschedule_appointment",
        {"appointment_id": appt_id, "new_starts_at": "2026-12-15T15:00:00-06:00"},
    )
    assert resched["status"] == "rescheduled"
    assert resched["appointment"]["time"] == "15:00"

    # Cancelación idempotente por ID
    c1 = toolset.dispatch("cancel_appointment", {"appointment_id": appt_id})
    c2 = toolset.dispatch("cancel_appointment", {"appointment_id": appt_id})
    assert c1["status"] == "cancelled"
    assert c2["status"] == "cancelled"
    assert len(toolset.tool_calls) == 9
    assert any(tc.status == ToolCallStatus.FAILED for tc in toolset.tool_calls)
    assert any(tc.status == ToolCallStatus.SUCCEEDED for tc in toolset.tool_calls)


def test_toolset_homonym_disambiguation_never_leaks_other_clients_data() -> None:
    spa = load_spa_config()
    crm = FakeCrmClient(spa, clock=lambda: FIXED_NOW)
    appt_manicure = crm.create_appointment(
        customer_name="Ana García",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=SPA_TZ),
    )
    appt_facial = crm.create_appointment(
        customer_name="Ana García",
        service_code="facial",
        starts_at=datetime(2026, 12, 16, 16, 0, tzinfo=SPA_TZ),
    )

    toolset = SpaToolset(crm=crm, spa=spa, call_id=uuid4(), clock=lambda: FIXED_NOW)

    # 1) Búsqueda solo por nombre: debe pedir desambiguación sin filtrar NINGÚN dato ajeno
    ambiguous = toolset.dispatch("find_appointments", {"customer_name": "Ana García"})
    assert ambiguous["status"] == "needs_disambiguation"
    assert ambiguous["match_count"] == 2
    assert ambiguous["ask_for"] == ["service", "date"]
    serialized = json.dumps(ambiguous, ensure_ascii=False)
    assert appt_manicure.id not in serialized
    assert appt_facial.id not in serialized
    assert "manicure" not in serialized
    assert "facial" not in serialized
    assert "2026-12-15" not in serialized
    assert "2026-12-16" not in serialized

    # 2) Desambiguación por servicio y fecha: devuelve únicamente la cita exacta
    resolved = toolset.dispatch(
        "find_appointments",
        {"customer_name": "Ana García", "service_code": "facial", "date": "2026-12-16"},
    )
    assert resolved["status"] == "found"
    assert resolved["appointment"]["appointment_id"] == appt_facial.id
    assert resolved["appointment"]["service_code"] == "facial"


def test_toolset_transfer_intents_cover_all_three_confirmed_cases() -> None:
    spa = load_spa_config()
    crm = FakeCrmClient(spa, clock=lambda: FIXED_NOW)
    toolset = SpaToolset(crm=crm, spa=spa, call_id=uuid4(), clock=lambda: FIXED_NOW)

    for reason in (
        TransferReason.REFUND,
        TransferReason.EXPLICIT_HUMAN_REQUEST,
        TransferReason.UNRESOLVABLE,
    ):
        res = toolset.dispatch(
            "request_human_transfer",
            {
                "reason": reason.value,
                "context_summary": f"Caso de prueba para {reason.value}",
            },
        )
        assert res["status"] == "transfer_requested"
        assert res["reason"] == reason.value

    invalid = toolset.dispatch(
        "request_human_transfer",
        {"reason": "unknown_reason", "context_summary": "No válido"},
    )
    assert invalid["status"] == "error"
    assert invalid["error_code"] == "invalid_transfer_reason"
    assert [i.reason for i in toolset.transfer_intents] == [
        TransferReason.REFUND,
        TransferReason.EXPLICIT_HUMAN_REQUEST,
        TransferReason.UNRESOLVABLE,
    ]

    tools_schema = toolset.build_pipecat_tools_schema()
    assert len(tools_schema.standard_tools) == 7


def test_call_duration_guard_warns_and_sends_end_frame() -> None:
    async def _run() -> list[Frame]:
        queued: list[Frame] = []

        async def _queue(frame: Frame) -> None:
            queued.append(frame)

        guard = CallDurationGuard(
            max_duration_seconds=0.08,
            warning_lead_seconds=0.03,
            goodbye_delay_seconds=0.02,
            queue_frame=_queue,
        )
        task = guard.start()
        await asyncio.wait_for(task, timeout=2.0)
        assert guard.warned is True
        assert guard.timed_out is True
        return queued

    frames = asyncio.run(_run())
    assert len(frames) == 3
    assert isinstance(frames[0], TTSSpeakFrame)
    assert isinstance(frames[1], TTSSpeakFrame)
    assert isinstance(frames[2], EndFrame)


def test_call_duration_guard_stop_cancels_before_timeout() -> None:
    async def _run() -> list[Frame]:
        queued: list[Frame] = []

        async def _queue(frame: Frame) -> None:
            queued.append(frame)

        guard = CallDurationGuard(
            max_duration_seconds=10.0,
            warning_lead_seconds=3.0,
            queue_frame=_queue,
        )
        guard.start()
        await asyncio.sleep(0.02)
        await guard.stop()
        assert guard.warned is False
        assert guard.timed_out is False
        return queued

    assert asyncio.run(_run()) == []


def test_pipecat_pipeline_records_per_turn_latency_metrics_offline() -> None:
    """Ejecuta un Pipeline real de Pipecat con frames sintéticos sin claves de proveedores."""

    async def _run() -> list[Any]:
        call_id = uuid4()
        t_wall = [1_700_000_000.0]

        def _fake_wall_clock() -> float:
            return t_wall[0]

        recorder = TurnMetricsRecorder(
            call_id=call_id,
            clock=lambda: FIXED_NOW,
            wall_clock=_fake_wall_clock,
        )
        user_proc = UserMetricsProcessor(recorder)
        bot_proc = TurnMetricsProcessor(recorder, capture_user_frames=False)
        pipeline = Pipeline([user_proc, bot_proc])
        task = PipelineTask(pipeline, enable_turn_tracking=False)
        runner = PipelineRunner(handle_sigint=False)

        async def _drive_frames() -> None:
            await asyncio.sleep(0.02)
            await task.queue_frame(VADUserStartedSpeakingFrame())
            await task.queue_frame(UserStartedSpeakingFrame())
            # Persona dejó de hablar a t=1700000000.0; VAD confirma 200 ms después (stop_secs=0.2)
            t_wall[0] = 1_700_000_000.200
            await task.queue_frame(
                VADUserStoppedSpeakingFrame(stop_secs=0.200, timestamp=1_700_000_000.200)
            )
            await asyncio.sleep(0.02)
            # Estrategia de fin de turno libera 450 ms después del silencio real (250 ms tras VAD)
            t_wall[0] = 1_700_000_000.450
            await task.queue_frame(UserStoppedSpeakingFrame())
            await task.queue_frame(
                MetricsFrame(
                    data=[
                        TTFBMetricsData(processor="DeepgramSTTService", value=0.145),
                    ]
                )
            )
            # Deepgram puede finalizar varios segmentos en un solo turno del cliente;
            # deben consolidarse en un único Turn(CALLER).
            await task.queue_frame(
                TranscriptionFrame(
                    text="Hola, quiero agendar un facial",
                    user_id="caller-1",
                    timestamp="2026-12-14T10:00:01Z",
                )
            )
            await task.queue_frame(
                TranscriptionFrame(
                    text="mañana a las once",
                    user_id="caller-1",
                    timestamp="2026-12-14T10:00:02Z",
                )
            )
            await task.queue_frame(
                MetricsFrame(
                    data=[
                        TTFBMetricsData(processor="AnthropicLLMService", value=0.220),
                        TTFAMetricsData(
                            processor="CartesiaTTSService",
                            ttfa=0.180,
                            ttfb=0.160,
                            leading_silence=0.020,
                        ),
                    ]
                )
            )
            # Simula Cartesia: emite AggregatedTextFrame (frase con espacios) + TTSTextFrame
            # (palabras sin espacios); debe guardarse una sola respuesta bien espaciada.
            await task.queue_frame(
                AggregatedTextFrame(
                    text="Con gusto, ¿me indicas tu nombre?", aggregated_by="sentence"
                )
            )
            await task.queue_frame(TTSTextFrame(text="Con", aggregated_by="word"))
            await task.queue_frame(TTSTextFrame(text="gusto,", aggregated_by="word"))
            await task.queue_frame(TTSTextFrame(text="¿me", aggregated_by="word"))
            await task.queue_frame(TTSTextFrame(text="indicas", aggregated_by="word"))
            await task.queue_frame(TTSTextFrame(text="tu", aggregated_by="word"))
            await task.queue_frame(TTSTextFrame(text="nombre?", aggregated_by="word"))
            await asyncio.sleep(0.02)
            t_wall[0] = 1_700_000_000.925  # 925 ms desde silencio real (475 ms tras fin de turno)
            await task.queue_frame(BotStartedSpeakingFrame())
            await task.queue_frame(BotStoppedSpeakingFrame())
            await task.queue_frame(EndFrame())

        driver = asyncio.create_task(_drive_frames())
        await asyncio.wait_for(asyncio.gather(runner.run(task), driver), timeout=5.0)
        return recorder.turns

    turns = asyncio.run(_run())
    assert len(turns) == 2

    caller_turn, agent_turn = turns
    assert caller_turn.speaker == TurnSpeaker.CALLER
    assert caller_turn.stt_ms == 145
    assert caller_turn.transcript == "Hola, quiero agendar un facial mañana a las once"

    assert agent_turn.speaker == TurnSpeaker.AGENT
    assert agent_turn.transcript == "Con gusto, ¿me indicas tu nombre?"
    assert agent_turn.stt_ms == 145
    assert agent_turn.turn_detection_ms == 450
    assert agent_turn.llm_ttft_ms == 220
    assert agent_turn.tts_ttfa_ms == 180
    assert agent_turn.mouth_to_ear_ms == 925


def test_mouth_to_ear_includes_vad_stop_secs_and_turn_detection_wait() -> None:
    """Regresión: boca-a-oído cuenta desde silencio real (timestamp - stop_secs), no UserStopped."""
    t_wall = [2_000_000_000.0]
    recorder = TurnMetricsRecorder(
        call_id=uuid4(),
        clock=lambda: FIXED_NOW,
        wall_clock=lambda: t_wall[0],
    )
    recorder.on_user_started_speaking()
    # Usuario dejó de hablar en t=2_000_000_000.0; VAD confirma tras stop_secs=0.200
    t_wall[0] = 2_000_000_000.200
    recorder.on_vad_user_stopped_speaking(timestamp=2_000_000_000.200, stop_secs=0.200)
    recorder.on_transcription("Hola")
    # SmartTurn espera otros 450 ms -> UserStoppedSpeakingFrame sale a +650 ms del silencio real
    t_wall[0] = 2_000_000_000.650
    recorder.on_user_stopped_speaking()
    # Bot empieza a hablar 450 ms después de UserStopped -> 1100 ms totales desde silencio real
    t_wall[0] = 2_000_000_001.100
    recorder.on_bot_text("Hola, ¿en qué te ayudo?")
    recorder.on_bot_started_speaking()
    agent_turn = recorder.flush_bot_turn()

    assert agent_turn is not None
    # Con el cálculo anterior habría dado 450 ms; el valor real incluye VAD + fin de turno.
    assert agent_turn.turn_detection_ms == 650
    assert agent_turn.mouth_to_ear_ms == 1100


def test_voice_fastapi_app_health_ui_calls_and_missing_keys_503() -> None:
    settings = VoiceAgentSettings.from_env({})
    app = create_voice_app(settings=settings)

    with TestClient(app) as client:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert "Recepcionista del Spa" in html_resp.text

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        body = health_resp.json()
        assert body["status"] == "ok"
        assert body["crm_backend"] == "FakeCrmClient"
        assert "DEEPGRAM_API_KEY" in body["missing_keys"]

        assert client.get("/api/calls").json() == []
        assert client.get(f"/api/calls/{uuid4()}").status_code == 404

        offer_resp = client.post("/api/offer", json={"sdp": "v=0", "type": "offer"})
        assert offer_resp.status_code == 503
        assert "DEEPGRAM_API_KEY" in offer_resp.json()["detail"]


def test_voice_call_store_falls_back_to_memory_when_postgres_is_unreachable() -> None:
    """Sin Docker/Postgres encendido, la llamada continúa en memoria sin fallar."""
    store = VoiceCallStore(
        database_url="postgresql://voice_agent:voice_agent@127.0.0.1:1/voice_ai_agent?connect_timeout=1"
    )
    call_id = uuid4()
    call = store.start_call(call_id=call_id, started_at=FIXED_NOW)
    assert call.status == CallStatus.ANSWERED
    recorder = TurnMetricsRecorder(call_id=call_id, clock=lambda: FIXED_NOW, on_turn=store.add_turn)
    recorder.on_transcription("Hola")
    recorder.flush_user_turn()
    ended = store.end_call(call_id=call_id, ended_at=FIXED_NOW + timedelta(seconds=5))
    assert ended is not None
    assert ended.status == CallStatus.ENDED
    snap = store.get_snapshot(call_id)
    assert snap is not None
    assert len(snap.turns) == 1


def test_voice_call_store_persists_calls_turns_and_tool_calls_in_postgres() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        pytest.skip("DATABASE_URL no está definido; se omite prueba de Postgres para F3.")

    schema = f"test_f3_{uuid4().hex[:12]}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')

    isolated_url = _url_with_search_path(database_url, schema)
    try:
        apply_migrations(isolated_url)
        store = VoiceCallStore(database_url=isolated_url)
        spa = load_spa_config()
        crm = FakeCrmClient(spa, clock=lambda: FIXED_NOW)
        call_id = uuid4()

        store.start_call(call_id=call_id, started_at=FIXED_NOW)
        recorder = TurnMetricsRecorder(
            call_id=call_id,
            clock=lambda: FIXED_NOW,
            on_turn=store.add_turn,
        )
        recorder.on_transcription("Quiero un facial")
        recorder.on_bot_text("Perfecto, reviso disponibilidad.")
        recorder.flush_bot_turn()

        toolset = SpaToolset(
            crm=crm,
            spa=spa,
            call_id=call_id,
            clock=lambda: FIXED_NOW,
            on_tool_call=store.add_tool_call,
            on_transfer_intent=store.add_transfer_intent,
        )
        toolset.dispatch("list_services", {})
        store.end_call(call_id=call_id, ended_at=FIXED_NOW + timedelta(seconds=42))

        with psycopg.connect(isolated_url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT source, status, duration_seconds FROM calls WHERE id = %s", (call_id,)
            )
            assert cur.fetchone() == (CallSource.BROWSER_AGENT.value, CallStatus.ENDED.value, 42)
            cur.execute("SELECT COUNT(*) FROM turns WHERE call_id = %s", (call_id,))
            assert cur.fetchone() == (2,)
            cur.execute("SELECT COUNT(*) FROM tool_calls WHERE call_id = %s", (call_id,))
            assert cur.fetchone() == (1,)
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.mark.parametrize("thinking_mode", ["disabled", "adaptive"])
def test_create_anthropic_llm_builds_request_params_for_disabled_and_adaptive(
    thinking_mode: str,
) -> None:
    """Regresión: create_anthropic_llm arma la petición con ThinkingConfig sin red ni claves."""
    from pipecat.frames.frames import ErrorFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.frame_processor import FrameDirection

    from voice_ai_agent.voice.pipeline import create_anthropic_llm

    settings = VoiceAgentSettings(
        anthropic_api_key="sk-ant-test-offline-only",
        anthropic_thinking=thinking_mode,
        anthropic_effort="low",
    )
    llm = create_anthropic_llm(settings)

    captured_params: list[dict[str, Any]] = []
    pushed_frames: list[Any] = []

    class _EmptyStream:
        def __aiter__(self) -> _EmptyStream:
            return self

        async def __anext__(self) -> Any:
            raise StopAsyncIteration

    async def _fake_create(**kwargs: Any) -> _EmptyStream:
        captured_params.append(kwargs)
        return _EmptyStream()

    async def _capture_push_frame(
        frame: Any,
        direction: FrameDirection = FrameDirection.DOWNSTREAM,
    ) -> None:
        _ = direction
        pushed_frames.append(frame)

    llm._client.beta.messages.create = _fake_create  # type: ignore[method-assign]
    llm.push_frame = _capture_push_frame  # type: ignore[method-assign]

    context = LLMContext(
        messages=[
            {"role": "system", "content": "Eres la recepcionista del spa."},
            {"role": "user", "content": "Quiero un facial mañana a las 11."},
        ]
    )

    asyncio.run(llm._process_context(context))

    error_frames = [f for f in pushed_frames if isinstance(f, ErrorFrame)]
    assert error_frames == [], f"Se emitieron ErrorFrame inesperados: {error_frames}"
    assert len(captured_params) == 1
    params = captured_params[0]
    assert params["model"] == settings.anthropic_model
    assert params["thinking"] == {"type": thinking_mode}
    assert params["output_config"] == {"effort": "low"}


def test_pipeline_error_frame_recorded_as_sanitized_system_turn() -> None:
    """Un ErrorFrame del pipeline queda visible como turno `system` sin filtrar claves."""
    from pipecat.frames.frames import EndFrame, TextFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineTask
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from voice_ai_agent.voice.pipeline import attach_pipeline_error_recorder

    fake_secret = "dg-super-secret-value-987654"

    class _FailingLLMStub(FrameProcessor):
        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, TextFrame):
                await self.push_error(
                    f"LLM error con {fake_secret}, sk-ant-api03-abcdef123456 y Bearer tok_xyz987"
                )
            await self.push_frame(frame, direction)

    recorder = TurnMetricsRecorder(call_id=uuid4(), clock=lambda: FIXED_NOW)

    async def _run() -> None:
        pipeline = Pipeline([_FailingLLMStub(name="AnthropicLLMService#test")])
        task = PipelineTask(pipeline, enable_turn_tracking=False)
        attach_pipeline_error_recorder(task, recorder, secrets=(fake_secret,))
        runner = PipelineRunner(handle_sigint=False)

        async def _drive() -> None:
            await asyncio.sleep(0.02)
            await task.queue_frame(TextFrame(text="disparar"))
            await asyncio.sleep(0.05)
            await task.queue_frame(EndFrame())

        driver = asyncio.create_task(_drive())
        await asyncio.wait_for(asyncio.gather(runner.run(task), driver), timeout=5.0)

    asyncio.run(_run())

    assert len(recorder.turns) == 1
    err_turn = recorder.turns[0]
    assert err_turn.speaker == TurnSpeaker.SYSTEM
    assert "AnthropicLLMService#test" in err_turn.transcript
    assert fake_secret not in err_turn.transcript
    assert "sk-ant-api03-abcdef123456" not in err_turn.transcript
    assert "tok_xyz987" not in err_turn.transcript
    assert "[REDACTED]" in err_turn.transcript
