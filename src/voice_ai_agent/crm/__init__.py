"""Interfaz de CRM (CrmClient) e implementación falsa para desarrollo y CI (FakeCrmClient)."""

from voice_ai_agent.crm.fake import FakeCrmClient
from voice_ai_agent.crm.interface import (
    Appointment,
    AppointmentNotFoundError,
    AppointmentStatus,
    CrmClient,
    CrmError,
    InvalidCustomerNameError,
    InvalidDatetimeError,
    OutsideBusinessHoursError,
    PastDatetimeError,
    ServiceNotFoundError,
    SlotUnavailableError,
    TimeSlot,
)

__all__ = [
    "Appointment",
    "AppointmentNotFoundError",
    "AppointmentStatus",
    "CrmClient",
    "CrmError",
    "FakeCrmClient",
    "InvalidCustomerNameError",
    "InvalidDatetimeError",
    "OutsideBusinessHoursError",
    "PastDatetimeError",
    "ServiceNotFoundError",
    "SlotUnavailableError",
    "TimeSlot",
]
