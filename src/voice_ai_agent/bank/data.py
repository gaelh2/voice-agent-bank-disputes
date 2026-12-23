"""Banco ficticio en memoria: cliente, cargos, reglas y casos de aclaración."""

from __future__ import annotations

import json
import os
import secrets
import unicodedata
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field

_DATA_DIR = Path(__file__).resolve().parent
_DATA_FILES = {
    "es-MX": _DATA_DIR / "demo_data.json",
    "en-US": _DATA_DIR / "demo_data.en.json",
}
DEFAULT_BANK_LOCALE = "es-MX"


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

REASON_LABELS_EN: dict[DisputeReason, str] = {
    DisputeReason.UNRECOGNIZED: "Unrecognized charge",
    DisputeReason.DUPLICATE: "Duplicate charge",
    DisputeReason.WRONG_AMOUNT: "Incorrect amount",
    DisputeReason.NOT_RECEIVED: "Product or service not received",
    DisputeReason.CANCELLED_SERVICE: "Service already cancelled",
}


def reason_labels(language: str) -> dict[DisputeReason, str]:
    return REASON_LABELS_EN if language.startswith("en") else REASON_LABELS


class BankRules(BaseModel):
    """Plazos e importes de la demo; no representan la política de un banco real."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    max_identity_attempts: int = Field(ge=1)
    claim_window_days: int = Field(ge=1)
    response_days_domestic: int = Field(ge=1)
    response_days_foreign: int = Field(ge=1)
    human_review_threshold_cents: int = Field(
        ge=1,
        validation_alias=AliasChoices(
            "human_review_threshold_cents", "human_review_from_mxn_cents"
        ),
    )

    @property
    def human_review_from_mxn_cents(self) -> int:
        """Nombre anterior conservado para compatibilidad con la demo en español."""
        return self.human_review_threshold_cents


class Customer(BaseModel):
    model_config = ConfigDict(frozen=True)

    customer_id: str
    full_name: str
    birth_date: date
    card_last4: str = Field(pattern=r"^\d{4}$")


class Charge(BaseModel):
    model_config = ConfigDict(frozen=True, populate_by_name=True)

    charge_id: str
    merchant: str
    amount_cents: int = Field(
        gt=0, validation_alias=AliasChoices("amount_cents", "amount_mxn_cents")
    )
    charged_at: AwareDatetime
    status: ChargeStatus = ChargeStatus.POSTED
    foreign: bool = False

    @property
    def amount_mxn_cents(self) -> int:
        """Nombre anterior conservado para compatibilidad con la demo en español."""
        return self.amount_cents


class DisputeCase(BaseModel):
    model_config = ConfigDict(frozen=True)

    folio: str
    charge: Charge
    reason: DisputeReason
    description: str
    opened_at: AwareDatetime
    response_days: int


def normalize_bank_locale(value: str | None) -> str:
    normalized = (value or DEFAULT_BANK_LOCALE).strip().replace("_", "-")
    if normalized.lower() in {"en", "en-us"}:
        return "en-US"
    if normalized.lower() in {"es", "es-mx", "es-419"}:
        return "es-MX"
    raise ValueError("BANK_LOCALE debe ser 'es-MX' o 'en-US'.")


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
_DIGIT_WORDS.update(
    {
        word: str(digit)
        for digit, word in enumerate(
            ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
        )
    }
)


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


def spoken_digit_interpretations(text: str, *, max_length: int) -> list[list[str]]:
    """Grupos con variantes para «oh»/«o»: pueden ser cero o una muletilla."""
    groups: list[list[str]] = []
    current: list[tuple[str, bool]] = []

    def close_group() -> None:
        nonlocal current
        if not any(not ambiguous for _, ambiguous in current):
            current = []
            return
        variants = [""]
        for digit, ambiguous in current:
            if ambiguous:
                expanded = [variant + digit for variant in variants] + variants
            else:
                expanded = [variant + digit for variant in variants]
            variants = list(dict.fromkeys(v for v in expanded if len(v) <= max_length))
        groups.append(variants)
        current = []

    for token in normalize_text(text).split():
        digits = _DIGIT_WORDS.get(token, token)
        if digits.isdecimal():
            current.append((digits, False))
        elif token in {"oh", "o"}:
            current.append(("0", True))
        else:
            close_group()
    close_group()
    return groups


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
        language: str = DEFAULT_BANK_LOCALE,
        currency: str = "MXN",
        case_prefix: str = "ACL",
    ) -> None:
        self.bank_name = bank_name
        self.tz = ZoneInfo(timezone)
        self.timezone = timezone
        self.rules = rules
        self.customer = customer
        self.charges = charges
        self.language = normalize_bank_locale(language)
        self.currency = currency
        self.case_prefix = case_prefix.upper()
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

        def new_folio() -> str:
            return f"{self.case_prefix}-{secrets.randbelow(900_000) + 100_000}"

        folio = new_folio()
        while folio in used:
            folio = new_folio()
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


def load_demo_bank(*, now: datetime, locale: str | None = None) -> DemoBank:
    """Carga los datos ficticios y coloca los cargos en fechas relativas a `now`."""
    language = normalize_bank_locale(locale or os.environ.get("BANK_LOCALE"))
    raw = json.loads(_DATA_FILES[language].read_text(encoding="utf-8"))
    tz = ZoneInfo(raw["timezone"])
    today = now.astimezone(tz).date()
    charges = [
        Charge(
            charge_id=item["charge_id"],
            merchant=item["merchant"],
            amount_cents=item.get("amount_cents", item.get("amount_mxn_cents")),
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
        language=raw.get("language", language),
        currency=raw.get("currency", "MXN" if language == "es-MX" else "USD"),
        case_prefix=raw.get("case_prefix", "ACL" if language == "es-MX" else "DSP"),
    )
