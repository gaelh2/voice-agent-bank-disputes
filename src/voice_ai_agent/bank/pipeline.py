"""Llamada de aclaraciones: mismas piezas de audio que el spa, otro prompt y otras herramientas."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

from voice_ai_agent.bank.data import DemoBank
from voice_ai_agent.bank.prompt import (
    build_bank_duration_limit_message,
    build_bank_duration_warning_message,
    build_bank_greeting,
    build_bank_system_prompt,
)
from voice_ai_agent.bank.speech import LeadingSilenceTrimmer, create_tts, localized_voice_settings
from voice_ai_agent.bank.tools import BankToolset
from voice_ai_agent.voice.config import VoiceAgentSettings
from voice_ai_agent.voice.duration_guard import CallDurationGuard
from voice_ai_agent.voice.metrics import (
    TurnMetricsProcessor,
    TurnMetricsRecorder,
    UserMetricsProcessor,
)
from voice_ai_agent.voice.pipeline import (
    attach_pipeline_error_recorder,
    create_anthropic_llm,
    create_deepgram_stt,
)
from voice_ai_agent.voice.store import VoiceCallStore

# Aquí la gente dicta datos con pausas ("termina en 4821... y nací el..."). Con los 0.2 s
# normales, cada pausa cortaba la respuesta. Esperar más agrega unos 0.3 s por turno.
_PAUSE_SECS = 0.5


async def run_bank_call(
    *,
    webrtc_connection: SmallWebRTCConnection,
    settings: VoiceAgentSettings,
    bank: DemoBank,
    toolset: BankToolset,
    store: VoiceCallStore,
    call_id: UUID,
) -> None:
    """Atiende una llamada completa desde el navegador."""
    settings = localized_voice_settings(settings, bank.language)
    transport = SmallWebRTCTransport(
        webrtc_connection=webrtc_connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    llm = create_anthropic_llm(settings)
    toolset.register_on_llm(llm)
    recorder = TurnMetricsRecorder(call_id=call_id, on_turn=store.add_turn)

    context = LLMContext(
        messages=[
            {
                "role": "system",
                "content": build_bank_system_prompt(bank, now=datetime.now(tz=UTC)),
            }
        ],
        tools=toolset.build_tools_schema(),
    )
    aggregators = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=_PAUSE_SECS))
        ),
    )
    task = PipelineTask(
        Pipeline(
            [
                transport.input(),
                create_deepgram_stt(settings),
                UserMetricsProcessor(recorder),
                aggregators.user(),
                llm,
                create_tts(settings, language=bank.language),
                LeadingSilenceTrimmer(),
                TurnMetricsProcessor(recorder, capture_user_frames=False),
                transport.output(),
                aggregators.assistant(),
            ]
        ),
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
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
    guard = CallDurationGuard(
        max_duration_seconds=float(settings.max_call_duration_seconds),
        warning_lead_seconds=float(settings.duration_warning_lead_seconds),
        queue_frame=task.queue_frame,
        warning_message_builder=lambda seconds: build_bank_duration_warning_message(bank, seconds),
        limit_message_builder=lambda: build_bank_duration_limit_message(bank),
    )
    store.start_call(call_id=call_id)

    async def _on_connected(_transport: Any, _connection: Any) -> None:
        guard.start()
        await task.queue_frame(TTSSpeakFrame(text=build_bank_greeting(bank)))

    async def _on_disconnected(_transport: Any, _connection: Any) -> None:
        await guard.stop()
        await task.cancel()

    transport.add_event_handler("on_client_connected", _on_connected)
    transport.add_event_handler("on_client_disconnected", _on_disconnected)

    try:
        await PipelineRunner(handle_sigint=False).run(task)
    finally:
        await guard.stop()
        recorder.flush_user_turn()
        recorder.flush_bot_turn()
        store.end_call(call_id=call_id, duration_limit_reached=guard.timed_out)
