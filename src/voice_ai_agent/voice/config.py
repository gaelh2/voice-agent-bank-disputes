"""Configuración del agente de voz (Carril A / F3) cargada desde variables de entorno.

Las claves de proveedores (Deepgram, Anthropic, Cartesia) son opcionales al construir
la configuración para que pruebas y CI corran sin claves; se validan únicamente al
iniciar una llamada real desde el navegador.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MissingProviderKeysError(RuntimeError):
    """Faltan variables de entorno requeridas para iniciar una llamada real."""

    def __init__(self, missing_keys: list[str]) -> None:
        self.missing_keys = tuple(missing_keys)
        joined = ", ".join(missing_keys)
        super().__init__(
            f"Faltan variables de entorno para iniciar la llamada real: {joined}. "
            "Configúralas en tu archivo .env local (ver .env.example)."
        )


class VoiceAgentSettings(BaseModel):
    """Parámetros del pipeline de voz Pipecat + SmallWebRTC (ADRs 0003–0005)."""

    model_config = ConfigDict(frozen=True)

    deepgram_api_key: str = ""
    anthropic_api_key: str = ""
    cartesia_api_key: str = ""

    deepgram_model: str = "nova-3"
    deepgram_language: str = "es-419"

    anthropic_model: str = "claude-haiku-5-5"
    anthropic_thinking: Literal["disabled", "adaptive"] = "disabled"
    anthropic_effort: Literal["low", "medium", "high"] = "low"

    cartesia_model: str = "sonic-3.6"
    cartesia_voice_id: str = ""
    cartesia_language: str = "es"

    max_call_duration_seconds: int = Field(default=300, ge=1, le=3600)
    duration_warning_lead_seconds: int = Field(default=30, ge=0, le=300)

    spa_config_path: str | None = None
    database_url: str | None = None
    host: str = "127.0.0.1"
    port: int = Field(default=7860, ge=1, le=65535)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> VoiceAgentSettings:
        """Construye la configuración leyendo `os.environ` o un diccionario de prueba."""
        source = os.environ if env is None else env
        thinking_raw = source.get("ANTHROPIC_THINKING", "disabled").strip().lower()
        thinking: Literal["disabled", "adaptive"] = (
            "adaptive" if thinking_raw == "adaptive" else "disabled"
        )
        effort_raw = source.get("ANTHROPIC_EFFORT", "low").strip().lower()
        effort: Literal["low", "medium", "high"]
        if effort_raw == "medium":
            effort = "medium"
        elif effort_raw == "high":
            effort = "high"
        else:
            effort = "low"

        max_duration_raw = source.get("MAX_CALL_DURATION_SECONDS", "300").strip()
        port_raw = source.get("VOICE_AGENT_PORT", "7860").strip()

        return cls(
            deepgram_api_key=source.get("DEEPGRAM_API_KEY", "").strip(),
            anthropic_api_key=source.get("ANTHROPIC_API_KEY", "").strip(),
            cartesia_api_key=source.get("CARTESIA_API_KEY", "").strip(),
            deepgram_model=source.get("DEEPGRAM_MODEL", "nova-3").strip() or "nova-3",
            deepgram_language=source.get("DEEPGRAM_LANGUAGE", "es-419").strip() or "es-419",
            anthropic_model=(
                source.get("ANTHROPIC_MODEL", "claude-haiku-5-5").strip() or "claude-haiku-5-5"
            ),
            anthropic_thinking=thinking,
            anthropic_effort=effort,
            cartesia_model=source.get("CARTESIA_MODEL", "sonic-3.6").strip() or "sonic-3.6",
            cartesia_voice_id=source.get("CARTESIA_VOICE_ID", "").strip(),
            cartesia_language=source.get("CARTESIA_LANGUAGE", "es").strip() or "es",
            max_call_duration_seconds=int(max_duration_raw) if max_duration_raw else 300,
            spa_config_path=source.get("SPA_CONFIG_PATH", "").strip() or None,
            database_url=source.get("DATABASE_URL", "").strip() or None,
            host=source.get("VOICE_AGENT_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(port_raw) if port_raw else 7860,
        )

    def missing_provider_keys(self) -> list[str]:
        """Devuelve los nombres de las claves faltantes (nunca sus valores)."""
        required = (
            ("DEEPGRAM_API_KEY", self.deepgram_api_key),
            ("ANTHROPIC_API_KEY", self.anthropic_api_key),
            ("CARTESIA_API_KEY", self.cartesia_api_key),
            ("CARTESIA_VOICE_ID", self.cartesia_voice_id),
        )
        return [name for name, value in required if not value]

    def require_provider_keys(self) -> None:
        """Lanza MissingProviderKeysError si falta alguna credencial para llamada real."""
        missing = self.missing_provider_keys()
        if missing:
            raise MissingProviderKeysError(missing)

    def provider_status(self) -> dict[str, bool]:
        """Estado booleano de credenciales para `/health` sin exponer valores."""
        return {
            "deepgram_configured": bool(self.deepgram_api_key),
            "anthropic_configured": bool(self.anthropic_api_key),
            "cartesia_configured": bool(self.cartesia_api_key),
            "cartesia_voice_configured": bool(self.cartesia_voice_id),
        }
