"""Carga y validación del catálogo del spa desde configuración externa."""

from __future__ import annotations

import json
import os
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_REPO_SPA_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "spa.json"
_BUNDLED_SPA_CONFIG_PATH = Path(__file__).resolve().parents[1] / "_bundled" / "config" / "spa.json"
DEFAULT_SPA_CONFIG_PATH = (
    _REPO_SPA_CONFIG_PATH if _REPO_SPA_CONFIG_PATH.is_file() else _BUNDLED_SPA_CONFIG_PATH
)

VALID_WEEKDAYS: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def _parse_hhmm(value: str) -> time:
    parts = value.split(":")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        raise ValueError(f"Hora inválida (usa HH:MM): {value}")
    hour, minute = int(parts[0]), int(parts[1])
    try:
        return time(hour=hour, minute=minute)
    except ValueError as exc:
        raise ValueError(f"Hora fuera de rango (00:00–23:59): {value}") from exc


class DaySchedule(BaseModel):
    model_config = ConfigDict(frozen=True)

    open: str = Field(pattern=r"^\d{2}:\d{2}$")
    close: str = Field(pattern=r"^\d{2}:\d{2}$")

    @field_validator("open", "close")
    @classmethod
    def _validate_real_time(cls, value: str) -> str:
        _parse_hhmm(value)
        return value

    @model_validator(mode="after")
    def _validate_open_before_close(self) -> DaySchedule:
        if self.open_time >= self.close_time:
            raise ValueError(f"open ({self.open}) debe ser anterior a close ({self.close})")
        return self

    @property
    def open_time(self) -> time:
        return _parse_hhmm(self.open)

    @property
    def close_time(self) -> time:
        return _parse_hhmm(self.close)


class SpaAssumptions(BaseModel):
    """Parámetros de ejemplo configurables."""

    model_config = ConfigDict(frozen=True)

    note: str
    timezone: str
    default_max_concurrent_per_service: int = Field(ge=1)
    business_hours: dict[str, DaySchedule | None]

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Zona horaria inválida: {value}") from exc
        return value

    @field_validator("business_hours")
    @classmethod
    def _validate_weekday_names(
        cls, value: dict[str, DaySchedule | None]
    ) -> dict[str, DaySchedule | None]:
        invalid = [day for day in value if day not in VALID_WEEKDAYS]
        if invalid:
            raise ValueError(f"Nombres de día inválidos en business_hours: {', '.join(invalid)}")
        return value


class TransferRules(BaseModel):
    model_config = ConfigDict(frozen=True)

    always_transfer_on_refund: bool = True
    transfer_on_explicit_human_request: bool = True
    transfer_on_unresolvable: bool = True


class SpaService(BaseModel):
    """Servicio del catálogo del spa con duración en minutos y precio en centavos MXN."""

    model_config = ConfigDict(frozen=True)

    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    duration_minutes: int = Field(gt=0)
    price_mxn_cents: int = Field(ge=0)
    max_concurrent: int | None = Field(default=None, ge=1)


class SpaConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    business_name: str = Field(min_length=1)
    currency: str = Field(default="MXN", pattern=r"^[A-Z]{3}$")
    assumptions: SpaAssumptions
    transfer_rules: TransferRules
    services: list[SpaService] = Field(min_length=1)

    @field_validator("services")
    @classmethod
    def _unique_service_codes(cls, services: list[SpaService]) -> list[SpaService]:
        codes = [service.code for service in services]
        if len(codes) != len(set(codes)):
            raise ValueError("Los códigos de servicio deben ser únicos")
        return services

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.assumptions.timezone)

    def get_service(self, service_code: str) -> SpaService | None:
        for service in self.services:
            if service.code == service_code:
                return service
        return None

    def max_concurrent_for(self, service_code: str) -> int:
        service = self.get_service(service_code)
        if service is not None and service.max_concurrent is not None:
            return service.max_concurrent
        return self.assumptions.default_max_concurrent_per_service

    def schedule_for_date(self, target_date: date) -> DaySchedule | None:
        weekday_name = VALID_WEEKDAYS[target_date.weekday()]
        return self.assumptions.business_hours.get(weekday_name)


def load_spa_config(path: Path | str | None = None) -> SpaConfig:
    """Carga la configuración del spa desde JSON (ruta explícita, env SPA_CONFIG_PATH o default)."""
    resolved: Path
    if path is not None:
        resolved = Path(path)
    elif env_path := os.getenv("SPA_CONFIG_PATH"):
        resolved = Path(env_path)
    else:
        resolved = DEFAULT_SPA_CONFIG_PATH

    raw = json.loads(resolved.read_text(encoding="utf-8"))
    return SpaConfig.model_validate(raw)
