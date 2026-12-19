"""Servidor FastAPI del Carril A (F3): interfaz web, señalización SmallWebRTC y métricas.

Arranque local en Windows (PowerShell):
    python -m voice_ai_agent.voice.app
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pydantic import BaseModel

from voice_ai_agent.config import SpaConfig, load_spa_config
from voice_ai_agent.crm import CrmClient, FakeCrmClient
from voice_ai_agent.voice.config import MissingProviderKeysError, VoiceAgentSettings
from voice_ai_agent.voice.pipeline import run_webrtc_call
from voice_ai_agent.voice.store import VoiceCallStore

_STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class WebRTCOfferPayload(BaseModel):
    """Oferta SDP enviada por el navegador al endpoint `/api/offer`."""

    sdp: str
    type: str
    pc_id: str | None = None
    restart_pc: bool | None = None


def create_voice_app(
    *,
    settings: VoiceAgentSettings | None = None,
    spa: SpaConfig | None = None,
    crm: CrmClient | None = None,
    store: VoiceCallStore | None = None,
) -> FastAPI:
    """Construye la aplicación FastAPI del agente de voz en el navegador (F3)."""
    resolved_settings = settings or VoiceAgentSettings.from_env()
    resolved_spa = spa or load_spa_config(resolved_settings.spa_config_path)
    resolved_crm: CrmClient = crm or FakeCrmClient(resolved_spa)
    resolved_store = store or VoiceCallStore(database_url=resolved_settings.database_url)
    webrtc_handler = SmallWebRTCRequestHandler()
    background_tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            for bg_task in list(background_tasks):
                bg_task.cancel()
            await webrtc_handler.close()  # type: ignore[no-untyped-call]

    app = FastAPI(
        title="Voice AI Agent — Carril A (F3)",
        version="0.1.0",
        lifespan=_lifespan,
    )

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(content=_STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "crm_backend": type(resolved_crm).__name__,
            "business_name": resolved_spa.business_name,
            "max_call_duration_seconds": resolved_settings.max_call_duration_seconds,
            "provider_status": resolved_settings.provider_status(),
            "missing_keys": resolved_settings.missing_provider_keys(),
        }

    @app.get("/api/calls")
    async def list_calls() -> list[dict[str, Any]]:
        return [snap.model_dump(mode="json") for snap in resolved_store.list_snapshots()]

    @app.get("/api/calls/{call_id}")
    async def get_call(call_id: UUID) -> dict[str, Any]:
        snap = resolved_store.get_snapshot(call_id)
        if snap is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Llamada no encontrada.",
            )
        return snap.model_dump(mode="json")

    @app.post("/api/offer")
    async def offer(payload: WebRTCOfferPayload) -> dict[str, str]:
        try:
            resolved_settings.require_provider_keys()
        except MissingProviderKeysError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

        async def _on_connection(connection: SmallWebRTCConnection) -> None:
            bg = asyncio.create_task(
                run_webrtc_call(
                    webrtc_connection=connection,
                    settings=resolved_settings,
                    spa=resolved_spa,
                    crm=resolved_crm,
                    store=resolved_store,
                )
            )
            background_tasks.add(bg)
            bg.add_done_callback(background_tasks.discard)

        request = SmallWebRTCRequest(
            sdp=payload.sdp,
            type=payload.type,
            pc_id=payload.pc_id,
            restart_pc=payload.restart_pc,
        )
        answer = await webrtc_handler.handle_web_request(
            request=request,
            webrtc_connection_callback=_on_connection,
        )
        if answer is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="No se generó respuesta SDP para la conexión WebRTC.",
            )
        return answer

    return app


def main() -> None:
    """Punto de entrada CLI: carga `.env` local (si existe) y levanta Uvicorn."""
    load_dotenv()
    settings = VoiceAgentSettings.from_env()
    app = create_voice_app(settings=settings)
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
