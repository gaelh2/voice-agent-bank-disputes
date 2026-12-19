"""Carril A (F3) — Agente de voz en el navegador con Pipecat y SmallWebRTC."""

from voice_ai_agent.voice.config import VoiceAgentSettings
from voice_ai_agent.voice.prompt import (
    build_disclosure_greeting,
    build_receptionist_system_prompt,
)
from voice_ai_agent.voice.tools import SpaToolset, TransferIntent, TransferReason

__all__ = [
    "SpaToolset",
    "TransferIntent",
    "TransferReason",
    "VoiceAgentSettings",
    "build_disclosure_greeting",
    "build_receptionist_system_prompt",
]
