"""Contrato de CRM (CrmClient) para agendar, buscar, reagendar y cancelar citas."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from voice_ai_agent.domain.models import CallSummary


class CrmError(Exception):
    """Error base de operaciones del CRM."""


class ServiceNotFoundError(CrmError):
    """El código de servicio solicitado no existe en el catálogo."""


class SlotUnavailableError(CrmError):
    """El horario solicitado se traslapa con citas existentes según la capacidad del servicio."""


class OutsideBusinessHoursError(CrmError):
    """La cita solicitada cae en día cerrado o fuera del horario de atención del spa."""


class PastDatetimeError(CrmError):
    """La fecha/hora de inicio solicitada está en el pasado respecto al reloj actual."""


class InvalidCustomerNameError(CrmError):
    """El nombre del cliente está vacío o solo contiene espacios."""


class AppointmentNotFoundError(CrmError):
    """No existe una reservación con el ID indicado."""


class InvalidDatetimeError(CrmError):
    """La fecha/hora proporcionada no incluye zona horaria explícita."""


class AppointmentStatus(StrEnum):
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"


class TimeSlot(BaseModel):
    """Ventana disponible para agendar un servicio con zona horaria explícita."""

    model_config = ConfigDict(frozen=True)

    starts_at: AwareDatetime
    ends_at: AwareDatetime


class Appointment(BaseModel):
    """Reservación de un servicio del spa con fechas con zona horaria explícita."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    customer_name: str = Field(min_length=1)
    service_code: str = Field(min_length=1)
    service_name: str = Field(min_length=1)
    price_mxn_cents: int = Field(ge=0)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    status: AppointmentStatus = AppointmentStatus.SCHEDULED
    notes: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    cancelled_at: AwareDatetime | None = None


class CrmClient(Protocol):
    """Interfaz común para FakeCrmClient (CI/F1-F3) y OdooCrmClient (F4).

    Reglas de contrato:
    - Todas las fechas deben incluir zona horaria explícita.
    - La búsqueda por nombre devuelve una lista de coincidencias (puede haber homónimos).
    - Reagendar y cancelar operan siempre por `appointment_id`, nunca por nombre.
    - Cancelar es idempotente: cancelar dos veces no falla ni produce efecto doble.
    """

    def list_available_slots(
        self,
        service_code: str,
        day: date,
        *,
        step_minutes: int = 30,
    ) -> list[TimeSlot]: ...

    def create_appointment(
        self,
        *,
        customer_name: str,
        service_code: str,
        starts_at: datetime,
        notes: str | None = None,
    ) -> Appointment: ...

    def find_appointments_by_name(
        self,
        customer_name: str,
        *,
        include_cancelled: bool = False,
    ) -> list[Appointment]: ...

    def get_appointment(self, appointment_id: str) -> Appointment | None: ...

    def reschedule_appointment(
        self,
        appointment_id: str,
        *,
        new_starts_at: datetime,
        new_service_code: str | None = None,
    ) -> Appointment: ...

    def cancel_appointment(self, appointment_id: str) -> Appointment: ...

    def log_call_summary(self, summary: CallSummary) -> str: ...
