"""Instrumentación por turno de latencia (STT, LLM TTFT, TTS TTFA y boca-a-oído).

Observa los frames reales del pipeline de Pipecat para producir entidades `Turn`
compatibles con el modelo de dominio compartido (ADR 0001 / ADR 0004 / PLAN F3):
- `stt_ms`: tiempo reportado por el procesador STT (`TTFBMetricsData` o `ProcessingMetricsData`).
- `llm_ttft_ms`: tiempo al primer token del LLM (`TTFBMetricsData` / `TTFATMetricsData`).
- `tts_ttfa_ms`: tiempo al primer audio del TTS (`TTFAMetricsData.ttfa` o `TTFBMetricsData`).
- `mouth_to_ear_ms`: tiempo medido entre `UserStoppedSpeakingFrame` y `BotStartedSpeakingFrame`.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from uuid import UUID

from pipecat.frames.frames import (
    AggregatedTextFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    MetricsFrame,
    TextFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    ProcessingMetricsData,
    TTFAMetricsData,
    TTFATMetricsData,
    TTFBMetricsData,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from voice_ai_agent.domain import Turn, TurnSpeaker


def _seconds_to_ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bsk_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(r"(?i)\b(x-api-key|api[_-]?key|authorization|token)\s*[:=]\s*[^\s,;\"']+"),
)
_MAX_ERROR_TURN_CHARS = 240


def sanitize_error_message(
    error_text: str,
    *,
    secrets: Iterable[str] = (),
) -> str:
    """Redacta posibles claves o tokens y acota un mensaje de error para mostrarlo en UI."""
    cleaned = error_text or "Error desconocido en el pipeline"
    for secret in secrets:
        value = secret.strip()
        if len(value) >= 6 and value in cleaned:
            cleaned = cleaned.replace(value, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _MAX_ERROR_TURN_CHARS:
        cleaned = f"{cleaned[: _MAX_ERROR_TURN_CHARS - 1]}…"
    return cleaned


def format_pipeline_error_turn(
    frame: ErrorFrame,
    *,
    secrets: Iterable[str] = (),
) -> str:
    """Formatea un `ErrorFrame` de Pipecat como turno `system` legible y sin secretos."""
    processor_name = frame.processor.name if frame.processor is not None else "pipeline"
    detail = sanitize_error_message(frame.error, secrets=secrets)
    return f"Error de {processor_name}: {detail}"


def _classify_processor(name: str) -> str | None:
    lowered = name.lower()
    if "deepgram" in lowered or "stt" in lowered:
        return "stt"
    if "anthropic" in lowered or "claude" in lowered or "llm" in lowered:
        return "llm"
    if "cartesia" in lowered or "tts" in lowered:
        return "tts"
    return None


class TurnMetricsRecorder:
    """Acumula eventos de un pipeline y construye los `Turn` con sus latencias."""

    def __init__(
        self,
        *,
        call_id: UUID,
        clock: Callable[[], datetime] | None = None,
        wall_clock: Callable[[], float] | None = None,
        on_turn: Callable[[Turn], None] | None = None,
    ) -> None:
        self._call_id = call_id
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        # Mismo reloj de pared (`time.time`) que usa `VADUserStoppedSpeakingFrame.timestamp`
        # en Pipecat 1.18 para evitar mezclar epoch y monotonic.
        self._wall_clock = wall_clock or time.time
        self._on_turn = on_turn

        self.turns: list[Turn] = []
        self._seq = 0

        self._user_started_at: datetime | None = None
        self._user_stopped_time: float | None = None
        self._user_text_chunks: list[str] = []
        self._pending_stt_ms: int | None = None
        self._pending_turn_detection_ms: int | None = None
        self._pending_llm_ttft_ms: int | None = None
        self._pending_tts_ttfa_ms: int | None = None
        self._pending_mouth_to_ear_ms: int | None = None

        self._bot_started_at: datetime | None = None
        self._bot_text_chunks: list[str] = []

    def on_user_started_speaking(self) -> None:
        self.flush_user_turn()
        self._user_started_at = self._clock()
        self._user_stopped_time = None
        self._pending_turn_detection_ms = None
        self._pending_mouth_to_ear_ms = None

    def on_vad_user_stopped_speaking(self, *, timestamp: float, stop_secs: float) -> None:
        # Instante real en que la persona dejó de hablar = timestamp del VAD menos
        # el silencio obligatorio (`stop_secs`) que el VAD esperó para confirmar el corte.
        self._user_stopped_time = timestamp - max(0.0, stop_secs)

    def on_user_stopped_speaking(self) -> None:
        now_wall = self._wall_clock()
        if self._user_stopped_time is not None:
            elapsed_s = max(0.0, now_wall - self._user_stopped_time)
            self._pending_turn_detection_ms = _seconds_to_ms(elapsed_s)
        else:
            # Respaldo si un pipeline sintético no emitió `VADUserStoppedSpeakingFrame`.
            self._user_stopped_time = now_wall

    def on_transcription(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        if self._user_started_at is None:
            self._user_started_at = self._clock()
        self._user_text_chunks.append(clean)

    def flush_user_turn(self) -> Turn | None:
        if not self._user_text_chunks:
            return None
        transcript = " ".join(self._user_text_chunks).strip()
        self._user_text_chunks.clear()
        if not transcript:
            return None
        now = self._clock()
        started = self._user_started_at or now
        self._seq += 1
        turn = Turn(
            call_id=self._call_id,
            sequence_number=self._seq,
            speaker=TurnSpeaker.CALLER,
            transcript=transcript,
            started_at=started,
            ended_at=now,
            stt_ms=self._pending_stt_ms,
        )
        self._user_started_at = None
        self._emit(turn)
        return turn

    def on_metrics_frame(self, frame: MetricsFrame) -> None:
        for item in frame.data:
            kind = _classify_processor(item.processor)
            if kind is None:
                continue
            if kind == "stt":
                if isinstance(item, (TTFBMetricsData, ProcessingMetricsData)):
                    self._pending_stt_ms = _seconds_to_ms(item.value)
            elif kind == "llm":
                if isinstance(item, TTFATMetricsData):
                    self._pending_llm_ttft_ms = _seconds_to_ms(item.ttfat)
                elif isinstance(item, TTFBMetricsData):
                    self._pending_llm_ttft_ms = _seconds_to_ms(item.value)
            elif kind == "tts":
                if isinstance(item, TTFAMetricsData):
                    self._pending_tts_ttfa_ms = _seconds_to_ms(item.ttfa)
                elif isinstance(item, TTFBMetricsData):
                    self._pending_tts_ttfa_ms = _seconds_to_ms(item.value)

    def on_bot_text(self, text: str) -> None:
        if text:
            self.flush_user_turn()
            if self._bot_started_at is None:
                self._bot_started_at = self._clock()
            self._bot_text_chunks.append(text)

    def on_bot_started_speaking(self) -> None:
        self.flush_user_turn()
        if self._bot_started_at is None:
            self._bot_started_at = self._clock()
        if self._user_stopped_time is not None and self._pending_mouth_to_ear_ms is None:
            elapsed_s = max(0.0, self._wall_clock() - self._user_stopped_time)
            self._pending_mouth_to_ear_ms = _seconds_to_ms(elapsed_s)

    def flush_bot_turn(self) -> Turn | None:
        parts: list[str] = []
        for chunk in self._bot_text_chunks:
            if (
                parts
                and not parts[-1][-1].isspace()
                and parts[-1][-1] not in "¿¡([{"
                and not chunk[0].isspace()
                and chunk[0] not in ".,;:!?)]}"
            ):
                parts.append(" ")
            parts.append(chunk)
        transcript = "".join(parts).strip()
        if not transcript:
            return None
        now = self._clock()
        started = self._bot_started_at or now
        self._seq += 1
        turn = Turn(
            call_id=self._call_id,
            sequence_number=self._seq,
            speaker=TurnSpeaker.AGENT,
            transcript=transcript,
            started_at=started,
            ended_at=now,
            stt_ms=self._pending_stt_ms,
            turn_detection_ms=self._pending_turn_detection_ms,
            llm_ttft_ms=self._pending_llm_ttft_ms,
            tts_ttfa_ms=self._pending_tts_ttfa_ms,
            mouth_to_ear_ms=self._pending_mouth_to_ear_ms,
        )
        self._bot_text_chunks.clear()
        self._bot_started_at = None
        self._user_stopped_time = None
        self._pending_stt_ms = None
        self._pending_turn_detection_ms = None
        self._pending_llm_ttft_ms = None
        self._pending_tts_ttfa_ms = None
        self._pending_mouth_to_ear_ms = None
        self._emit(turn)
        return turn

    def record_system_turn(self, message: str) -> Turn:
        self.flush_user_turn()
        now = self._clock()
        self._seq += 1
        turn = Turn(
            call_id=self._call_id,
            sequence_number=self._seq,
            speaker=TurnSpeaker.SYSTEM,
            transcript=message,
            started_at=now,
            ended_at=now,
        )
        self._emit(turn)
        return turn

    def _emit(self, turn: Turn) -> None:
        self.turns.append(turn)
        if self._on_turn is not None:
            self._on_turn(turn)


class UserMetricsProcessor(FrameProcessor):
    """Captura frames del cliente antes de que `context_aggregator.user()` los consuma."""

    def __init__(self, recorder: TurnMetricsRecorder) -> None:
        super().__init__()
        self.recorder = recorder

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, (VADUserStartedSpeakingFrame, UserStartedSpeakingFrame)):
            self.recorder.on_user_started_speaking()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self.recorder.on_vad_user_stopped_speaking(
                timestamp=frame.timestamp,
                stop_secs=frame.stop_secs,
            )
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.recorder.on_user_stopped_speaking()
        elif isinstance(frame, TranscriptionFrame):
            self.recorder.on_transcription(frame.text)
        elif isinstance(frame, MetricsFrame):
            self.recorder.on_metrics_frame(frame)
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self.recorder.flush_user_turn()

        await self.push_frame(frame, direction)


class TurnMetricsProcessor(FrameProcessor):
    """FrameProcessor de Pipecat que alimenta `TurnMetricsRecorder` sin alterar los frames."""

    def __init__(self, recorder: TurnMetricsRecorder, *, capture_user_frames: bool = True) -> None:
        super().__init__()
        self.recorder = recorder
        self._capture_user_frames = capture_user_frames

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if self._capture_user_frames and isinstance(
            frame, (VADUserStartedSpeakingFrame, UserStartedSpeakingFrame)
        ):
            self.recorder.on_user_started_speaking()
        elif self._capture_user_frames and isinstance(frame, VADUserStoppedSpeakingFrame):
            self.recorder.on_vad_user_stopped_speaking(
                timestamp=frame.timestamp,
                stop_secs=frame.stop_secs,
            )
        elif self._capture_user_frames and isinstance(frame, UserStoppedSpeakingFrame):
            self.recorder.on_user_stopped_speaking()
        elif self._capture_user_frames and isinstance(frame, TranscriptionFrame):
            self.recorder.on_transcription(frame.text)
        elif isinstance(frame, MetricsFrame):
            self.recorder.on_metrics_frame(frame)
        elif isinstance(frame, (TTSTextFrame, LLMTextFrame)) or type(frame) is TextFrame:
            # Cartesia emite `TTSTextFrame` palabra por palabra conforme realmente suena el audio
            # (respeta interrupciones/barge-in); ignoramos `AggregatedTextFrame` base para evitar
            # duplicar texto o guardar palabras no pronunciadas, y `flush_bot_turn()` restaura
            # espacios entre palabras.
            if type(frame) is not AggregatedTextFrame:
                self.recorder.on_bot_text(frame.text)
        elif isinstance(frame, BotStartedSpeakingFrame):
            self.recorder.on_bot_started_speaking()
        elif isinstance(
            frame, (BotStoppedSpeakingFrame, LLMFullResponseEndFrame, EndFrame, CancelFrame)
        ):
            if isinstance(frame, (EndFrame, CancelFrame)):
                self.recorder.flush_user_turn()
            self.recorder.flush_bot_turn()

        await self.push_frame(frame, direction)
