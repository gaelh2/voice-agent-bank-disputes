"""Configuración cargada desde archivos de datos (catálogo del spa y supuestos)."""

from voice_ai_agent.config.spa import (
    DaySchedule,
    SpaAssumptions,
    SpaConfig,
    SpaService,
    TransferRules,
    load_spa_config,
)

__all__ = [
    "DaySchedule",
    "SpaAssumptions",
    "SpaConfig",
    "SpaService",
    "TransferRules",
    "load_spa_config",
]
