"""Herramientas del agente de voz (Carril A / F3) conectadas a FakeCrmClient.

Reglas clave del alcance de F3:
- Solo usa la interfaz `CrmClient` (`FakeCrmClient` en F3; sin conexión a Odoo).
- Homónimos: si hay más de una cita para un nombre, jamás devuelve datos de otros clientes
  en la respuesta de la herramienta; exige desambiguar por servicio y fecha.
- Transferencia: registra la intención en los 3 supuestos confirmados (`refund`,
  `explicit_human_request`, `unresolvable`); el traspaso en vivo es F4.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from voice_ai_agent.config import SpaConfig
from voice_ai_agent.crm import (
    Appointment,
    AppointmentNotFoundError,
    CrmClient,
    CrmError,
    InvalidCustomerNameError,
    InvalidDatetimeError,
    OutsideBusinessHoursError,
    PastDatetimeError,
    ServiceNotFoundError,
    SlotUnavailableError,
)
from voice_ai_agent.domain import ToolCall, ToolCallStatus


class TransferReason(StrEnum):
    """Los 3 supuestos confirmados para escalar a un agente humano."""

    REFUND = "refund"
    EXPLICIT_HUMAN_REQUEST = "explicit_human_request"
    UNRESOLVABLE = "unresolvable"


class TransferIntent(BaseModel):
    """Intención de transferencia registrada durante la llamada (F3; ejecución en F4)."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    call_id: UUID
    reason: TransferReason
    context_summary: str = Field(min_length=1)
    requested_at: AwareDatetime


def _parse_iso_datetime(raw: str, default_tz: ZoneInfo) -> datetime:
    """Convierte ISO-8601 a datetime con zona horaria; si viene naive asume la zona del spa."""
    parsed = datetime.fromisoformat(raw.strip())
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=default_tz)
    return parsed


def _serialize_appointment(appointment: Appointment, tz: ZoneInfo) -> dict[str, Any]:
    local_start = appointment.starts_at.astimezone(tz)
    local_end = appointment.ends_at.astimezone(tz)
    return {
        "appointment_id": appointment.id,
        "customer_name": appointment.customer_name,
        "service_code": appointment.service_code,
        "service_name": appointment.service_name,
        "price_mxn": f"{appointment.price_mxn_cents / 100:.2f}",
        "starts_at": local_start.isoformat(),
        "ends_at": local_end.isoformat(),
        "date": local_start.date().isoformat(),
        "time": local_start.strftime("%H:%M"),
        "status": appointment.status.value,
    }


class SpaToolset:
    """Conjunto de herramientas de la recepcionista del spa con registro de `ToolCall`."""

    def __init__(
        self,
        *,
        crm: CrmClient,
        spa: SpaConfig,
        call_id: UUID,
        clock: Callable[[], datetime] | None = None,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_transfer_intent: Callable[[TransferIntent], None] | None = None,
    ) -> None:
        self._crm = crm
        self._spa = spa
        self._call_id = call_id
        self._tz = ZoneInfo(spa.assumptions.timezone)
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._on_tool_call = on_tool_call
        self._on_transfer_intent = on_transfer_intent
        self.tool_calls: list[ToolCall] = []
        self.transfer_intents: list[TransferIntent] = []

    def list_services(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "business_name": self._spa.business_name,
            "timezone": self._spa.assumptions.timezone,
            "max_concurrent_per_service": self._spa.assumptions.default_max_concurrent_per_service,
            "services": [
                {
                    "code": svc.code,
                    "name": svc.name,
                    "duration_minutes": svc.duration_minutes,
                    "price_mxn": f"{svc.price_mxn_cents / 100:.2f}",
                }
                for svc in self._spa.services
            ],
        }

    def check_availability(self, *, service_code: str, date_str: str) -> dict[str, Any]:
        try:
            target_day = date.fromisoformat(date_str.strip())
        except ValueError:
            return {
                "status": "error",
                "error_code": "invalid_date",
                "message": "La fecha debe tener formato YYYY-MM-DD.",
            }

        try:
            slots = self._crm.list_available_slots(service_code.strip(), target_day)
        except ServiceNotFoundError:
            return {
                "status": "error",
                "error_code": "service_not_found",
                "message": f"No existe el servicio '{service_code}'.",
            }

        return {
            "status": "ok",
            "service_code": service_code.strip(),
            "date": target_day.isoformat(),
            "timezone": self._spa.assumptions.timezone,
            "available_times": [s.starts_at.astimezone(self._tz).strftime("%H:%M") for s in slots],
            "available_count": len(slots),
        }

    def book_appointment(
        self,
        *,
        customer_name: str,
        service_code: str,
        starts_at_iso: str,
        notes: str | None = None,
    ) -> dict[str, Any]:
        try:
            starts_at = _parse_iso_datetime(starts_at_iso, self._tz)
        except ValueError:
            return {
                "status": "error",
                "error_code": "invalid_datetime",
                "message": (
                    "La fecha y hora deben estar en formato ISO-8601 "
                    "(ej. 2026-12-15T10:00:00-06:00)."
                ),
            }

        try:
            appt = self._crm.create_appointment(
                customer_name=customer_name,
                service_code=service_code.strip(),
                starts_at=starts_at,
                notes=notes,
            )
        except ServiceNotFoundError:
            return {
                "status": "error",
                "error_code": "service_not_found",
                "message": f"El servicio '{service_code}' no está en el catálogo del spa.",
            }
        except OutsideBusinessHoursError as exc:
            return {
                "status": "error",
                "error_code": "outside_business_hours",
                "message": str(exc),
            }
        except PastDatetimeError as exc:
            return {
                "status": "error",
                "error_code": "past_datetime",
                "message": str(exc),
            }
        except SlotUnavailableError as exc:
            return {
                "status": "error",
                "error_code": "slot_unavailable",
                "message": str(exc),
            }
        except (InvalidCustomerNameError, InvalidDatetimeError, CrmError) as exc:
            return {
                "status": "error",
                "error_code": "crm_error",
                "message": str(exc),
            }

        return {
            "status": "booked",
            "appointment": _serialize_appointment(appt, self._tz),
        }

    def find_appointments(
        self,
        *,
        customer_name: str,
        service_code: str | None = None,
        date_str: str | None = None,
    ) -> dict[str, Any]:
        """Busca citas por nombre sin exponer datos de otros clientes cuando hay homónimos."""
        try:
            matches = self._crm.find_appointments_by_name(customer_name)
        except InvalidCustomerNameError as exc:
            return {
                "status": "error",
                "error_code": "invalid_customer_name",
                "message": str(exc),
            }

        if not matches:
            return {
                "status": "not_found",
                "message": "No encontré citas activas con ese nombre.",
            }

        filtered = list(matches)
        if len(filtered) > 1:
            if service_code and service_code.strip():
                normalized_service = service_code.strip().lower()
                filtered = [a for a in filtered if a.service_code.lower() == normalized_service]
            if date_str and date_str.strip():
                try:
                    target_day = date.fromisoformat(date_str.strip())
                except ValueError:
                    return {
                        "status": "error",
                        "error_code": "invalid_date",
                        "message": "La fecha para desambiguar debe tener formato YYYY-MM-DD.",
                    }
                filtered = [
                    a for a in filtered if a.starts_at.astimezone(self._tz).date() == target_day
                ]

            if len(filtered) == 0:
                return {
                    "status": "not_found",
                    "message": (
                        "No encontré una cita que coincida con ese nombre, servicio y fecha."
                    ),
                }
            if len(filtered) > 1:
                # Regla estricta de privacidad: jamás devolver detalles de otras citas.
                return {
                    "status": "needs_disambiguation",
                    "match_count": len(filtered),
                    "ask_for": ["service", "date"],
                    "message": (
                        "Hay más de una reservación con ese nombre. Pregunta al cliente el "
                        "servicio y la fecha de su cita sin mencionar datos de otras reservaciones."
                    ),
                }

        return {
            "status": "found",
            "appointment": _serialize_appointment(filtered[0], self._tz),
        }

    def reschedule_appointment(
        self,
        *,
        appointment_id: str,
        new_starts_at_iso: str,
        new_service_code: str | None = None,
    ) -> dict[str, Any]:
        try:
            new_starts_at = _parse_iso_datetime(new_starts_at_iso, self._tz)
        except ValueError:
            return {
                "status": "error",
                "error_code": "invalid_datetime",
                "message": "La nueva fecha y hora deben estar en formato ISO-8601.",
            }

        try:
            appt = self._crm.reschedule_appointment(
                appointment_id.strip(),
                new_starts_at=new_starts_at,
                new_service_code=(
                    new_service_code.strip()
                    if new_service_code and new_service_code.strip()
                    else None
                ),
            )
        except AppointmentNotFoundError:
            return {
                "status": "error",
                "error_code": "appointment_not_found",
                "message": f"No existe una cita con el identificador '{appointment_id}'.",
            }
        except (
            OutsideBusinessHoursError,
            PastDatetimeError,
            SlotUnavailableError,
            ServiceNotFoundError,
            CrmError,
        ) as exc:
            return {
                "status": "error",
                "error_code": "reschedule_rejected",
                "message": str(exc),
            }

        return {
            "status": "rescheduled",
            "appointment": _serialize_appointment(appt, self._tz),
        }

    def cancel_appointment(self, *, appointment_id: str) -> dict[str, Any]:
        try:
            appt = self._crm.cancel_appointment(appointment_id.strip())
        except AppointmentNotFoundError:
            return {
                "status": "error",
                "error_code": "appointment_not_found",
                "message": f"No existe una cita con el identificador '{appointment_id}'.",
            }
        except CrmError as exc:
            return {
                "status": "error",
                "error_code": "cancel_rejected",
                "message": str(exc),
            }

        return {
            "status": "cancelled",
            "appointment": _serialize_appointment(appt, self._tz),
        }

    def request_human_transfer(
        self,
        *,
        reason: str,
        context_summary: str,
    ) -> dict[str, Any]:
        """Registra la intención de transferencia en los 3 supuestos confirmados."""
        try:
            parsed_reason = TransferReason(reason.strip().lower())
        except ValueError:
            allowed = ", ".join(r.value for r in TransferReason)
            return {
                "status": "error",
                "error_code": "invalid_transfer_reason",
                "message": f"Motivo de transferencia inválido. Usa uno de: {allowed}.",
            }

        rules = self._spa.transfer_rules
        enabled_map = {
            TransferReason.REFUND: rules.always_transfer_on_refund,
            TransferReason.EXPLICIT_HUMAN_REQUEST: rules.transfer_on_explicit_human_request,
            TransferReason.UNRESOLVABLE: rules.transfer_on_unresolvable,
        }
        if not enabled_map[parsed_reason]:
            return {
                "status": "error",
                "error_code": "transfer_rule_disabled",
                "message": f"La regla de transferencia '{parsed_reason.value}' está desactivada.",
            }

        clean_summary = context_summary.strip() or f"Transferencia por {parsed_reason.value}"
        intent = TransferIntent(
            call_id=self._call_id,
            reason=parsed_reason,
            context_summary=clean_summary,
            requested_at=self._clock(),
        )
        self.transfer_intents.append(intent)
        if self._on_transfer_intent is not None:
            self._on_transfer_intent(intent)

        return {
            "status": "transfer_requested",
            "transfer_intent_id": str(intent.id),
            "reason": intent.reason.value,
            "context_summary": intent.context_summary,
            "message": (
                "Intención de transferencia registrada para pasar con un agente humano "
                "(el traspaso en vivo a la vista de agente humano se conecta en F4)."
            ),
        }

    def dispatch(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Ejecuta una herramienta por nombre, mide latencia y registra el `ToolCall`."""
        started_at = self._clock()
        t0 = time.perf_counter()
        args_dict = dict(arguments)

        try:
            if tool_name == "list_services":
                result = self.list_services()
            elif tool_name == "check_availability":
                result = self.check_availability(
                    service_code=str(args_dict.get("service_code", "")),
                    date_str=str(args_dict.get("date", "")),
                )
            elif tool_name == "book_appointment":
                result = self.book_appointment(
                    customer_name=str(args_dict.get("customer_name", "")),
                    service_code=str(args_dict.get("service_code", "")),
                    starts_at_iso=str(args_dict.get("starts_at", "")),
                    notes=(str(args_dict["notes"]) if args_dict.get("notes") is not None else None),
                )
            elif tool_name == "find_appointments":
                result = self.find_appointments(
                    customer_name=str(args_dict.get("customer_name", "")),
                    service_code=(
                        str(args_dict["service_code"])
                        if args_dict.get("service_code") is not None
                        else None
                    ),
                    date_str=(
                        str(args_dict["date"]) if args_dict.get("date") is not None else None
                    ),
                )
            elif tool_name == "reschedule_appointment":
                result = self.reschedule_appointment(
                    appointment_id=str(args_dict.get("appointment_id", "")),
                    new_starts_at_iso=str(args_dict.get("new_starts_at", "")),
                    new_service_code=(
                        str(args_dict["new_service_code"])
                        if args_dict.get("new_service_code") is not None
                        else None
                    ),
                )
            elif tool_name == "cancel_appointment":
                result = self.cancel_appointment(
                    appointment_id=str(args_dict.get("appointment_id", "")),
                )
            elif tool_name == "request_human_transfer":
                result = self.request_human_transfer(
                    reason=str(args_dict.get("reason", "")),
                    context_summary=str(args_dict.get("context_summary", "")),
                )
            else:
                result = {
                    "status": "error",
                    "error_code": "unknown_tool",
                    "message": f"Herramienta desconocida: {tool_name}",
                }
        except Exception as exc:  # pragma: no cover - red de seguridad para el LLM
            duration_ms = int((time.perf_counter() - t0) * 1000)
            result = {
                "status": "error",
                "error_code": "unexpected_error",
                "message": f"Error interno al ejecutar {tool_name}: {exc}",
            }
            record = ToolCall(
                call_id=self._call_id,
                tool_name=tool_name,
                arguments=args_dict,
                result=result,
                status=ToolCallStatus.FAILED,
                started_at=started_at,
                duration_ms=duration_ms,
            )
            self.tool_calls.append(record)
            if self._on_tool_call is not None:
                self._on_tool_call(record)
            return result

        duration_ms = int((time.perf_counter() - t0) * 1000)
        call_status = (
            ToolCallStatus.FAILED if result.get("status") == "error" else ToolCallStatus.SUCCEEDED
        )
        record = ToolCall(
            call_id=self._call_id,
            tool_name=tool_name,
            arguments=args_dict,
            result=result,
            status=call_status,
            started_at=started_at,
            duration_ms=duration_ms,
        )
        self.tool_calls.append(record)
        if self._on_tool_call is not None:
            self._on_tool_call(record)
        return result

    def build_pipecat_tools_schema(self) -> ToolsSchema:
        """Devuelve el `ToolsSchema` de Pipecat con todas las herramientas del spa."""
        service_codes = [svc.code for svc in self._spa.services]
        schemas = [
            FunctionSchema(
                name="list_services",
                description=(
                    "Devuelve el catálogo de servicios del spa con duración y precio en MXN."
                ),
                properties={},
                required=[],
            ),
            FunctionSchema(
                name="check_availability",
                description=(
                    "Consulta horarios disponibles para un servicio en una fecha específica."
                ),
                properties={
                    "service_code": {
                        "type": "string",
                        "enum": service_codes,
                        "description": "Código del servicio del spa.",
                    },
                    "date": {
                        "type": "string",
                        "description": "Fecha en formato YYYY-MM-DD (zona America/Mexico_City).",
                    },
                },
                required=["service_code", "date"],
            ),
            FunctionSchema(
                name="book_appointment",
                description="Agenda una nueva cita en el spa.",
                properties={
                    "customer_name": {
                        "type": "string",
                        "description": "Nombre completo del cliente.",
                    },
                    "service_code": {
                        "type": "string",
                        "enum": service_codes,
                        "description": "Código del servicio a agendar.",
                    },
                    "starts_at": {
                        "type": "string",
                        "description": (
                            "Fecha y hora de inicio en formato ISO-8601 con zona horaria "
                            "(ej. 2026-12-15T10:00:00-06:00)."
                        ),
                    },
                    "notes": {
                        "type": "string",
                        "description": "Notas opcionales para la cita.",
                    },
                },
                required=["customer_name", "service_code", "starts_at"],
            ),
            FunctionSchema(
                name="find_appointments",
                description=(
                    "Busca citas activas por nombre del cliente. Si hay más de una cita con ese "
                    "nombre, devuelve needs_disambiguation y debes pedir servicio y fecha."
                ),
                properties={
                    "customer_name": {
                        "type": "string",
                        "description": "Nombre del cliente tal como lo indicó.",
                    },
                    "service_code": {
                        "type": "string",
                        "enum": service_codes,
                        "description": "Filtro opcional de servicio para desambiguar homónimos.",
                    },
                    "date": {
                        "type": "string",
                        "description": "Filtro opcional de fecha YYYY-MM-DD para desambiguar.",
                    },
                },
                required=["customer_name"],
            ),
            FunctionSchema(
                name="reschedule_appointment",
                description="Reagenda una cita existente usando siempre su appointment_id.",
                properties={
                    "appointment_id": {
                        "type": "string",
                        "description": (
                            "Identificador exacto de la cita devuelto por find_appointments."
                        ),
                    },
                    "new_starts_at": {
                        "type": "string",
                        "description": "Nueva fecha y hora ISO-8601 con zona horaria.",
                    },
                    "new_service_code": {
                        "type": "string",
                        "enum": service_codes,
                        "description": "Nuevo código de servicio si el cliente desea cambiarlo.",
                    },
                },
                required=["appointment_id", "new_starts_at"],
            ),
            FunctionSchema(
                name="cancel_appointment",
                description="Cancela una cita existente usando su appointment_id.",
                properties={
                    "appointment_id": {
                        "type": "string",
                        "description": "Identificador exacto de la cita a cancelar.",
                    },
                },
                required=["appointment_id"],
            ),
            FunctionSchema(
                name="request_human_transfer",
                description=(
                    "Registra la intención de transferir la llamada a un agente humano "
                    "ante reembolso, petición explícita de humano o caso no resoluble."
                ),
                properties={
                    "reason": {
                        "type": "string",
                        "enum": [r.value for r in TransferReason],
                        "description": "Motivo confirmado de la transferencia.",
                    },
                    "context_summary": {
                        "type": "string",
                        "description": (
                            "Resumen breve de lo solicitado por el cliente para el humano."
                        ),
                    },
                },
                required=["reason", "context_summary"],
            ),
        ]
        return ToolsSchema(standard_tools=schemas)

    def register_on_llm(self, llm: Any) -> None:
        """Registra los handlers de todas las herramientas en un `LLMService` de Pipecat."""
        tool_names = (
            "list_services",
            "check_availability",
            "book_appointment",
            "find_appointments",
            "reschedule_appointment",
            "cancel_appointment",
            "request_human_transfer",
        )
        for name in tool_names:
            llm.register_function(name, self._make_pipecat_handler(name))

    def _make_pipecat_handler(self, tool_name: str) -> Callable[[FunctionCallParams], Any]:
        async def _handler(params: FunctionCallParams) -> None:
            result = self.dispatch(tool_name, params.arguments)
            await params.result_callback(result)

        return _handler
