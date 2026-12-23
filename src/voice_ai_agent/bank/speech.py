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

_VOICE_DEFAULTS = {
    "es-MX": {
        "deepgram_language": "es-419",
        "cartesia_language": "es",
        "aura_voice": "aura-2-estrella-es",
        "voice_env": "CARTESIA_VOICE_ID_ES",
        "aura_env": "AURA_VOICE_ES",
    },
    "en-US": {
        "deepgram_language": "en-US",
        "cartesia_language": "en",
        "aura_voice": "aura-2-thalia-en",
        "voice_env": "CARTESIA_VOICE_ID_EN",
        "aura_env": "AURA_VOICE_EN",
    },
}
_SILENCE_LEVEL = 300  # de 32,767


def localized_voice_settings(settings: VoiceAgentSettings, language: str) -> VoiceAgentSettings:
    """Aplica idioma STT/TTS y voz específica de la demo sin afectar el resto del pipeline."""
    defaults = _VOICE_DEFAULTS["en-US" if language.startswith("en") else "es-MX"]
    specific_voice = os.environ.get(str(defaults["voice_env"]), "").strip()
    family = "en" if language.startswith("en") else "es"
    specific_deepgram = os.environ.get(f"DEEPGRAM_LANGUAGE_{family.upper()}", "").strip()
    specific_cartesia = os.environ.get(f"CARTESIA_LANGUAGE_{family.upper()}", "").strip()
    update: dict[str, str] = {
        "deepgram_language": (
            specific_deepgram
            or (
                settings.deepgram_language
                if settings.deepgram_language.lower().startswith(family)
                else str(defaults["deepgram_language"])
            )
        ),
        "cartesia_language": (
            specific_cartesia
            or (
                settings.cartesia_language
                if settings.cartesia_language.lower().startswith(family)
                else str(defaults["cartesia_language"])
            )
        ),
    }
    if specific_voice:
        update["cartesia_voice_id"] = specific_voice
    return settings.model_copy(update=update)


def create_aura_tts(settings: VoiceAgentSettings, *, language: str = "es-MX") -> TTSService:
    """Voz Aura acorde al idioma de la demo, con la misma clave que la transcripción."""
    defaults = _VOICE_DEFAULTS["en-US" if language.startswith("en") else "es-MX"]
    voice = (
        os.environ.get(str(defaults["aura_env"]))
        or os.environ.get("AURA_VOICE")
        or str(defaults["aura_voice"])
    )
    return DeepgramTTSService(
        api_key=settings.deepgram_api_key,
        settings=DeepgramTTSService.Settings(voice=voice),
        # Las métricas reconocen la etapa por el nombre; con "Deepgram" la tomarían por STT.
        name="AuraTTS",
    )


def create_tts(settings: VoiceAgentSettings, *, language: str = "es-MX") -> TTSService:
    provider = os.environ.get("BANK_TTS", "cartesia").strip().lower()
    if provider == "cartesia":
        return create_cartesia_tts(settings)
    if provider == "deepgram":
        return create_aura_tts(settings, language=language)
    raise ValueError("BANK_TTS debe ser 'cartesia' o 'deepgram'.")


class LeadingSilenceTrimmer(FrameProcessor):
    """Quita el silencio con el que empieza cada respuesta de voz.

    Aura-2 llega con 0.4 a 1.2 s de silencio inicial. La persona lo percibe como espera y las
    métricas lo contarían como si el agente ya estuviera hablando.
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
