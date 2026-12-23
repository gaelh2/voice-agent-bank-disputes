"""Guarda de duración máxima por llamada (`MAX_CALL_DURATION_SECONDS`).

Avisa antes de vencer el tope (por defecto 30 s antes, es decir a los 4:30 de 5:00)
y cierra automáticamente la sesión WebRTC con `EndFrame` al llegar al límite para
evitar sesiones colgadas que consuman créditos de Cartesia.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import EndFrame, Frame, TTSSpeakFrame

from voice_ai_agent.voice.prompt import (
    build_duration_limit_message,
    build_duration_warning_message,
)


class CallDurationGuard:
    """Temporizador cancelable que encola aviso y cierre automático en una sesión."""

    def __init__(
        self,
        *,
        max_duration_seconds: float,
        warning_lead_seconds: float = 30.0,
        goodbye_delay_seconds: float = 4.0,
        queue_frame: Callable[[Frame], Awaitable[None]],
        on_warning: Callable[[], None] | None = None,
        on_timeout: Callable[[], None] | None = None,
        warning_message_builder: Callable[[int], str] = build_duration_warning_message,
        limit_message_builder: Callable[[], str] = build_duration_limit_message,
    ) -> None:
        if max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds debe ser mayor a 0")
        self.max_duration_seconds = max_duration_seconds
        self.warning_lead_seconds = max(0.0, warning_lead_seconds)
        self.goodbye_delay_seconds = max(0.0, goodbye_delay_seconds)
        self._queue_frame = queue_frame
        self._on_warning = on_warning
        self._on_timeout = on_timeout
        self._warning_message_builder = warning_message_builder
        self._limit_message_builder = limit_message_builder
        self._task: asyncio.Task[None] | None = None
        self.warned = False
        self.timed_out = False

    def start(self) -> asyncio.Task[None]:
        """Inicia la cuenta regresiva en el loop actual."""
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="call-duration-guard")
        return self._task

    async def stop(self) -> None:
        """Cancela el temporizador si la llamada terminó antes del tope."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def _run(self) -> None:
        goodbye_delay = min(self.goodbye_delay_seconds, self.max_duration_seconds)
        goodbye_at = self.max_duration_seconds - goodbye_delay
        warning_at = self.max_duration_seconds - self.warning_lead_seconds

        if self.warning_lead_seconds > 0 and 0 < warning_at < goodbye_at:
            await asyncio.sleep(warning_at)
            self.warned = True
            if self._on_warning is not None:
                self._on_warning()
            await self._queue_frame(
                TTSSpeakFrame(text=self._warning_message_builder(round(self.warning_lead_seconds)))
            )
            await asyncio.sleep(goodbye_at - warning_at)
        elif goodbye_at > 0:
            await asyncio.sleep(goodbye_at)

        self.timed_out = True
        if self._on_timeout is not None:
            self._on_timeout()
        await self._queue_frame(TTSSpeakFrame(text=self._limit_message_builder()))
        if goodbye_delay > 0:
            await asyncio.sleep(goodbye_delay)
        await self._queue_frame(EndFrame())
