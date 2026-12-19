"""Voz del agente: Cartesia o, de respaldo, Deepgram Aura, según `BANK_TTS`.

Cambiar de proveedor no toca la conversación: es la ventaja de la cascada (ADR 0002 y 0005).
"""

from __future__ import annotations

import os

import numpy as np
from pipecat.frames.frames import Frame, TTSAudioRawFrame, TTSStartedFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.services.tts_service import TTSService

from voice_ai_agent.voice.config import VoiceAgentSettings
from voice_ai_agent.voice.pipeline import create_cartesia_tts

_DEFAULT_AURA_VOICE = "aura-2-estrella-es"
_SILENCE_LEVEL = 300  # de 32,767


def create_aura_tts(settings: VoiceAgentSettings) -> TTSService:
    """Voz de español de México de Deepgram, con la misma clave que la transcripción."""
    return DeepgramTTSService(
        api_key=settings.deepgram_api_key,
        settings=DeepgramTTSService.Settings(
            voice=os.environ.get("AURA_VOICE", _DEFAULT_AURA_VOICE)
        ),
        # Las métricas reconocen la etapa por el nombre; con "Deepgram" la tomarían por STT.
        name="AuraTTS",
    )


def create_tts(settings: VoiceAgentSettings) -> TTSService:
    provider = os.environ.get("BANK_TTS", "cartesia").strip().lower()
    if provider == "cartesia":
        return create_cartesia_tts(settings)
    if provider == "deepgram":
        return create_aura_tts(settings)
    raise ValueError("BANK_TTS debe ser 'cartesia' o 'deepgram'.")


class LeadingSilenceTrimmer(FrameProcessor):
    """Quita el silencio con el que empieza cada respuesta de voz.

    Aura-2 en español llega con 0.4 a 1.2 s de silencio inicial. La persona lo percibe como
    espera y las métricas lo contarían como si el agente ya estuviera hablando.
    """

    def __init__(self) -> None:
        super().__init__()
        self._waiting_for_sound = False

    def trim(self, audio: bytes) -> bytes:
        samples = np.frombuffer(audio, dtype=np.int16)
        loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > _SILENCE_LEVEL)
        if loud.size == 0:
            return b""
        self._waiting_for_sound = False
        return samples[loud[0] :].tobytes()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSStartedFrame):
            self._waiting_for_sound = True
        elif isinstance(frame, TTSAudioRawFrame) and self._waiting_for_sound:
            frame.audio = self.trim(frame.audio)
            frame.num_frames = len(frame.audio) // (frame.num_channels * 2)
            if not frame.audio:
                return
        await self.push_frame(frame, direction)
