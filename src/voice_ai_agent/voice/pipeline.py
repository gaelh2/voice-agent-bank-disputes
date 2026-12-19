"""Pipeline Pipecat del Carril A (SmallWebRTC + Deepgram + Claude + Cartesia)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import ErrorFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

from voice_ai_agent.config import SpaConfig
from voice_ai_agent.crm import CrmClient
from voice_ai_agent.voice.config import VoiceAgentSettings
from voice_ai_agent.voice.duration_guard import CallDurationGuard
from voice_ai_agent.voice.metrics import (
    TurnMetricsProcessor,
    TurnMetricsRecorder,
    UserMetricsProcessor,
    format_pipeline_error_turn,
)
from voice_ai_agent.voice.prompt import (
    build_disclosure_greeting,
    build_receptionist_system_prompt,
)
from voice_ai_agent.voice.store import VoiceCallStore
from voice_ai_agent.voice.tools import SpaToolset


def create_deepgram_stt(settings: VoiceAgentSettings) -> DeepgramSTTService:
    """Construye Deepgram STT (`nova-3` en `es-419` por defecto, ADR 0005)."""
    return DeepgramSTTService(
        api_key=settings.deepgram_api_key,
        settings=DeepgramSTTService.Settings(
            model=settings.deepgram_model,
            language=settings.deepgram_language,
            punctuate=True,
            smart_format=True,
            interim_results=True,
        ),
    )


def create_anthropic_llm(settings: VoiceAgentSettings) -> AnthropicLLMService:
    """Construye Claude LLM (`claude-haiku-5-5`, thinking disabled, effort low, ADR 0004)."""
    return AnthropicLLMService(
        api_key=settings.anthropic_api_key,
        settings=AnthropicLLMService.Settings(
            model=settings.anthropic_model,
            thinking=AnthropicLLMService.ThinkingConfig(type=settings.anthropic_thinking),
            effort=settings.anthropic_effort,
            enable_prompt_caching=True,
        ),
    )


def attach_pipeline_error_recorder(
    task: PipelineTask,
    recorder: TurnMetricsRecorder,
    *,
    secrets: Iterable[str] = (),
) -> None:
    """Registra cada `ErrorFrame` del pipeline como turno `system` saneado visible en la UI."""
    secret_tuple = tuple(secrets)

    async def _on_pipeline_error(_task: Any, frame: ErrorFrame) -> None:
        recorder.record_system_turn(format_pipeline_error_turn(frame, secrets=secret_tuple))

    task.add_event_handler("on_pipeline_error", _on_pipeline_error)


def create_cartesia_tts(settings: VoiceAgentSettings) -> CartesiaTTSService:
    """Construye Cartesia Sonic TTS (voz de español de México configurada en `.env`, ADR 0005)."""
    return CartesiaTTSService(
        api_key=settings.cartesia_api_key,
        settings=CartesiaTTSService.Settings(
            model=settings.cartesia_model,
            voice=settings.cartesia_voice_id,
            language=settings.cartesia_language,
        ),
    )


async def run_webrtc_call(
    *,
    webrtc_connection: SmallWebRTCConnection,
    settings: VoiceAgentSettings,
    spa: SpaConfig,
    crm: CrmClient,
    store: VoiceCallStore,
    call_id: UUID | None = None,
) -> UUID:
    """Ejecuta una llamada completa de recepcionista del spa sobre `SmallWebRTCTransport`."""
    settings.require_provider_keys()
    active_call_id = call_id or uuid4()

    transport = SmallWebRTCTransport(
        webrtc_connection=webrtc_connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        ),
    )

    stt = create_deepgram_stt(settings)
    llm = create_anthropic_llm(settings)
    tts = create_cartesia_tts(settings)

    toolset = SpaToolset(
        crm=crm,
        spa=spa,
        call_id=active_call_id,
        on_tool_call=store.add_tool_call,
        on_transfer_intent=store.add_transfer_intent,
    )
    toolset.register_on_llm(llm)

    recorder = TurnMetricsRecorder(
        call_id=active_call_id,
        on_turn=store.add_turn,
    )
    user_metrics_processor = UserMetricsProcessor(recorder)
    metrics_processor = TurnMetricsProcessor(recorder, capture_user_frames=False)

    system_prompt = build_receptionist_system_prompt(spa, current_time=datetime.now(tz=UTC))
    greeting = build_disclosure_greeting(spa)
    context = LLMContext(
        messages=[{"role": "system", "content": system_prompt}],
        tools=toolset.build_pipecat_tools_schema(),
    )
    context_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_metrics_processor,
            context_aggregator.user(),
            llm,
            tts,
            metrics_processor,
            transport.output(),
            context_aggregator.assistant(),
        ]
    )

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )
    attach_pipeline_error_recorder(
        task,
        recorder,
        secrets=(
            settings.deepgram_api_key,
            settings.anthropic_api_key,
            settings.cartesia_api_key,
        ),
    )

    def _record_warning() -> None:
        recorder.record_system_turn("Aviso de tope de duración enviado al cliente.")

    def _record_timeout() -> None:
        recorder.record_system_turn("Límite MAX_CALL_DURATION_SECONDS alcanzado; cerrando sesión.")

    duration_guard = CallDurationGuard(
        max_duration_seconds=float(settings.max_call_duration_seconds),
        warning_lead_seconds=float(settings.duration_warning_lead_seconds),
        queue_frame=task.queue_frame,
        on_warning=_record_warning,
        on_timeout=_record_timeout,
    )

    store.start_call(call_id=active_call_id)

    async def _on_client_connected(_transport: Any, _connection: Any) -> None:
        duration_guard.start()
        recorder.record_system_turn(greeting)
        await task.queue_frame(TTSSpeakFrame(text=greeting))

    async def _on_client_disconnected(_transport: Any, _connection: Any) -> None:
        await duration_guard.stop()
        await task.cancel()

    transport.add_event_handler("on_client_connected", _on_client_connected)
    transport.add_event_handler("on_client_disconnected", _on_client_disconnected)

    runner = PipelineRunner(handle_sigint=False)
    try:
        await runner.run(task)
    except asyncio.CancelledError:
        raise
    finally:
        await duration_guard.stop()
        recorder.flush_user_turn()
        recorder.flush_bot_turn()
        store.end_call(
            call_id=active_call_id,
            duration_limit_reached=duration_guard.timed_out,
        )

    return active_call_id
