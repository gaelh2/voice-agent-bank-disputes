"""Banco ficticio en memoria: cliente, cargos, reglas y casos de aclaración."""

from __future__ import annotations

import json
import secrets
import unicodedata
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_DEMO_DATA = Path(__file__).resolve().parent / "demo_data.json"


class ChargeStatus(StrEnum):
    POSTED = "posted"
    PENDING = "pending"


class DisputeReason(StrEnum):
    UNRECOGNIZED = "unrecognized"
    DUPLICATE = "duplicate"
    WRONG_AMOUNT = "wrong_amount"
    NOT_RECEIVED = "not_received"
    CANCELLED_SERVICE = "cancelled_service"


REASON_LABELS: dict[DisputeReason, str] = {
    DisputeReason.UNRECOGNIZED: "No reconoce el cargo",
    DisputeReason.DUPLICATE: "Cargo duplicado",
    DisputeReason.WRONG_AMOUNT: "Importe incorrecto",
    DisputeReason.NOT_RECEIVED: "No recibió el producto o servicio",
    DisputeReason.CANCELLED_SERVICE: "Servicio ya cancelado",
}


class BankRules(BaseModel):
    """Plazos del art. 23 de la LTOSF; intentos y monto de revisión son supuestos de la demo."""

    model_config = ConfigDict(frozen=True)

    max_identity_attempts: int = Field(ge=1)
    claim_window_days: int = Field(ge=1)
    response_days_domestic: int = Field(ge=1)
    response_days_foreign: int = Field(ge=1)
    human_review_from_mxn_cents: int = Field(ge=1)


class Customer(BaseModel):
    model_config = ConfigDict(frozen=True)

    customer_id: str
    full_name: str
    birth_date: date
    card_last4: str = Field(pattern=r"^\d{4}$")


class Charge(BaseModel):
    model_config = ConfigDict(frozen=True)

    charge_id: str
    merchant: str
    amount_mxn_cents: int = Field(gt=0)
    charged_at: AwareDatetime
    status: ChargeStatus = ChargeStatus.POSTED
    foreign: bool = False


class DisputeCase(BaseModel):
    model_config = ConfigDict(frozen=True)

    folio: str
    charge: Charge
    reason: DisputeReason
    description: str
    opened_at: AwareDatetime
    response_days: int


def normalize_text(value: str) -> str:
    """Minúsculas, sin acentos ni puntuación, para comparar lo que transcribe el STT."""
    decomposed = unicodedata.normalize("NFD", value.lower())
    without_accents = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return " ".join("".join(c if c.isalnum() else " " for c in without_accents).split())


_DIGIT_WORDS = {
    word: str(digit)
    for digit, word in enumerate(
        ("cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve")
    )
}


def spoken_digit_runs(text: str) -> list[str]:
    """Grupos de dígitos seguidos: "es ACL 9 0, uno 8" da ["9018"]."""
    runs = [""]
    for token in normalize_text(text).split():
        digits = _DIGIT_WORDS.get(token, token)
        if digits.isdecimal():
            runs[-1] += digits
        elif runs[-1]:
            runs.append("")
    return [run for run in runs if run]


def _similar(left: str, right: str, threshold: float) -> bool:
    return SequenceMatcher(None, left, right).ratio() >= threshold


def names_match(provided: str, registered: str) -> bool:
    """Exige nombre y al menos un apellido, tolerando variantes de transcripción."""
    words = normalize_text(provided).split()
    first_name, *surnames = normalize_text(registered).split()
    return any(_similar(w, first_name, 0.8) for w in words) and any(
        _similar(w, surname, 0.8) for w in words for surname in surnames
    )


def merchant_matches(query: str, merchant: str) -> bool:
    """Compara palabra por palabra y también todo junto ("electronorte")."""
    wanted, registered = normalize_text(query), normalize_text(merchant)
    if len(wanted) > 3 and wanted.replace(" ", "") in registered.replace(" ", ""):
        return True
    return any(
        _similar(q, m, 0.78)
        for q in wanted.split()
        for m in registered.split()
        if len(q) > 3 and len(m) > 3
    )


class DemoBank:
    """Sistema bancario falso. Guarda los casos en memoria; se borra al apagar el servidor."""

    def __init__(
        self,
        *,
        bank_name: str,
        timezone: str,
        rules: BankRules,
        customer: Customer,
        charges: list[Charge],
    ) -> None:
        self.bank_name = bank_name
        self.tz = ZoneInfo(timezone)
        self.rules = rules
        self.customer = customer
        self.charges = charges
        self._cases: dict[str, DisputeCase] = {}

    def identity_matches(self, *, full_name: str, card_last4: str, birth_date: date) -> bool:
        return (
            names_match(full_name, self.customer.full_name)
            and card_last4 == self.customer.card_last4
            and birth_date == self.customer.birth_date
        )

    def get_case(self, charge_id: str) -> DisputeCase | None:
        return self._cases.get(charge_id)

    def open_case(
        self,
        *,
        charge: Charge,
        reason: DisputeReason,
        description: str,
        now: datetime,
    ) -> DisputeCase:
        """Abre un caso por cargo. Repetir la petición devuelve el mismo folio."""
        existing = self._cases.get(charge.charge_id)
        if existing is not None:
            return existing
        used = {case.folio for case in self._cases.values()}
        folio = f"ACL-{secrets.randbelow(900_000) + 100_000}"
        while folio in used:
            folio = f"ACL-{secrets.randbelow(900_000) + 100_000}"
        case = DisputeCase(
            folio=folio,
            charge=charge,
            reason=reason,
            description=description,
            opened_at=now,
            response_days=(
                self.rules.response_days_foreign
                if charge.foreign
                else self.rules.response_days_domestic
            ),
        )
        self._cases[charge.charge_id] = case
        return case


def load_demo_bank(*, now: datetime) -> DemoBank:
    """Carga los datos ficticios y coloca los cargos en fechas relativas a `now`."""
    raw = json.loads(_DEMO_DATA.read_text(encoding="utf-8"))
    tz = ZoneInfo(raw["timezone"])
    today = now.astimezone(tz).date()
    charges = [
        Charge(
            charge_id=item["charge_id"],
            merchant=item["merchant"],
            amount_mxn_cents=item["amount_mxn_cents"],
            charged_at=datetime.combine(
                today - timedelta(days=item["days_ago"]),
                time.fromisoformat(item["time"]),
                tzinfo=tz,
            ),
            status=ChargeStatus(item.get("status", "posted")),
            foreign=item.get("foreign", False),
        )
        for item in raw["charges"]
    ]
    return DemoBank(
        bank_name=raw["bank_name"],
        timezone=raw["timezone"],
        rules=BankRules(**raw["rules"]),
        customer=Customer(**raw["customer"]),
        charges=charges,
    )
