"""Implementación en memoria de CrmClient para desarrollo local, pruebas y CI."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from voice_ai_agent.config.spa import SpaConfig, SpaService
from voice_ai_agent.crm.interface import (
    Appointment,
    AppointmentNotFoundError,
    AppointmentStatus,
    CrmError,
    InvalidCustomerNameError,
    InvalidDatetimeError,
    OutsideBusinessHoursError,
    PastDatetimeError,
    ServiceNotFoundError,
    SlotUnavailableError,
    TimeSlot,
)
from voice_ai_agent.domain.models import CallSummary


def _normalize_name(value: str) -> str:
    """Normaliza espacios, mayúsculas y acentos para búsqueda flexible por nombre."""
    stripped = " ".join(value.strip().split()).casefold()
    decomposed = unicodedata.normalize("NFD", stripped)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _is_word_subsequence(query_words: list[str], candidate_words: list[str]) -> bool:
    """True si `query_words` es subsecuencia ordenada de `candidate_words` (1 uso por palabra)."""
    it = iter(candidate_words)
    return all(word in it for word in query_words)


def _clean_customer_name(value: str) -> str:
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise InvalidCustomerNameError("El nombre del cliente no puede estar vacío")
    return cleaned


def _ensure_aware(dt: datetime, field_name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise InvalidDatetimeError(f"{field_name} debe incluir zona horaria explícita")
    return dt


class FakeCrmClient:
    """CRM falso en memoria que respeta el catálogo del spa, horario, traslapes e idempotencia."""

    def __init__(
        self,
        spa_config: SpaConfig,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._spa_config = spa_config
        self._clock = clock or (lambda: datetime.now(UTC))
        self._appointments: dict[str, Appointment] = {}
        self._summaries: dict[str, CallSummary] = {}

    def _require_service(self, service_code: str) -> SpaService:
        service = self._spa_config.get_service(service_code)
        if service is None:
            raise ServiceNotFoundError(f"Servicio no encontrado en catálogo: {service_code}")
        return service

    def _now(self) -> datetime:
        return _ensure_aware(self._clock(), "clock")

    def _assert_not_in_past(self, starts_at: datetime, *, now: datetime) -> None:
        if starts_at < now:
            raise PastDatetimeError(
                f"No se puede agendar en el pasado ({starts_at.isoformat()} < {now.isoformat()})"
            )

    def _assert_within_business_hours(self, starts_at: datetime, ends_at: datetime) -> None:
        spa_tz = self._spa_config.tzinfo
        local_start = starts_at.astimezone(spa_tz)
        local_end = ends_at.astimezone(spa_tz)
        schedule = self._spa_config.schedule_for_date(local_start.date())
        if schedule is None:
            raise OutsideBusinessHoursError(
                f"El spa está cerrado el {local_start.date().isoformat()} ({spa_tz.key})"
            )

        day_open = datetime.combine(local_start.date(), schedule.open_time, tzinfo=spa_tz)
        day_close = datetime.combine(local_start.date(), schedule.close_time, tzinfo=spa_tz)
        if local_start < day_open or local_end > day_close:
            raise OutsideBusinessHoursError(
                f"La cita ({local_start.strftime('%H:%M')}–{local_end.strftime('%H:%M')}) "
                f"excede el horario de atención ({schedule.open}–{schedule.close} {spa_tz.key})"
            )

    def _is_slot_available(
        self,
        *,
        service_code: str,
        starts_at: datetime,
        ends_at: datetime,
        exclude_appointment_id: str | None = None,
    ) -> bool:
        max_concurrent = self._spa_config.max_concurrent_for(service_code)
        events: list[tuple[datetime, int]] = []
        for appt in self._appointments.values():
            if appt.id == exclude_appointment_id:
                continue
            if appt.status != AppointmentStatus.SCHEDULED:
                continue
            if appt.service_code != service_code:
                continue
            if appt.starts_at < ends_at and starts_at < appt.ends_at:
                events.append((max(appt.starts_at, starts_at), 1))
                events.append((min(appt.ends_at, ends_at), -1))

        events.sort(key=lambda item: (item[0], item[1]))
        active = 0
        for _, delta in events:
            active += delta
            if active >= max_concurrent:
                return False
        return True

    def _assert_slot_available(
        self,
        *,
        service_code: str,
        starts_at: datetime,
        ends_at: datetime,
        exclude_appointment_id: str | None = None,
    ) -> None:
        if not self._is_slot_available(
            service_code=service_code,
            starts_at=starts_at,
            ends_at=ends_at,
            exclude_appointment_id=exclude_appointment_id,
        ):
            raise SlotUnavailableError(
                f"Horario ocupado para '{service_code}' entre "
                f"{starts_at.isoformat()} y {ends_at.isoformat()}"
            )

    def list_available_slots(
        self,
        service_code: str,
        day: date,
        *,
        step_minutes: int = 30,
    ) -> list[TimeSlot]:
        if step_minutes <= 0:
            raise CrmError("step_minutes debe ser mayor que 0")
        service = self._require_service(service_code)
        schedule = self._spa_config.schedule_for_date(day)
        if schedule is None:
            return []

        spa_tz = self._spa_config.tzinfo
        now = self._now()
        cursor = datetime.combine(day, schedule.open_time, tzinfo=spa_tz)
        day_close = datetime.combine(day, schedule.close_time, tzinfo=spa_tz)
        duration = timedelta(minutes=service.duration_minutes)
        step = timedelta(minutes=step_minutes)

        slots: list[TimeSlot] = []
        while cursor + duration <= day_close:
            slot_end = cursor + duration
            if cursor >= now and self._is_slot_available(
                service_code=service.code,
                starts_at=cursor,
                ends_at=slot_end,
            ):
                slots.append(TimeSlot(starts_at=cursor, ends_at=slot_end))
            cursor += step
        return slots

    def create_appointment(
        self,
        *,
        customer_name: str,
        service_code: str,
        starts_at: datetime,
        notes: str | None = None,
    ) -> Appointment:
        cleaned_name = _clean_customer_name(customer_name)
        aware_start = _ensure_aware(starts_at, "starts_at")
        service = self._require_service(service_code)
        ends_at = aware_start + timedelta(minutes=service.duration_minutes)
        now = self._now()

        self._assert_not_in_past(aware_start, now=now)
        self._assert_within_business_hours(aware_start, ends_at)
        self._assert_slot_available(
            service_code=service.code,
            starts_at=aware_start,
            ends_at=ends_at,
        )

        appointment = Appointment(
            id=f"appt-{uuid4().hex[:12]}",
            customer_name=cleaned_name,
            service_code=service.code,
            service_name=service.name,
            price_mxn_cents=service.price_mxn_cents,
            starts_at=aware_start,
            ends_at=ends_at,
            status=AppointmentStatus.SCHEDULED,
            notes=notes,
            created_at=now,
            updated_at=now,
            cancelled_at=None,
        )
        self._appointments[appointment.id] = appointment
        return appointment

    def find_appointments_by_name(
        self,
        customer_name: str,
        *,
        include_cancelled: bool = False,
    ) -> list[Appointment]:
        query_words = _normalize_name(customer_name).split()
        if not query_words:
            return []

        matches: list[Appointment] = []
        for appt in self._appointments.values():
            if not include_cancelled and appt.status == AppointmentStatus.CANCELLED:
                continue
            appt_words = _normalize_name(appt.customer_name).split()
            if _is_word_subsequence(query_words, appt_words):
                matches.append(appt)

        return sorted(matches, key=lambda item: (item.starts_at, item.id))

    def get_appointment(self, appointment_id: str) -> Appointment | None:
        return self._appointments.get(appointment_id)

    def reschedule_appointment(
        self,
        appointment_id: str,
        *,
        new_starts_at: datetime,
        new_service_code: str | None = None,
    ) -> Appointment:
        aware_start = _ensure_aware(new_starts_at, "new_starts_at")
        existing = self._appointments.get(appointment_id)
        if existing is None:
            raise AppointmentNotFoundError(f"Reservación no encontrada: {appointment_id}")
        if existing.status == AppointmentStatus.CANCELLED:
            raise AppointmentNotFoundError(
                f"No se puede reagendar una reservación cancelada: {appointment_id}"
            )

        target_service = self._require_service(new_service_code or existing.service_code)
        new_ends_at = aware_start + timedelta(minutes=target_service.duration_minutes)
        now = self._now()

        self._assert_not_in_past(aware_start, now=now)
        self._assert_within_business_hours(aware_start, new_ends_at)
        self._assert_slot_available(
            service_code=target_service.code,
            starts_at=aware_start,
            ends_at=new_ends_at,
            exclude_appointment_id=appointment_id,
        )

        updated = existing.model_copy(
            update={
                "service_code": target_service.code,
                "service_name": target_service.name,
                "price_mxn_cents": target_service.price_mxn_cents,
                "starts_at": aware_start,
                "ends_at": new_ends_at,
                "updated_at": now,
            }
        )
        self._appointments[appointment_id] = updated
        return updated

    def cancel_appointment(self, appointment_id: str) -> Appointment:
        existing = self._appointments.get(appointment_id)
        if existing is None:
            raise AppointmentNotFoundError(f"Reservación no encontrada: {appointment_id}")
        if existing.status == AppointmentStatus.CANCELLED:
            return existing

        now = _ensure_aware(self._clock(), "clock")
        cancelled = existing.model_copy(
            update={
                "status": AppointmentStatus.CANCELLED,
                "cancelled_at": now,
                "updated_at": now,
            }
        )
        self._appointments[appointment_id] = cancelled
        return cancelled

    def log_call_summary(self, summary: CallSummary) -> str:
        record_id = f"crm-summary-{summary.id.hex[:12]}"
        self._summaries[record_id] = summary
        return record_id

    @property
    def logged_summaries(self) -> dict[str, CallSummary]:
        return dict(self._summaries)
