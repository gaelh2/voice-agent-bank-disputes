"""Resumen de latencia de todas las llamadas desde que arrancó el servidor.

Para la demo pública: "del fin de la voz del cliente a la primera palabra del agente,
P50 y P95". Solo usa turnos del agente que ya traen `mouth_to_ear_ms`; el saludo inicial
no tiene turno previo del cliente y queda fuera.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from voice_ai_agent.domain import Turn, TurnSpeaker

STAGES: tuple[str, ...] = (
    "stt_ms",
    "turn_detection_ms",
    "llm_ttft_ms",
    "tts_ttfa_ms",
    "mouth_to_ear_ms",
)


def percentile(values: list[int], pct: float) -> int | None:
    """Percentil por rango más cercano: siempre devuelve un valor que sí se midió."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def latency_summary(turns: Iterable[Turn]) -> dict[str, Any]:
    measured = [
        t for t in turns if t.speaker is TurnSpeaker.AGENT and t.mouth_to_ear_ms is not None
    ]
    stages: dict[str, dict[str, int | None]] = {}
    for stage in STAGES:
        values = [v for t in measured if (v := getattr(t, stage)) is not None]
        stages[stage] = {
            "p50": percentile(values, 50),
            "p95": percentile(values, 95),
            "n": len(values),
        }
    return {"turns": len(measured), "stages": stages}
