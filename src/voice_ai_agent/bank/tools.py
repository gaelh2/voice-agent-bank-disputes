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
    Charge,
    ChargeStatus,
    DemoBank,
    DisputeCase,
    DisputeReason,
    merchant_matches,
    normalize_text,
    reason_labels,
    spoken_digit_interpretations,
    spoken_digit_runs,
)
from voice_ai_agent.domain import ToolCall, ToolCallStatus

_MAX_LISTED_CHARGES = 5
_MASK = "***"


def _mentions_case_prefix(text: str, prefix: str) -> bool:
    return prefix.lower() in normalize_text(text).replace(" ", "")


def _possible_digit_readings(text: str, *, max_length: int) -> list[str]:
    groups = spoken_digit_interpretations(text, max_length=max_length)
    readings = [variant for group in groups for variant in group]
    if len(groups) > 1:
        combined = [""]
        for group in groups:
            expanded = [prefix + variant for prefix in combined for variant in group]
            combined = list(dict.fromkeys(v for v in expanded if len(v) <= max_length))
        readings.extend(combined)
    return list(dict.fromkeys(readings))


def _cumulative_digit_readings(text: str, *, max_length: int) -> list[str]:
    groups = spoken_digit_interpretations(text, max_length=max_length)
    cumulative = [""]
    readings = []
    for group in groups:
        expanded = [prefix + variant for prefix in cumulative for variant in group]
        cumulative = list(dict.fromkeys(v for v in expanded if len(v) <= max_length))
        readings.extend(cumulative)
    return list(dict.fromkeys(readings))


def _ending_digit_readings(text: str, *, max_length: int) -> list[str]:
    groups = spoken_digit_interpretations(text, max_length=max_length)
    cumulative = [""]
    readings = []
    for group in reversed(groups):
        expanded = [variant + suffix for variant in group for suffix in cumulative]
        cumulative = list(dict.fromkeys(v for v in expanded if len(v) <= max_length))
        readings.extend(cumulative)
    return list(dict.fromkeys(readings))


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

HANDOFF_LABELS_EN: dict[HandoffReason, str] = {
    HandoffReason.IDENTITY_FAILED: "Identity could not be verified",
    HandoffReason.HUMAN_REQUEST: "Caller asked for a person",
    HandoffReason.CARD_LOST_OR_STOLEN: "Lost or stolen card: requires blocking",
    HandoffReason.HIGH_AMOUNT: "High amount: requires review",
    HandoffReason.OUT_OF_POLICY: "Outside the dispute window",
    HandoffReason.UNRESOLVABLE: "The agent could not resolve it",
}


def handoff_labels(language: str) -> dict[HandoffReason, str]:
    return HANDOFF_LABELS_EN if language.startswith("en") else HANDOFF_LABELS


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

    @property
    def _en(self) -> bool:
        return self._bank.language.startswith("en")

    def _copy(self, spanish: str, english: str) -> str:
        return english if self._en else spanish

    def _charge_view(self, charge: Charge) -> dict[str, Any]:
        local = charge.charged_at.astimezone(self._bank.tz)
        return {
            "charge_id": charge.charge_id,
            "merchant": charge.merchant,
            "amount": f"{charge.amount_cents / 100:.2f}",
            "currency": self._bank.currency,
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
                self._copy(
                    "Faltan datos. Pide nombre completo, últimos 4 dígitos y fecha de nacimiento.",
                    "Missing details. Ask for full name, last 4 digits, and date of birth.",
                ),
            )

        if self._bank.identity_matches(full_name=name, card_last4=last4, birth_date=birth):
            self.identity_verified = True
            return {
                "status": "verified",
                "customer_name": self._bank.customer.full_name,
                "next_step": self._copy(
                    "Llama ahora a find_charges con lo que el cliente ya mencionó.",
                    "Call find_charges now using what the caller already mentioned.",
                ),
            }

        self.failed_attempts += 1
        if self.identity_locked:
            return self._identity_locked_error()
        # No decir cuál dato falló: eso ayudaría a quien esté adivinando. Repetir los tres tal como
        # se entendieron no revela nada y deja notar un año mal dicho o mal transcrito.
        return _error(
            "identity_mismatch",
            self._copy(
                "Los datos no coinciden. Repite los tres como los entendiste, con el año "
                "completo, sin decir cuál falló, y pregunta qué dato corriges. En cuanto "
                "te contesten, aunque ya te hayan interrumpido, llama otra vez a "
                "verify_identity sin decir nada antes: no confirmes la corrección, la "
                "persona espera el resultado.",
                "The details do not match. Repeat all three exactly as you heard them, "
                "with the full year, without saying which one failed, and ask which detail "
                "to correct. As soon as they answer, even if they interrupted you, call "
                "verify_identity again without saying anything first: do not acknowledge "
                "the correction; the caller is waiting for the result.",
            ),
        )

    def _identity_locked_error(self) -> dict[str, Any]:
        return _error(
            "identity_locked",
            self._copy(
                "Se agotaron los intentos. Transfiere con reason='identity_failed'.",
                "The attempts are exhausted. Transfer with reason='identity_failed'.",
            ),
        )

    def _find_charges(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if not self.identity_verified:
            return _error(
                "identity_required",
                self._copy(
                    "Primero verifica la identidad del cliente.",
                    "Verify the caller's identity first.",
                ),
            )

        checks: list[Callable[[Charge], bool]] = []
        merchant = str(args.get("merchant") or "").strip()
        if merchant:
            checks.append(lambda c: merchant_matches(merchant, c.merchant))
        amount_value = args.get("amount", args.get("amount_mxn", args.get("amount_usd")))
        if amount_value is not None:
            try:
                cents = float(amount_value) * 100
            except (TypeError, ValueError):
                return _error(
                    "invalid_amount",
                    self._copy(
                        "El importe debe ser un número en pesos.",
                        "The amount must be a number in dollars.",
                    ),
                )
            # La gente redondea ("como tres mil quinientos"): se acepta 10 % de diferencia.
            checks.append(lambda c: abs(c.amount_cents - cents) <= c.amount_cents * 0.10)
        if args.get("date"):
            try:
                day = date.fromisoformat(str(args["date"]).strip())
            except ValueError:
                return _error(
                    "invalid_date",
                    self._copy(
                        "La fecha debe tener formato YYYY-MM-DD.",
                        "The date must use YYYY-MM-DD format.",
                    ),
                )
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
                "message": self._copy(
                    "Ningún cargo coincide. Pide otro dato o busca sin filtros.",
                    "No charges match. Ask for another detail or search without filters.",
                ),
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
            return _error(
                "identity_required",
                self._copy(
                    "Primero verifica la identidad del cliente.",
                    "Verify the caller's identity first.",
                ),
            )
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
            return _error(
                "unknown_charge",
                self._copy(
                    "Usa un charge_id devuelto por find_charges.",
                    "Use a charge_id returned by find_charges.",
                ),
            )
        try:
            reason = DisputeReason(str(args.get("reason", "")).strip())
        except ValueError:
            return _error("invalid_reason", self._copy("Motivo no válido.", "Invalid reason."))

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
                self._copy(
                    "Repite comercio, importe y motivo, y espera un sí antes de abrir el caso.",
                    "Repeat merchant, amount, and reason, and wait for a yes before opening "
                    "the case.",
                ),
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
            return _error(
                "no_case",
                self._copy(
                    "Todavía no hay un caso abierto en esta llamada.",
                    "There is no open case in this call yet.",
                ),
            )
        expected = self.case.folio.removeprefix(f"{self._bank.case_prefix}-")
        max_length = len(expected)
        last_text = self.caller_texts[-1] if self.caller_texts else ""
        last = _possible_digit_readings(last_text, max_length=max_length) if last_text else []
        current_readings = (
            _cumulative_digit_readings(last_text, max_length=max_length) if last_text else []
        )
        previous_endings = (
            _ending_digit_readings(self.caller_texts[-2], max_length=max_length)
            if len(self.caller_texts) > 1
            else []
        )
        plain_last = spoken_digit_runs(last_text) if last_text else []
        if not last and not plain_last and len(self.caller_texts) > 1:
            previous_text = self.caller_texts[-2]
            previous_readings = []
            if _mentions_case_prefix(previous_text, self._bank.case_prefix):
                previous_readings = [
                    *(_possible_digit_readings(previous_text, max_length=max_length + 1)),
                    *(_cumulative_digit_readings(previous_text, max_length=max_length + 1)),
                ]
            folio_like_readings = list(
                dict.fromkeys(r for r in previous_readings if abs(len(r) - max_length) <= 1)
            )
            if folio_like_readings:
                last = folio_like_readings
                current_readings = []
                previous_endings = []
                plain_last = spoken_digit_runs(previous_text)
        if not last and not plain_last:
            heard_digits = str(args.get("heard_digits", ""))
            last = _possible_digit_readings(heard_digits, max_length=max_length)
            plain_last = spoken_digit_runs(heard_digits)

        def split_across_messages() -> bool:
            for reading in current_readings:
                if not reading or len(reading) >= max_length or not expected.endswith(reading):
                    continue
                prefix = expected[: -len(reading)]
                if any(ending == prefix for ending in previous_endings):
                    return True
            return False

        if expected in last or expected in current_readings or split_across_messages():
            heard = expected
        else:
            heard = max([*last, "".join(plain_last)], key=len, default="")
        if not heard:
            return _error(
                "no_digits",
                self._copy(
                    "No se entendieron los números. Pide que los repita.",
                    "The numbers were not understood. Ask the caller to repeat them.",
                ),
            )
        if heard == expected:
            return {
                "status": "correct",
                "message": self._copy(
                    "Coincide. Di solo que sí, que lo anotó bien, sin repetir el folio.",
                    "It matches. Say only yes, they wrote it correctly, without repeating "
                    "the case number.",
                ),
            }
        return {
            "status": "different",
            "heard_digit_count": len(heard),
            "expected_digit_count": len(expected),
            "folio_to_say": self._folio_to_say(self.case),
            "message": self._copy(
                "No coincide. Di que hay una diferencia y repite folio_to_say una vez.",
                "It does not match. Say there is a difference and repeat folio_to_say once.",
            ),
        }

    def _folio_to_say(self, case: DisputeCase) -> str:
        prefix, digits = case.folio.split("-", 1)
        return ", ".join(prefix) + ", " + ", ".join(digits)

    def _policy_block(self, charge: Charge, now: datetime) -> dict[str, Any] | None:
        rules = self._bank.rules
        if charge.status is ChargeStatus.PENDING:
            return _error(
                "charge_pending",
                self._copy(
                    "El cargo sigue en proceso y puede cancelarse solo. Se puede reclamar cuando "
                    "quede aplicado.",
                    "The charge is still pending and may cancel itself. It can be disputed "
                    "once it posts.",
                ),
            )
        today = now.astimezone(self._bank.tz).date()
        age_days = (today - charge.charged_at.astimezone(self._bank.tz).date()).days
        if age_days > rules.claim_window_days:
            return _error(
                "outside_claim_window",
                self._copy(
                    f"Pasaron más de {rules.claim_window_days} días. Ofrece transferir con "
                    "reason='out_of_policy'.",
                    f"More than {rules.claim_window_days} days passed. Offer to transfer with "
                    "reason='out_of_policy'.",
                ),
            )
        if charge.amount_cents >= rules.human_review_threshold_cents:
            return _error(
                "human_review_required",
                self._copy(
                    "Por el importe lo revisa una persona. Transfiere con reason='high_amount'.",
                    "Because of the amount, a person reviews it. Transfer with "
                    "reason='high_amount'.",
                ),
            )
        return None

    def _transfer_to_human(self, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            reason = HandoffReason(str(args.get("reason", "")).strip())
        except ValueError:
            return _error(
                "invalid_reason",
                self._copy("Motivo de transferencia no válido.", "Invalid transfer reason."),
            )
        if reason is HandoffReason.IDENTITY_FAILED and not self.identity_locked:
            return _error(
                "attempts_remaining",
                self._copy(
                    "Todavía quedan intentos. Llama a verify_identity con los datos que te dieron.",
                    "Attempts remain. Call verify_identity with the details they gave you.",
                ),
            )
        self.handoff = Handoff(
            reason=reason,
            summary=str(args.get("summary", "")).strip()
            or handoff_labels(self._bank.language)[reason],
            identity_verified=self.identity_verified,
            customer_name=self._bank.customer.full_name if self.identity_verified else None,
            charge=self.selected_charge,
            folio=self.case.folio if self.case else None,
            requested_at=self._clock(),
        )
        return {
            "status": "transfer_requested",
            "reason": reason.value,
            "message": self._copy(
                "Solicitud registrada con el resumen del caso para que siga una persona.",
                "Request registered with the case summary so a person can continue.",
            ),
        }

    def dispatch(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Ejecuta una herramienta y registra la llamada con los datos de identidad ocultos."""
        started_at = self._clock()
        t0 = time.perf_counter()
        handler = self._handlers.get(tool_name)
        if handler is None:
            result = _error(
                "unknown_tool",
                self._copy(f"Herramienta desconocida: {tool_name}", f"Unknown tool: {tool_name}"),
            )
        else:
            try:
                result = handler(arguments)
            except Exception:  # El modelo debe recibir un error y la llamada debe seguir.
                result = _error(
                    "unexpected_error",
                    self._copy(
                        "Error interno. Ofrece pasar con una persona.",
                        "Internal error. Offer to transfer to a person.",
                    ),
                )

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
                "reason": reason_labels(self._bank.language)[case.reason],
                "description": case.description,
                "response_days": case.response_days,
            },
            "handoff": handoff
            and {
                "reason": handoff_labels(self._bank.language)[handoff.reason],
                "summary": handoff.summary,
                "identity_verified": handoff.identity_verified,
                "folio": handoff.folio,
            },
        }

    def build_tools_schema(self) -> ToolsSchema:
        copy = self._copy
        reason_label_map = reason_labels(self._bank.language)
        handoff_label_map = handoff_labels(self._bank.language)
        return ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="verify_identity",
                    description=copy(
                        "Verifica al cliente. Llámala cuando ya tengas los tres datos.",
                        "Verify the caller. Call it once you have all three details.",
                    ),
                    properties={
                        "full_name": {
                            "type": "string",
                            "description": copy("Nombre completo.", "Full name."),
                        },
                        "card_last4": {
                            "type": "string",
                            "description": copy(
                                "Últimos 4 dígitos de la tarjeta, solo números.",
                                "Last 4 digits of the card, numbers only.",
                            ),
                        },
                        "birth_date": {
                            "type": "string",
                            "description": copy(
                                "Fecha de nacimiento en formato YYYY-MM-DD.",
                                "Date of birth in YYYY-MM-DD format.",
                            ),
                        },
                    },
                    required=["full_name", "card_last4", "birth_date"],
                ),
                FunctionSchema(
                    name="find_charges",
                    description=copy(
                        "Busca cargos del cliente verificado. Basta un solo dato; no pidas más "
                        "antes de buscar. Sin filtros devuelve los más recientes.",
                        "Search the verified caller's charges. One detail is enough; do not ask "
                        "for more before searching. Without filters it returns the most recent.",
                    ),
                    properties={
                        "merchant": {
                            "type": "string",
                            "description": copy("Comercio mencionado.", "Merchant mentioned."),
                        },
                        "amount": {
                            "type": "number",
                            "description": copy(
                                "Importe aproximado en pesos.",
                                "Approximate amount in dollars.",
                            ),
                        },
                        "date": {
                            "type": "string",
                            "description": copy(
                                "Fecha aproximada YYYY-MM-DD.", "Approximate date YYYY-MM-DD."
                            ),
                        },
                    },
                    required=[],
                ),
                FunctionSchema(
                    name="open_dispute",
                    description=copy(
                        "Abre la aclaración y devuelve el folio.",
                        "Open the dispute and return the case number.",
                    ),
                    properties={
                        "charge_id": {
                            "type": "string",
                            "description": copy(
                                "charge_id devuelto por find_charges.",
                                "charge_id returned by find_charges.",
                            ),
                        },
                        "reason": {
                            "type": "string",
                            "enum": [r.value for r in DisputeReason],
                            "description": "; ".join(
                                f"{r.value}: {label}" for r, label in reason_label_map.items()
                            ),
                        },
                        "description": {
                            "type": "string",
                            "description": copy(
                                "Lo que contó el cliente, en una o dos frases.",
                                "What the caller described, in one or two sentences.",
                            ),
                        },
                        "customer_confirmed": {
                            "type": "boolean",
                            "description": copy(
                                "true si ya oyó qué cargo es y aceptó abrir la aclaración "
                                '("sí", "ábrela", "de acuerdo").',
                                "true if they already heard which charge it is and agreed to open "
                                'the dispute ("yes", "open it", "go ahead").',
                            ),
                        },
                    },
                    required=["charge_id", "reason", "description", "customer_confirmed"],
                ),
                FunctionSchema(
                    name="check_folio",
                    description=copy(
                        "Compara el folio que el cliente repite con el real. Llámala siempre que "
                        "lo repita o pregunte si lo anotó bien; no lo compares tú.",
                        "Compare the case number the caller repeats with the real one. Call it "
                        "whenever they repeat it or ask whether they wrote it correctly; never "
                        "compare it yourself.",
                    ),
                    properties={
                        "heard_digits": {
                            "type": "string",
                            "description": copy(
                                "Los dígitos exactamente como los dijo el cliente en su último "
                                "mensaje, sin las letras y sin completar ni corregir ninguno.",
                                "The digits exactly as the caller said them in their latest "
                                "message, without letters and without completing or correcting "
                                "any.",
                            ),
                        },
                    },
                    required=["heard_digits"],
                ),
                FunctionSchema(
                    name="transfer_to_human",
                    description=copy(
                        "Registra el pase a una persona con el resumen del caso.",
                        "Register the handoff to a person with the case summary.",
                    ),
                    properties={
                        "reason": {
                            "type": "string",
                            "enum": [r.value for r in HandoffReason],
                            "description": "; ".join(
                                f"{r.value}: {label}" for r, label in handoff_label_map.items()
                            ),
                        },
                        "summary": {
                            "type": "string",
                            "description": copy(
                                "Qué pidió el cliente y qué falta, en lenguaje normal. Sin "
                                "códigos internos, fecha de nacimiento ni dígitos de la tarjeta.",
                                "What the caller asked for and what remains, in plain language. "
                                "No internal codes, date of birth, or card digits.",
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
