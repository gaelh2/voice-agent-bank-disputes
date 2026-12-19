"""Pruebas unitarias de FakeCrmClient: traslapes, reagendar, cancelar y búsqueda por nombre."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from voice_ai_agent.config import SpaConfig, load_spa_config
from voice_ai_agent.crm import (
    AppointmentNotFoundError,
    AppointmentStatus,
    CrmError,
    FakeCrmClient,
    InvalidCustomerNameError,
    InvalidDatetimeError,
    OutsideBusinessHoursError,
    PastDatetimeError,
    ServiceNotFoundError,
    SlotUnavailableError,
)
from voice_ai_agent.domain import Call, CallSource, CallSummary

CDMX = ZoneInfo("America/Mexico_City")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, tzinfo=CDMX)


def _make_crm(*, max_concurrent: int = 1, now: datetime = FIXED_NOW) -> FakeCrmClient:
    raw = load_spa_config().model_dump()
    raw["assumptions"]["default_max_concurrent_per_service"] = max_concurrent
    config = SpaConfig.model_validate(raw)
    return FakeCrmClient(config, clock=lambda: now)


def test_overlap_respects_service_duration_and_allows_touching_slots() -> None:
    crm = _make_crm(max_concurrent=1)

    # Manicure dura 2 horas: 10:00 a 12:00
    first = crm.create_appointment(
        customer_name="Ana García",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
    )
    assert first.ends_at == datetime(2026, 12, 15, 12, 0, tzinfo=CDMX)
    assert first.price_mxn_cents == 25000

    # Traslape dentro de las 2 horas (11:00 a 13:00) -> rechazado
    with pytest.raises(SlotUnavailableError):
        crm.create_appointment(
            customer_name="Laura Pérez",
            service_code="manicure",
            starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
        )

    # Traslape entrando antes (09:00 a 11:00) -> rechazado
    with pytest.raises(SlotUnavailableError):
        crm.create_appointment(
            customer_name="Carla Ruiz",
            service_code="manicure",
            starts_at=datetime(2026, 12, 15, 9, 0, tzinfo=CDMX),
        )

    # Horario contiguo exacto (12:00 a 14:00) -> permitido
    second = crm.create_appointment(
        customer_name="Laura Pérez",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 12, 0, tzinfo=CDMX),
    )
    assert second.starts_at == first.ends_at

    # Servicio distinto (facial 30 min) a las 10:00 -> permitido
    facial = crm.create_appointment(
        customer_name="Elena Soto",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
    )
    assert facial.ends_at == datetime(2026, 12, 15, 10, 30, tzinfo=CDMX)


def test_overlap_respects_default_concurrency_of_two_on_create_and_reschedule() -> None:
    crm = FakeCrmClient(load_spa_config(), clock=lambda: FIXED_NOW)
    slot = datetime(2026, 12, 15, 14, 0, tzinfo=CDMX)

    crm.create_appointment(customer_name="Cliente Uno", service_code="facial", starts_at=slot)
    crm.create_appointment(customer_name="Cliente Dos", service_code="facial", starts_at=slot)

    # La tercera cita en el mismo horario se rechaza
    with pytest.raises(SlotUnavailableError):
        crm.create_appointment(customer_name="Cliente Tres", service_code="facial", starts_at=slot)

    # También se rechaza al intentar reagendar una tercera cita a ese horario lleno
    other = crm.create_appointment(
        customer_name="Cliente Cuatro",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 16, 0, tzinfo=CDMX),
    )
    with pytest.raises(SlotUnavailableError):
        crm.reschedule_appointment(other.id, new_starts_at=slot)
    assert crm.get_appointment(other.id) == other


def test_partial_overlaps_check_peak_simultaneous_occupancy_on_create_and_reschedule() -> None:
    crm = FakeCrmClient(load_spa_config(), clock=lambda: FIXED_NOW)

    # 10:00-12:00 y 12:00-14:00 ya agendadas para manicure (2h): nunca coinciden entre sí
    crm.create_appointment(
        customer_name="Cliente A",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
    )
    crm.create_appointment(
        customer_name="Cliente B",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 12, 0, tzinfo=CDMX),
    )

    # 11:00-13:00 se acepta porque en ningún instante hay más de 2 citas a la vez
    bridge = crm.create_appointment(
        customer_name="Cliente C",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
    )
    assert bridge.ends_at == datetime(2026, 12, 15, 13, 0, tzinfo=CDMX)

    # 11:30-13:30 se rechaza (excede 2 simultáneas en 11:30-12:00 y 12:00-13:00)
    with pytest.raises(SlotUnavailableError):
        crm.create_appointment(
            customer_name="Cliente D",
            service_code="manicure",
            starts_at=datetime(2026, 12, 15, 11, 30, tzinfo=CDMX),
        )

    # Mismo escenario al reagendar: liberar bridge y reagendar otra cita a 11:00-13:00 funciona
    crm.cancel_appointment(bridge.id)
    movable = crm.create_appointment(
        customer_name="Cliente E",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 15, 0, tzinfo=CDMX),
    )
    moved = crm.reschedule_appointment(
        movable.id,
        new_starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
    )
    assert moved.starts_at == datetime(2026, 12, 15, 11, 0, tzinfo=CDMX)
    assert moved.ends_at == datetime(2026, 12, 15, 13, 0, tzinfo=CDMX)

    # Ahora otra cita no puede reagendarse a 11:30-13:30 y queda intacta
    extra = crm.create_appointment(
        customer_name="Cliente F",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 16, 0, tzinfo=CDMX),
    )
    with pytest.raises(SlotUnavailableError):
        crm.reschedule_appointment(
            extra.id,
            new_starts_at=datetime(2026, 12, 15, 11, 30, tzinfo=CDMX),
        )
    assert crm.get_appointment(extra.id) == extra


def test_reschedule_frees_previous_slot_and_avoids_self_conflict() -> None:
    crm = _make_crm(max_concurrent=1)

    appt = crm.create_appointment(
        customer_name="Valeria Díaz",
        service_code="full_body_massage",
        starts_at=datetime(2026, 12, 16, 10, 0, tzinfo=CDMX),
    )

    # Mover parcialmente sobre su propio rango anterior (10:30-11:30) no choca consigo misma
    shifted = crm.reschedule_appointment(
        appt.id,
        new_starts_at=datetime(2026, 12, 16, 10, 30, tzinfo=CDMX),
    )
    assert shifted.starts_at == datetime(2026, 12, 16, 10, 30, tzinfo=CDMX)
    assert shifted.ends_at == datetime(2026, 12, 16, 11, 30, tzinfo=CDMX)

    # Mover a las 15:00 libera completamente 10:00-11:30 para otra persona
    moved = crm.reschedule_appointment(
        appt.id,
        new_starts_at=datetime(2026, 12, 16, 15, 0, tzinfo=CDMX),
    )
    assert moved.starts_at == datetime(2026, 12, 16, 15, 0, tzinfo=CDMX)

    replacement = crm.create_appointment(
        customer_name="Diego Morales",
        service_code="full_body_massage",
        starts_at=datetime(2026, 12, 16, 10, 0, tzinfo=CDMX),
    )
    assert replacement.id != appt.id


def test_cancel_is_idempotent_and_frees_slot() -> None:
    ticks = iter(
        [
            datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
            datetime(2026, 12, 14, 9, 5, tzinfo=UTC),
            datetime(2026, 12, 14, 9, 10, tzinfo=UTC),
            datetime(2026, 12, 14, 9, 15, tzinfo=UTC),
            datetime(2026, 12, 14, 9, 20, tzinfo=UTC),
            datetime(2026, 12, 14, 9, 25, tzinfo=UTC),
        ]
    )
    crm = FakeCrmClient(load_spa_config(), clock=lambda: next(ticks))

    slot = datetime(2026, 12, 17, 11, 0, tzinfo=CDMX)
    appt = crm.create_appointment(
        customer_name="Camila Vega", service_code="pedicure", starts_at=slot
    )
    crm.create_appointment(customer_name="Sofía Luna", service_code="pedicure", starts_at=slot)

    # Con capacidad 2 llena, una tercera falla antes de cancelar
    with pytest.raises(SlotUnavailableError):
        crm.create_appointment(customer_name="Nadia Ortiz", service_code="pedicure", starts_at=slot)

    first_cancel = crm.cancel_appointment(appt.id)
    second_cancel = crm.cancel_appointment(appt.id)

    assert first_cancel.status == AppointmentStatus.CANCELLED
    assert second_cancel.status == AppointmentStatus.CANCELLED
    assert first_cancel.cancelled_at is not None
    assert second_cancel.cancelled_at == first_cancel.cancelled_at
    assert second_cancel.updated_at == first_cancel.updated_at

    # El lugar cancelado queda disponible para agendar de nuevo
    rebooked = crm.create_appointment(
        customer_name="Nadia Ortiz", service_code="pedicure", starts_at=slot
    )
    assert rebooked.status == AppointmentStatus.SCHEDULED


def test_find_by_name_returns_list_and_mutations_target_specific_id() -> None:
    crm = _make_crm(max_concurrent=1)

    first = crm.create_appointment(
        customer_name="María López",
        service_code="facial",
        starts_at=datetime(2026, 12, 18, 10, 0, tzinfo=CDMX),
    )
    second = crm.create_appointment(
        customer_name="María López",
        service_code="manicure",
        starts_at=datetime(2026, 12, 18, 13, 0, tzinfo=CDMX),
    )

    matches = crm.find_appointments_by_name("maria lopez")
    assert [item.id for item in matches] == [first.id, second.id]

    # Cancelar por ID solo afecta a la primera cita
    crm.cancel_appointment(first.id)
    remaining = crm.find_appointments_by_name("María López")
    assert [item.id for item in remaining] == [second.id]

    all_including_cancelled = crm.find_appointments_by_name("María López", include_cancelled=True)
    assert len(all_including_cancelled) == 2


def test_rejects_naive_datetimes_and_unknown_ids_or_services() -> None:
    crm = _make_crm()

    with pytest.raises(InvalidDatetimeError):
        crm.create_appointment(
            customer_name="Prueba Sin TZ",
            service_code="facial",
            starts_at=datetime(2026, 12, 19, 10, 0),
        )

    with pytest.raises(ServiceNotFoundError):
        crm.create_appointment(
            customer_name="Prueba Servicio",
            service_code="servicio_inexistente",
            starts_at=datetime(2026, 12, 19, 10, 0, tzinfo=CDMX),
        )

    with pytest.raises(AppointmentNotFoundError):
        crm.cancel_appointment("appt-no-existe")

    with pytest.raises(AppointmentNotFoundError):
        crm.reschedule_appointment(
            "appt-no-existe",
            new_starts_at=datetime(2026, 12, 19, 11, 0, tzinfo=CDMX),
        )


def test_log_call_summary() -> None:
    crm = _make_crm()
    now = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
    call = Call(source=CallSource.BROWSER_AGENT, started_at=now)
    summary = CallSummary(
        call_id=call.id,
        summary_text="Cita de manicure agendada para Ana García.",
        outcome="appointment_scheduled",
        intake_data={"customer_name": "Ana García", "service_code": "manicure"},
        created_at=now + timedelta(minutes=2),
    )

    record_id = crm.log_call_summary(summary)
    assert record_id in crm.logged_summaries


def test_enforces_business_hours_in_spa_timezone_on_create_and_reschedule() -> None:
    crm = _make_crm()

    # Domingo cerrado (2026-12-20 03:00 CDMX)
    with pytest.raises(OutsideBusinessHoursError):
        crm.create_appointment(
            customer_name="Sofía Ríos",
            service_code="facial",
            starts_at=datetime(2026, 12, 20, 3, 0, tzinfo=CDMX),
        )

    # Manicure (2h) a las 18:30 termina 20:30, después del cierre (19:00)
    with pytest.raises(OutsideBusinessHoursError):
        crm.create_appointment(
            customer_name="Sofía Ríos",
            service_code="manicure",
            starts_at=datetime(2026, 12, 15, 18, 30, tzinfo=CDMX),
        )

    # Fecha en UTC que equivale a 18:30 CDMX del 2026-12-15 -> también rechazada
    with pytest.raises(OutsideBusinessHoursError):
        crm.create_appointment(
            customer_name="Sofía Ríos",
            service_code="manicure",
            starts_at=datetime(2026, 12, 16, 0, 30, tzinfo=UTC),
        )

    # Manicure 17:00-19:00 CDMX (enviada en UTC = 23:00 UTC) cabe exacto en el horario
    appt = crm.create_appointment(
        customer_name="Sofía Ríos",
        service_code="manicure",
        starts_at=datetime(2026, 12, 15, 23, 0, tzinfo=UTC),
    )
    assert appt.starts_at.astimezone(CDMX) == datetime(2026, 12, 15, 17, 0, tzinfo=CDMX)

    # Reagendar fuera de horario falla y deja la cita original intacta
    with pytest.raises(OutsideBusinessHoursError):
        crm.reschedule_appointment(
            appt.id,
            new_starts_at=datetime(2026, 12, 15, 18, 30, tzinfo=CDMX),
        )
    assert crm.get_appointment(appt.id) == appt


def test_rejects_past_datetimes_on_create_and_reschedule() -> None:
    crm = _make_crm()

    with pytest.raises(PastDatetimeError):
        crm.create_appointment(
            customer_name="Lucía Méndez",
            service_code="facial",
            starts_at=datetime(2020, 1, 6, 10, 0, tzinfo=CDMX),
        )

    appt = crm.create_appointment(
        customer_name="Lucía Méndez",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
    )

    # Reagendar antes del reloj fijo (2026-12-14 10:00 CDMX) falla y deja intacta la cita
    with pytest.raises(PastDatetimeError):
        crm.reschedule_appointment(
            appt.id,
            new_starts_at=datetime(2026, 12, 14, 9, 30, tzinfo=CDMX),
        )
    assert crm.get_appointment(appt.id) == appt


def test_reschedule_conflict_leaves_original_appointment_intact() -> None:
    crm = _make_crm(max_concurrent=1)

    first = crm.create_appointment(
        customer_name="Ana García",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
    )
    second = crm.create_appointment(
        customer_name="Elena Soto",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
    )

    with pytest.raises(SlotUnavailableError):
        crm.reschedule_appointment(
            second.id,
            new_starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
        )

    assert crm.get_appointment(second.id) == second
    assert crm.get_appointment(first.id) == first


def test_find_by_name_matches_ordered_whole_word_subsequence() -> None:
    crm = _make_crm()

    ana = crm.create_appointment(
        customer_name="Ana García",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
    )
    crm.create_appointment(
        customer_name="Mariana Soto",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 11, 0, tzinfo=CDMX),
    )
    crm.create_appointment(
        customer_name="Juliana Ruiz",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 12, 0, tzinfo=CDMX),
    )
    maria_jose = crm.create_appointment(
        customer_name="María José Pérez",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 13, 0, tzinfo=CDMX),
    )
    jose_maria = crm.create_appointment(
        customer_name="José María Pérez",
        service_code="facial",
        starts_at=datetime(2026, 12, 15, 14, 0, tzinfo=CDMX),
    )

    assert [item.id for item in crm.find_appointments_by_name("Ana")] == [ana.id]
    assert [item.id for item in crm.find_appointments_by_name("ana garcia")] == [ana.id]

    # Orden importa: María José != José María en ambos sentidos
    assert [item.id for item in crm.find_appointments_by_name("María José Pérez")] == [
        maria_jose.id
    ]
    assert [item.id for item in crm.find_appointments_by_name("José María Pérez")] == [
        jose_maria.id
    ]
    assert [item.id for item in crm.find_appointments_by_name("María José")] == [maria_jose.id]
    assert [item.id for item in crm.find_appointments_by_name("José María")] == [jose_maria.id]

    # Parcial en orden: "José Pérez" coincide con ambos porque ambos tienen José antes de Pérez
    assert [item.id for item in crm.find_appointments_by_name("José Pérez")] == [
        maria_jose.id,
        jose_maria.id,
    ]
    assert [item.id for item in crm.find_appointments_by_name("María Pérez")] == [
        maria_jose.id,
        jose_maria.id,
    ]

    # Palabra repetida: cada palabra del nombre se usa una sola vez
    assert crm.find_appointments_by_name("Ana Ana") == []


def test_empty_customer_name_raises_crm_error() -> None:
    crm = _make_crm()

    with pytest.raises(InvalidCustomerNameError) as exc_info:
        crm.create_appointment(
            customer_name="   ",
            service_code="facial",
            starts_at=datetime(2026, 12, 15, 10, 0, tzinfo=CDMX),
        )
    assert isinstance(exc_info.value, CrmError)


def test_list_available_slots_respects_hours_clock_duration_and_capacity() -> None:
    crm = _make_crm(max_concurrent=1)

    # Domingo cerrado -> lista vacía
    assert crm.list_available_slots("facial", date(2026, 12, 20)) == []

    # Hoy (lunes 2026-12-14, reloj en 10:00 CDMX) para manicure (120 min, cierre 19:00):
    # primer slot 10:00-12:00 (no 09:00 ni 09:30), último slot 17:00-19:00 (no 17:30)
    today_slots = crm.list_available_slots("manicure", date(2026, 12, 14))
    assert today_slots[0].starts_at == datetime(2026, 12, 14, 10, 0, tzinfo=CDMX)
    assert today_slots[0].ends_at == datetime(2026, 12, 14, 12, 0, tzinfo=CDMX)
    assert today_slots[-1].starts_at == datetime(2026, 12, 14, 17, 0, tzinfo=CDMX)
    assert today_slots[-1].ends_at == datetime(2026, 12, 14, 19, 0, tzinfo=CDMX)

    # Al agendar 12:00-14:00, desaparecen los slots que se traslapan (10:30..13:30)
    crm.create_appointment(
        customer_name="Paula Cruz",
        service_code="manicure",
        starts_at=datetime(2026, 12, 14, 12, 0, tzinfo=CDMX),
    )
    after_booking = crm.list_available_slots("manicure", date(2026, 12, 14))
    starts = {slot.starts_at for slot in after_booking}
    assert datetime(2026, 12, 14, 10, 0, tzinfo=CDMX) in starts
    assert datetime(2026, 12, 14, 10, 30, tzinfo=CDMX) not in starts
    assert datetime(2026, 12, 14, 12, 0, tzinfo=CDMX) not in starts
    assert datetime(2026, 12, 14, 14, 0, tzinfo=CDMX) in starts

    # Con capacidad 2, una reserva no bloquea el horario; la segunda sí
    crm_two = _make_crm(max_concurrent=2)
    slot_time = datetime(2026, 12, 15, 10, 0, tzinfo=CDMX)
    crm_two.create_appointment(customer_name="Uno", service_code="facial", starts_at=slot_time)
    assert slot_time in {
        s.starts_at for s in crm_two.list_available_slots("facial", date(2026, 12, 15))
    }
    crm_two.create_appointment(customer_name="Dos", service_code="facial", starts_at=slot_time)
    assert slot_time not in {
        s.starts_at for s in crm_two.list_available_slots("facial", date(2026, 12, 15))
    }

    with pytest.raises(ServiceNotFoundError):
        crm.list_available_slots("inexistente", date(2026, 12, 15))
