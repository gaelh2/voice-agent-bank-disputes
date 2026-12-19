"""Prompts y aviso inicial de la recepcionista del spa en español de México (F3)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from voice_ai_agent.config import SpaConfig

_DAY_NAMES_ES: dict[str, str] = {
    "monday": "lunes",
    "tuesday": "martes",
    "wednesday": "miércoles",
    "thursday": "jueves",
    "friday": "viernes",
    "saturday": "sábado",
    "sunday": "domingo",
}


def build_disclosure_greeting(spa: SpaConfig) -> str:
    """Saludo inicial obligatorio con aviso de IA y grabación (ADR 0008 / PLAN F3)."""
    return (
        f"Hola, gracias por llamar a {spa.business_name}. "
        "Te atiende una asistente virtual con inteligencia artificial y esta llamada "
        "puede ser grabada y transcrita para fines de calidad y aprendizaje. "
        "¿En qué te puedo ayudar hoy?"
    )


def build_duration_warning_message(remaining_seconds: int) -> str:
    """Aviso previo al cierre automático por tope de duración."""
    return (
        f"Te aviso que a esta llamada le quedan aproximadamente {remaining_seconds} segundos. "
        "Si necesitas algo más, podemos concluir ahora o registrar una transferencia con una "
        "persona."
    )


def build_duration_limit_message() -> str:
    """Mensaje final antes de cerrar la sesión al alcanzar MAX_CALL_DURATION_SECONDS."""
    return (
        "Alcanzamos el límite máximo de duración de esta llamada de demostración. "
        "Gracias por llamar, hasta pronto."
    )


def build_receptionist_system_prompt(
    spa: SpaConfig,
    *,
    current_time: datetime | None = None,
) -> str:
    """Genera el prompt de sistema de la recepcionista usando la configuración real del spa."""
    tz = ZoneInfo(spa.assumptions.timezone)
    now_line = ""
    if current_time is not None:
        local_now = current_time.astimezone(tz)
        now_line = (
            f"Fecha y hora actual en el spa ({spa.assumptions.timezone}): "
            f"{local_now.strftime('%Y-%m-%d %H:%M %z')}.\n"
        )

    services_lines = [
        f"- {svc.name} (código `{svc.code}`): {svc.duration_minutes} minutos, "
        f"${svc.price_mxn_cents / 100:,.2f} {spa.currency}."
        for svc in spa.services
    ]

    schedule_lines: list[str] = []
    for day_key in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
        day_label = _DAY_NAMES_ES[day_key]
        slot = spa.assumptions.business_hours.get(day_key)
        if slot is None:
            schedule_lines.append(f"- {day_label}: cerrado")
        else:
            schedule_lines.append(f"- {day_label}: {slot.open} a {slot.close}")

    transfer_bullets: list[str] = []
    if spa.transfer_rules.always_transfer_on_refund:
        transfer_bullets.append("- Reembolso (sin importar la razón): usa reason='refund'.")
    if spa.transfer_rules.transfer_on_explicit_human_request:
        transfer_bullets.append(
            "- Solicitud explícita de hablar con una persona: usa reason='explicit_human_request'."
        )
    if spa.transfer_rules.transfer_on_unresolvable:
        transfer_bullets.append(
            "- Cualquier solicitud que no puedas resolver con las herramientas disponibles: "
            "usa reason='unresolvable'."
        )

    return (
        f"Eres la recepcionista virtual de {spa.business_name}. Hablas español de México "
        "natural, amable y directo.\n"
        f"{now_line}"
        "Estilo de voz:\n"
        "- Responde en frases cortas y claras pensadas para ser escuchadas por teléfono.\n"
        "- No uses listas con viñetas, asteriscos ni formato Markdown en tus respuestas habladas.\n"
        "- Confirma siempre los datos importantes (servicio, fecha, hora y precio en pesos).\n\n"
        "Catálogo de servicios:\n" + "\n".join(services_lines) + "\n\n"
        f"Horario de atención (zona horaria {spa.assumptions.timezone}, "
        f"capacidad máxima de {spa.assumptions.default_max_concurrent_per_service} citas "
        "simultáneas por servicio):\n" + "\n".join(schedule_lines) + "\n\n"
        "Reglas para citas y herramientas:\n"
        "- Nunca inventes horarios disponibles, precios ni identificadores de citas; "
        "consulta siempre las herramientas.\n"
        "- Para agendar, pide nombre del cliente, servicio y fecha/hora; verifica disponibilidad "
        "cuando sea útil y llama a `book_appointment`.\n"
        "- Para buscar, reagendar o cancelar, llama primero a `find_appointments` con el nombre.\n"
        "- REGLA ESTRICTA DE HOMÓNIMOS Y PRIVACIDAD: si `find_appointments` devuelve "
        "`needs_disambiguation`, NUNCA menciones ni leas datos de otras reservaciones ni de "
        "otros clientes. Pide al cliente el servicio y la fecha de su cita y vuelve a llamar a "
        "`find_appointments` con esos filtros.\n"
        "- Reagendar (`reschedule_appointment`) y cancelar (`cancel_appointment`) se ejecutan "
        "siempre usando el `appointment_id` devuelto por `find_appointments`.\n\n"
        "Reglas de transferencia a humano (llama de inmediato a `request_human_transfer`):\n"
        + "\n".join(transfer_bullets)
        + "\n"
        "- Al registrar una transferencia en esta fase de demostración, informa al cliente que "
        "su solicitud quedó registrada para pasar con una persona."
    )
