"""Servidor de la demo bancaria. Puerto 7861 para poder correr junto al spa (7860).

python -m voice_ai_agent.bank.app
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)

from voice_ai_agent.bank.data import load_demo_bank
from voice_ai_agent.bank.latency import latency_summary
from voice_ai_agent.bank.pipeline import run_bank_call
from voice_ai_agent.bank.tools import BankToolset
from voice_ai_agent.voice.app import WebRTCOfferPayload
from voice_ai_agent.voice.config import MissingProviderKeysError, VoiceAgentSettings
from voice_ai_agent.voice.store import VoiceCallStore

_STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def create_bank_app(settings: VoiceAgentSettings) -> FastAPI:
    # Sin base de datos a propósito: las conversaciones bancarias solo viven en memoria.
    store = VoiceCallStore()
    toolsets: dict[UUID, BankToolset] = {}
    handler = SmallWebRTCRequestHandler()
    tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            for task in list(tasks):
                task.cancel()
            await handler.close()  # type: ignore[no-untyped-call]

    app = FastAPI(title="Demo de aclaraciones bancarias", lifespan=_lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(_STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "scenario": "bank_disputes",
            "missing_keys": settings.missing_provider_keys(),
            "max_call_duration_seconds": settings.max_call_duration_seconds,
        }

    @app.get("/api/demo-data")
    async def demo_data() -> dict[str, Any]:
        bank = load_demo_bank(now=datetime.now(tz=UTC))
        return {
            "customer": bank.customer.model_dump(mode="json"),
            "charges": [c.model_dump(mode="json") for c in bank.charges],
        }

    @app.get("/api/calls/latest")
    async def latest_call() -> dict[str, Any]:
        snapshots = store.list_snapshots()
        if not snapshots:
            return {"call": None}
        latest = snapshots[-1]
        return {
            **latest.model_dump(mode="json"),
            "panel": toolsets[latest.call.id].case_panel(),
        }

    @app.get("/api/latency")
    async def latency() -> dict[str, Any]:
        snapshots = store.list_snapshots()
        summary = latency_summary(t for s in snapshots for t in s.turns)
        return {"calls": len(snapshots), **summary}

    @app.post("/api/offer")
    async def offer(payload: WebRTCOfferPayload) -> dict[str, str]:
        try:
            settings.require_provider_keys()
        except MissingProviderKeysError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

        async def _on_connection(connection: SmallWebRTCConnection) -> None:
            # Banco nuevo en cada llamada: la demo siempre empieza sin casos abiertos.
            call_id = uuid4()
            bank = load_demo_bank(now=datetime.now(tz=UTC))
            toolset = BankToolset(bank=bank, call_id=call_id, on_tool_call=store.add_tool_call)
            toolsets[call_id] = toolset
            task = asyncio.create_task(
                run_bank_call(
                    webrtc_connection=connection,
                    settings=settings,
                    bank=bank,
                    toolset=toolset,
                    store=store,
                    call_id=call_id,
                )
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        answer = await handler.handle_web_request(
            request=SmallWebRTCRequest(
                sdp=payload.sdp,
                type=payload.type,
                pc_id=payload.pc_id,
                restart_pc=payload.restart_pc,
            ),
            webrtc_connection_callback=_on_connection,
        )
        if answer is None:
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR, "No se pudo establecer la llamada."
            )
        return answer

    return app


def main() -> None:
    # VOICE_ENV_FILE permite leer el .env de la carpeta principal sin copiar las claves.
    load_dotenv(os.environ.get("VOICE_ENV_FILE") or None)
    settings = VoiceAgentSettings.from_env()
    port = int(os.environ.get("BANK_AGENT_PORT", "7861"))
    uvicorn.run(create_bank_app(settings), host=settings.host, port=port)


if __name__ == "__main__":
    main()
