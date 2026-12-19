"""Herramientas del agente de aclaraciones.

Los candados viven aquí y no en el prompt: aunque el modelo se equivoque o alguien intente
convencerlo, sin identidad verificada ninguna herramienta devuelve datos ni abre casos.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams
from pydantic import AwareDatetime, BaseModel, ConfigDict

from voice_ai_agent.bank.data import (
    REASON_LABELS,
    Charge,
    ChargeStatus,
    DemoBank,
    DisputeCase,
    DisputeReason,
    merchant_matches,
    spoken_digit_runs,
)
from voice_ai_agent.domain import ToolCall, ToolCallStatus

_MAX_LISTED_CHARGES = 5
_MASK = "***"


class HandoffReason(StrEnum):
    IDENTITY_FAILED = "identity_failed"
    HUMAN_REQUEST = "human_request"
    CARD_LOST_OR_STOLEN = "card_lost_or_stolen"
    HIGH_AMOUNT = "high_amount"
    OUT_OF_POLICY = "out_of_policy"
    UNRESOLVABLE = "unresolvable"


HANDOFF_LABELS: dict[HandoffReason, str] = {
    HandoffReason.IDENTITY_FAILED: "No se pudo verificar la identidad",
    HandoffReason.HUMAN_REQUEST: "Pidió hablar con una persona",
    HandoffReason.CARD_LOST_OR_STOLEN: "Tarjeta perdida o robada: requiere bloqueo",
    HandoffReason.HIGH_AMOUNT: "Importe alto: requiere revisión",
    HandoffReason.OUT_OF_POLICY: "Fuera del plazo para reclamar",
    HandoffReason.UNRESOLVABLE: "El agente no pudo resolverlo",
}


class Handoff(BaseModel):
    """Lo que recibiría la persona que toma la llamada."""

    model_config = ConfigDict(frozen=True)

    reason: HandoffReason
    summary: str
    identity_verified: bool
    customer_name: str | None
    charge: Charge | None
    folio: str | None
    requested_at: AwareDatetime


def _error(code: str, message: str) -> dict[str, Any]:
    return {"status": "error", "error_code": code, "message": message}


def last_caller_texts(messages: Iterable[Any], limit: int = 2) -> list[str]:
    """Los últimos mensajes del cliente en el contexto de la conversación."""
    texts: list[str] = []
    for message in messages:
        if not isinstance(message, Mapping) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.append(" ".join(str(p["text"]) for p in content if p.get("type") == "text"))
    return [text for text in texts if text.strip()][-limit:]


class BankToolset:
    """Estado y herramientas de una sola llamada."""

    def __init__(
        self,
        *,
        bank: DemoBank,
        call_id: UUID,
        clock: Callable[[], datetime] | None = None,
        on_tool_call: Callable[[ToolCall], None] | None = None,
    ) -> None:
        self._bank = bank
        self._call_id = call_id
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._on_tool_call = on_tool_call
        self.identity_verified = False
        self.failed_attempts = 0
        self.selected_charge: Charge | None = None
        self.case: DisputeCase | None = None
        self.handoff: Handoff | None = None
        # Últimos mensajes del cliente tal como los transcribió el STT, del más viejo al más nuevo.
        self.caller_texts: list[str] = []
        self._shown_charge_ids: set[str] = set()
        self._handlers: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
            "verify_identity": self._verify_identity,
            "find_charges": self._find_charges,
            "open_dispute": self._open_dispute,
            "check_folio": self._check_folio,
            "transfer_to_human": self._transfer_to_human,
        }

    @property
    def identity_locked(self) -> bool:
        return self.failed_attempts >= self._bank.rules.max_identity_attempts

    def _charge_view(self, charge: Charge) -> dict[str, Any]:
        local = charge.charged_at.astimezone(self._bank.tz)
        return {
            "charge_id": charge.charge_id,
            "merchant": charge.merchant,
            "amount_mxn": f"{charge.amount_mxn_cents / 100:.2f}",
            "date": local.date().isoformat(),
            "time": local.strftime("%H:%M"),
            "charge_status": charge.status.value,
            "foreign": charge.foreign,
        }

    def _verify_identity(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if self.identity_verified:
            return {"status": "verified", "customer_name": self._bank.customer.full_name}
        if self.identity_locked:
            return self._identity_locked_error()

        name = str(args.get("full_name", "")).strip()
        last4 = "".join(c for c in str(args.get("card_last4", "")) if c.isdigit())
        birth: date | None
        try:
            birth = date.fromisoformat(str(args.get("birth_date", "")).strip())
        except ValueError:
            birth = None
        # Un dato incompleto no gasta intento: suele ser un corte o un error de transcripción.
        if not name or len(last4) != 4 or birth is None:
            return _error(
                "incomplete_data",
                "Faltan datos. Pide nombre completo, últimos 4 dígitos y fecha de nacimiento.",
            )

        if self._bank.identity_matches(full_name=name, card_last4=last4, birth_date=birth):
            self.identity_verified = True
            return {
                "status": "verified",
                "customer_name": self._bank.customer.full_name,
                "next_step": "Llama ahora a find_charges con lo que el cliente ya mencionó.",
            }

        self.failed_attempts += 1
        if self.identity_locked:
            return self._identity_locked_error()
        # No decir cuál dato falló: eso ayudaría a quien esté adivinando. Repetir los tres tal como
        # se entendieron no revela nada y deja notar un año mal dicho o mal transcrito.
        return _error(
            "identity_mismatch",
            "Los datos no coinciden. Repite los tres como los entendiste, con el año completo, sin "
            "decir cuál falló, y pregunta qué dato corriges. En cuanto te contesten, aunque ya te "
            "hayan interrumpido, llama otra vez a verify_identity sin decir nada antes: no "
            "confirmes la corrección, la persona espera el resultado.",
        )

    @staticmethod
    def _identity_locked_error() -> dict[str, Any]:
        return _error(
            "identity_locked",
            "Se agotaron los intentos. Transfiere con reason='identity_failed'.",
        )

    def _find_charges(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if not self.identity_verified:
            return _error("identity_required", "Primero verifica la identidad del cliente.")

        checks: list[Callable[[Charge], bool]] = []
        merchant = str(args.get("merchant") or "").strip()
        if merchant:
            checks.append(lambda c: merchant_matches(merchant, c.merchant))
        if args.get("amount_mxn") is not None:
            try:
                cents = float(args["amount_mxn"]) * 100
            except (TypeError, ValueError):
                return _error("invalid_amount", "El importe debe ser un número en pesos.")
            # La gente redondea ("como tres mil quinientos"): se acepta 10 % de diferencia.
            checks.append(lambda c: abs(c.amount_mxn_cents - cents) <= c.amount_mxn_cents * 0.10)
        if args.get("date"):
            try:
                day = date.fromisoformat(str(args["date"]).strip())
            except ValueError:
                return _error("invalid_date", "La fecha debe tener formato YYYY-MM-DD.")
            checks.append(
                lambda c: abs((c.charged_at.astimezone(self._bank.tz).date() - day).days) <= 2
            )

        # Días recientes primero; dentro del día, en orden, para que "el segundo" sea el repetido.
        ordered = sorted(
            self._bank.charges, key=lambda c: (-c.charged_at.toordinal(), c.charged_at.time())
        )
        status = "found"
        matches = [c for c in ordered if all(check(c) for check in checks)]
        if not matches:
            status = "partial_match"
            matches = [c for c in ordered if any(check(c) for check in checks)]
        if not matches:
            return {
                "status": "not_found",
                "message": "Ningún cargo coincide. Pide otro dato o busca sin filtros.",
            }

        now = self._clock()
        shown = matches[:_MAX_LISTED_CHARGES]
        self._shown_charge_ids.update(c.charge_id for c in shown)
        if len(shown) == 1:
            self.selected_charge = shown[0]
        return {
            "status": status,
            "total_matches": len(matches),
            "charges": [
                {**self._charge_view(c), "can_open_case": self._policy_block(c, now) or "yes"}
                for c in shown
            ],
        }

    def _open_dispute(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if not self.identity_verified:
            return _error("identity_required", "Primero verifica la identidad del cliente.")
        charge_id = str(args.get("charge_id", "")).strip()
        charge = next(
            (
                c
                for c in self._bank.charges
                if c.charge_id == charge_id and charge_id in self._shown_charge_ids
            ),
            None,
        )
        if charge is None:
            return _error("unknown_charge", "Usa un charge_id devuelto por find_charges.")
        try:
            reason = DisputeReason(str(args.get("reason", "")).strip())
        except ValueError:
            return _error("invalid_reason", "Motivo no válido.")

        self.selected_charge = charge
        now = self._clock()
        existing = self._bank.get_case(charge.charge_id)
        if existing is None:
            blocked = self._policy_block(charge, now)
            if blocked is not None:
                return blocked
        if args.get("customer_confirmed") is not True:
            return _error(
                "confirmation_required",
                "Repite comercio, importe y motivo, y espera un sí antes de abrir el caso.",
            )

        case = self._bank.open_case(
            charge=charge,
            reason=reason,
            description=str(args.get("description", "")).strip(),
            now=now,
        )
        self.case = case
        return {
            "status": "already_open" if existing is not None else "opened",
            "folio": case.folio,
            "folio_to_say": self._folio_to_say(case),
            "reason": case.reason.value,
            "max_response_days": case.response_days,
            "charge": self._charge_view(charge),
        }

    def _check_folio(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """Compara el folio que repite el cliente.

        Usa la transcripción y no los dígitos que pasa el modelo: al copiarlos también se
        equivoca. Los del modelo solo sirven si la transcripción no trae números.
        """
        if self.case is None:
            return _error("no_case", "Todavía no hay un caso abierto en esta llamada.")
        expected = self.case.folio.removeprefix("ACL-")
        last = spoken_digit_runs(self.caller_texts[-1]) if self.caller_texts else []
        # Una pausa puede partir el folio en dos mensajes.
        recent = spoken_digit_runs(" ".join(self.caller_texts[-2:]))
        if not last:
            last = spoken_digit_runs(str(args.get("heard_digits", "")))
        heard = "".join(last)
        if expected in (*last, heard, "".join(recent)):
            heard = expected
        if not heard:
            return _error("no_digits", "No se entendieron los números. Pide que los repita.")
        if heard == expected:
            return {
                "status": "correct",
                "message": "Coincide. Di solo que sí, que lo anotó bien, sin repetir el folio.",
            }
        return {
            "status": "different",
            "heard_digit_count": len(heard),
            "expected_digit_count": len(expected),
            "folio_to_say": self._folio_to_say(self.case),
            "message": "No coincide. Di que hay una diferencia y repite folio_to_say una vez.",
        }

    @staticmethod
    def _folio_to_say(case: DisputeCase) -> str:
        return "A, C, L, " + ", ".join(case.folio.removeprefix("ACL-"))

    def _policy_block(self, charge: Charge, now: datetime) -> dict[str, Any] | None:
        rules = self._bank.rules
        if charge.status is ChargeStatus.PENDING:
            return _error(
                "charge_pending",
                "El cargo sigue en proceso y puede cancelarse solo. Se puede reclamar cuando "
                "quede aplicado.",
            )
        today = now.astimezone(self._bank.tz).date()
        age_days = (today - charge.charged_at.astimezone(self._bank.tz).date()).days
        if age_days > rules.claim_window_days:
            return _error(
                "outside_claim_window",
                f"Pasaron más de {rules.claim_window_days} días. Ofrece transferir con "
                "reason='out_of_policy'.",
            )
        if charge.amount_mxn_cents >= rules.human_review_from_mxn_cents:
            return _error(
                "human_review_required",
                "Por el importe lo revisa una persona. Transfiere con reason='high_amount'.",
            )
        return None

    def _transfer_to_human(self, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            reason = HandoffReason(str(args.get("reason", "")).strip())
        except ValueError:
            return _error("invalid_reason", "Motivo de transferencia no válido.")
        if reason is HandoffReason.IDENTITY_FAILED and not self.identity_locked:
            return _error(
                "attempts_remaining",
                "Todavía quedan intentos. Llama a verify_identity con los datos que te dieron.",
            )
        self.handoff = Handoff(
            reason=reason,
            summary=str(args.get("summary", "")).strip() or HANDOFF_LABELS[reason],
            identity_verified=self.identity_verified,
            customer_name=self._bank.customer.full_name if self.identity_verified else None,
            charge=self.selected_charge,
            folio=self.case.folio if self.case else None,
            requested_at=self._clock(),
        )
        return {
            "status": "transfer_requested",
            "reason": reason.value,
            "message": "Solicitud registrada con el resumen del caso para que siga una persona.",
        }

    def dispatch(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Ejecuta una herramienta y registra la llamada con los datos de identidad ocultos."""
        started_at = self._clock()
        t0 = time.perf_counter()
        handler = self._handlers.get(tool_name)
        if handler is None:
            result = _error("unknown_tool", f"Herramienta desconocida: {tool_name}")
        else:
            try:
                result = handler(arguments)
            except Exception:  # El modelo debe recibir un error y la llamada debe seguir.
                result = _error("unexpected_error", "Error interno. Ofrece pasar con una persona.")

        logged = dict(arguments)
        for key in ("birth_date", "card_last4"):
            if key in logged:
                logged[key] = _MASK
        failed = result["status"] == "error"
        record = ToolCall(
            call_id=self._call_id,
            tool_name=tool_name,
            arguments=logged,
            result=result,
            status=ToolCallStatus.FAILED if failed else ToolCallStatus.SUCCEEDED,
            started_at=started_at,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        if self._on_tool_call is not None:
            self._on_tool_call(record)
        return result

    def case_panel(self) -> dict[str, Any]:
        """Estado del caso para la pantalla."""
        case, handoff = self.case, self.handoff
        return {
            "identity": {
                "verified": self.identity_verified,
                "failed_attempts": self.failed_attempts,
                "max_attempts": self._bank.rules.max_identity_attempts,
                "customer_name": (
                    self._bank.customer.full_name if self.identity_verified else None
                ),
            },
            "charge": self._charge_view(self.selected_charge) if self.selected_charge else None,
            "case": case
            and {
                "folio": case.folio,
                "reason": REASON_LABELS[case.reason],
                "description": case.description,
                "response_days": case.response_days,
            },
            "handoff": handoff
            and {
                "reason": HANDOFF_LABELS[handoff.reason],
                "summary": handoff.summary,
                "identity_verified": handoff.identity_verified,
                "folio": handoff.folio,
            },
        }

    def build_tools_schema(self) -> ToolsSchema:
        return ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="verify_identity",
                    description="Verifica al cliente. Llámala cuando ya tengas los tres datos.",
                    properties={
                        "full_name": {"type": "string", "description": "Nombre completo."},
                        "card_last4": {
                            "type": "string",
                            "description": "Últimos 4 dígitos de la tarjeta, solo números.",
                        },
                        "birth_date": {
                            "type": "string",
                            "description": "Fecha de nacimiento en formato YYYY-MM-DD.",
                        },
                    },
                    required=["full_name", "card_last4", "birth_date"],
                ),
                FunctionSchema(
                    name="find_charges",
                    description=(
                        "Busca cargos del cliente verificado. Basta un solo dato; no pidas más "
                        "antes de buscar. Sin filtros devuelve los más recientes."
                    ),
                    properties={
                        "merchant": {"type": "string", "description": "Comercio mencionado."},
                        "amount_mxn": {
                            "type": "number",
                            "description": "Importe aproximado en pesos.",
                        },
                        "date": {"type": "string", "description": "Fecha aproximada YYYY-MM-DD."},
                    },
                    required=[],
                ),
                FunctionSchema(
                    name="open_dispute",
                    description="Abre la aclaración y devuelve el folio.",
                    properties={
                        "charge_id": {
                            "type": "string",
                            "description": "charge_id devuelto por find_charges.",
                        },
                        "reason": {
                            "type": "string",
                            "enum": [r.value for r in DisputeReason],
                            "description": "; ".join(
                                f"{r.value}: {label}" for r, label in REASON_LABELS.items()
                            ),
                        },
                        "description": {
                            "type": "string",
                            "description": "Lo que contó el cliente, en una o dos frases.",
                        },
                        "customer_confirmed": {
                            "type": "boolean",
                            "description": (
                                "true si ya oyó qué cargo es y aceptó abrir la aclaración "
                                '("sí", "ábrela", "de acuerdo").'
                            ),
                        },
                    },
                    required=["charge_id", "reason", "description", "customer_confirmed"],
                ),
                FunctionSchema(
                    name="check_folio",
                    description=(
                        "Compara el folio que el cliente repite con el real. Llámala siempre que "
                        "lo repita o pregunte si lo anotó bien; no lo compares tú."
                    ),
                    properties={
                        "heard_digits": {
                            "type": "string",
                            "description": (
                                "Los dígitos exactamente como los dijo el cliente en su último "
                                "mensaje, sin las letras y sin completar ni corregir ninguno."
                            ),
                        },
                    },
                    required=["heard_digits"],
                ),
                FunctionSchema(
                    name="transfer_to_human",
                    description="Registra el pase a una persona con el resumen del caso.",
                    properties={
                        "reason": {
                            "type": "string",
                            "enum": [r.value for r in HandoffReason],
                            "description": "; ".join(
                                f"{r.value}: {label}" for r, label in HANDOFF_LABELS.items()
                            ),
                        },
                        "summary": {
                            "type": "string",
                            "description": (
                                "Qué pidió el cliente y qué falta, en lenguaje normal. Sin "
                                "códigos internos, fecha de nacimiento ni dígitos de la tarjeta."
                            ),
                        },
                    },
                    required=["reason", "summary"],
                ),
            ]
        )

    def register_on_llm(self, llm: Any) -> None:
        for name in self._handlers:
            llm.register_function(name, self._make_handler(name))

    def _make_handler(self, tool_name: str) -> Callable[[FunctionCallParams], Any]:
        async def _handler(params: FunctionCallParams) -> None:
            self.caller_texts = last_caller_texts(params.context.get_messages())
            await params.result_callback(self.dispatch(tool_name, params.arguments))

        return _handler
