"""Pruebas de la demo bancaria (ADR 0010), sin claves externas."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from fastapi.testclient import TestClient

from voice_ai_agent.bank.app import create_bank_app
from voice_ai_agent.bank.data import load_demo_bank, names_match
from voice_ai_agent.bank.latency import latency_summary, percentile
from voice_ai_agent.bank.prompt import build_bank_greeting, build_bank_system_prompt
from voice_ai_agent.bank.speech import LeadingSilenceTrimmer, create_tts
from voice_ai_agent.bank.tools import BankToolset, last_caller_texts
from voice_ai_agent.domain import ToolCall, Turn, TurnSpeaker
from voice_ai_agent.voice.config import VoiceAgentSettings

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("America/Mexico_City"))
GOOD = {"full_name": "Mariana Torres", "card_last4": "4821", "birth_date": "1990-03-14"}


def make_toolset(records: list[ToolCall] | None = None) -> BankToolset:
    return BankToolset(
        bank=load_demo_bank(now=NOW),
        call_id=uuid4(),
        clock=lambda: NOW,
        on_tool_call=records.append if records is not None else None,
    )


def verified() -> BankToolset:
    toolset = make_toolset()
    assert toolset.dispatch("verify_identity", GOOD)["status"] == "verified"
    return toolset


def dispute(toolset: BankToolset, charge_id: str, **changes: Any) -> dict[str, Any]:
    args = {
        "charge_id": charge_id,
        "reason": "unrecognized",
        "description": "No hizo la compra.",
        "customer_confirmed": True,
    }
    return toolset.dispatch("open_dispute", {**args, **changes})


def test_nothing_is_revealed_or_opened_before_identity() -> None:
    toolset = make_toolset()
    assert toolset.dispatch("find_charges", {})["error_code"] == "identity_required"
    assert dispute(toolset, "cgo-101")["error_code"] == "identity_required"
    panel = toolset.case_panel()
    assert panel["charge"] is None and panel["identity"]["customer_name"] is None


@pytest.mark.parametrize(
    "wrong",
    [{"full_name": "Laura Torres"}, {"card_last4": "4822"}, {"birth_date": "1990-03-15"}],
)
def test_wrong_detail_never_says_which_and_locks_after_three(wrong: dict[str, str]) -> None:
    toolset = make_toolset()
    first = toolset.dispatch("verify_identity", {**GOOD, **wrong})
    assert first["error_code"] == "identity_mismatch"
    assert "sin decir cuál" in first["message"]
    assert "Repite los tres como los entendiste" in first["message"]
    assert "1990" not in str(first) and "4821" not in str(first)
    toolset.dispatch("verify_identity", {**GOOD, **wrong})
    third = toolset.dispatch("verify_identity", {**GOOD, **wrong})
    assert third["error_code"] == "identity_locked"
    # Con los intentos agotados, ni los datos correctos abren la cuenta.
    assert toolset.dispatch("verify_identity", GOOD)["error_code"] == "identity_locked"
    assert toolset.dispatch("find_charges", {})["error_code"] == "identity_required"


def test_a_corrected_year_verifies_on_the_next_attempt() -> None:
    toolset = make_toolset()
    misheard = {**GOOD, "birth_date": "1980-03-14"}
    assert toolset.dispatch("verify_identity", misheard)["error_code"] == "identity_mismatch"
    assert toolset.dispatch("verify_identity", GOOD)["status"] == "verified"


def test_incomplete_data_does_not_spend_an_attempt() -> None:
    toolset = make_toolset()
    result = toolset.dispatch("verify_identity", {**GOOD, "card_last4": "48"})
    assert result["error_code"] == "incomplete_data"
    assert toolset.failed_attempts == 0


def test_name_needs_first_name_and_a_surname() -> None:
    assert names_match("mariana tores", "Mariana Torres Vega")
    assert not names_match("Mariana", "Mariana Torres Vega")
    assert not names_match("Torres Vega", "Mariana Torres Vega")


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"merchant": "electronorte", "amount_mxn": 3500}, {"cgo-101"}),
        ({"merchant": "Electro Norte"}, {"cgo-101"}),
        ({"amount_mxn": 3500}, {"cgo-101"}),
        ({"merchant": "la colmena"}, {"cgo-102", "cgo-103"}),
        ({"merchant": "cafe arcadia"}, {"cgo-105"}),
    ],
)
def test_finds_charges_the_way_people_describe_them(
    filters: dict[str, Any], expected: set[str]
) -> None:
    result = verified().dispatch("find_charges", filters)
    assert {c["charge_id"] for c in result["charges"]} == expected


def test_opens_case_once_and_returns_same_folio() -> None:
    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": "Electro Norte"})
    unconfirmed = dispute(toolset, "cgo-101", customer_confirmed=False)
    assert unconfirmed["error_code"] == "confirmation_required"

    opened = dispute(toolset, "cgo-101")
    assert opened["status"] == "opened"
    assert opened["max_response_days"] == 45
    assert opened["folio_to_say"].replace(", ", "") == opened["folio"].replace("-", "")
    again = dispute(toolset, "cgo-101")
    assert (again["status"], again["folio"]) == ("already_open", opened["folio"])
    assert toolset.case_panel()["case"]["folio"] == opened["folio"]


def test_cannot_dispute_a_charge_the_agent_never_looked_up() -> None:
    assert dispute(verified(), "cgo-101")["error_code"] == "unknown_charge"


@pytest.mark.parametrize(
    ("merchant", "charge_id", "code"),
    [
        ("Viajes Horizonte", "cgo-104", "human_review_required"),
        ("Café Arcadia", "cgo-105", "charge_pending"),
        ("Gimnasio", "cgo-107", "outside_claim_window"),
    ],
)
def test_policy_stops_cases_that_need_a_person_or_time(
    merchant: str, charge_id: str, code: str
) -> None:
    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": merchant})
    assert dispute(toolset, charge_id)["error_code"] == code
    assert toolset.case is None


def test_foreign_charge_has_longer_deadline() -> None:
    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": "Pantalla Azul"})
    assert dispute(toolset, "cgo-106", reason="cancelled_service")["max_response_days"] == 180


def test_handoff_carries_context_only_when_verified() -> None:
    anonymous = make_toolset()
    anonymous.dispatch("transfer_to_human", {"reason": "human_request", "summary": "Pide persona."})
    assert anonymous.handoff is not None
    assert anonymous.handoff.customer_name is None

    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": "Viajes Horizonte"})
    toolset.dispatch("transfer_to_human", {"reason": "high_amount", "summary": "No lo reconoce."})
    assert toolset.handoff is not None
    assert toolset.handoff.customer_name == "Mariana Torres Vega"
    assert toolset.handoff.charge is not None
    assert toolset.handoff.charge.charge_id == "cgo-104"


def test_model_cannot_give_up_on_identity_before_attempts_run_out() -> None:
    toolset = make_toolset()
    toolset.dispatch("verify_identity", {**GOOD, "card_last4": "0000"})
    early = toolset.dispatch("transfer_to_human", {"reason": "identity_failed", "summary": "x"})
    assert early["error_code"] == "attempts_remaining"
    assert toolset.handoff is None


def test_search_warns_when_a_charge_needs_a_person() -> None:
    toolset = verified()
    big = toolset.dispatch("find_charges", {"merchant": "Viajes Horizonte"})["charges"][0]
    assert big["can_open_case"]["error_code"] == "human_review_required"
    normal = toolset.dispatch("find_charges", {"merchant": "Electro Norte"})["charges"][0]
    assert normal["can_open_case"] == "yes"


def test_second_identical_charge_is_listed_last() -> None:
    charges = verified().dispatch("find_charges", {"merchant": "Colmena"})["charges"]
    assert [c["charge_id"] for c in charges] == ["cgo-102", "cgo-103"]


def test_repeated_folio_is_compared_by_code() -> None:
    toolset = verified()
    assert toolset.dispatch("check_folio", {"heard_digits": "1"})["error_code"] == "no_case"
    toolset.dispatch("find_charges", {"merchant": "Electro Norte"})
    digits = dispute(toolset, "cgo-101")["folio"].removeprefix("ACL-")

    def check(heard: str) -> dict[str, Any]:
        return toolset.dispatch("check_folio", {"heard_digits": heard})

    for heard in (digits, " ".join(digits), f"ACL {digits[:2]} {digits[2:4]} {digits[4:]}"):
        assert check(heard)["status"] == "correct"
    changed = digits[:-1] + str((int(digits[-1]) + 1) % 10)
    for heard in (changed, digits[:-1], digits + "8"):
        result = check(heard)
        assert result["status"] == "different"
        assert result["folio_to_say"] == "A, C, L, " + ", ".join(digits)
    assert check("ACL")["error_code"] == "no_digits"

    # Manda la transcripción: no importa si el modelo copia mal o "arregla" los dígitos.
    words = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"]
    for said in (
        f"Es ACL {' '.join(digits)}. ¿Es correcto? Y son 45 días, ¿verdad?",
        f"Es ACL {' '.join(words[int(d)] for d in digits)}, ¿verdad?",
        f"Es {digits[:3]}, este, {digits[3:]}.",
    ):
        toolset.caller_texts = [said]
        assert check(changed)["status"] == "correct"
    toolset.caller_texts = [f"Es ACL {digits[:3]}", f"{digits[3:]}, ¿verdad?"]
    assert check(changed)["status"] == "correct"
    toolset.caller_texts = [
        f"Es ACL {digits[:2]}",
        f"{digits[2:]}, y son 30 días, ¿verdad?",
    ]
    assert check(changed)["status"] == "correct"
    toolset.caller_texts = [f"Es ACL {' '.join(changed)}, ¿verdad?"]
    assert check(digits)["status"] == "different"
    toolset.caller_texts = [
        f"Es ACL {' '.join(digits)}.",
        f"Perdón, era {' '.join(changed)}, ¿verdad?",
    ]
    assert check(digits)["status"] == "different"
    toolset.caller_texts = [f"Es ACL {' '.join(digits + '8')}, ¿verdad?"]
    assert check(digits)["status"] == "different"
    toolset.caller_texts = [
        f"Es ACL {' '.join(digits)}.",
        f"Perdón, era {' '.join(digits + '8')}, ¿verdad?",
    ]
    assert check(digits)["status"] == "different"
    toolset.caller_texts = [f"Es ACL 9{digits[:2]}", f"{digits[2:]}, ¿verdad?"]
    assert check(changed)["status"] == "different"
    toolset.caller_texts = [f"Es ACL {' '.join(digits)}.", "¿Lo anoté bien?"]
    assert check(changed)["status"] == "correct"
    for amount in ("348", "742.30"):
        toolset.caller_texts = [f"Sí, eran {amount} pesos.", "¿Lo anoté bien?"]
        assert toolset.dispatch("check_folio", {"heard_digits": ""})["error_code"] == "no_digits"
    for wrong in (digits[:-1], digits + "8"):
        toolset.caller_texts = [f"Es ACL {wrong}.", "¿Lo anoté bien?"]
        assert toolset.dispatch("check_folio", {"heard_digits": ""})["status"] == "different"


def test_last_caller_texts_come_from_the_conversation() -> None:
    messages = [
        {"role": "user", "content": "Hola"},
        {"role": "assistant", "content": "Tu folio es 1"},
        {"role": "user", "content": [{"type": "text", "text": "Es 12"}]},
        {"role": "tool", "content": "9"},
        {"role": "user", "content": "34"},
    ]
    assert last_caller_texts(messages) == ["Es 12", "34"]


def test_voice_provider_can_be_switched(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = VoiceAgentSettings(
        deepgram_api_key="x", cartesia_api_key="x", cartesia_voice_id="voz"
    )
    monkeypatch.delenv("BANK_TTS", raising=False)
    assert type(create_tts(settings)).__name__ == "CartesiaTTSService"
    monkeypatch.setenv("BANK_TTS", "deepgram")
    assert type(create_tts(settings)).__name__ == "DeepgramTTSService"


def test_leading_silence_is_removed_but_later_pauses_stay() -> None:
    trimmer = LeadingSilenceTrimmer()
    silence = np.zeros(2400, dtype=np.int16)
    voice = np.full(100, 5000, dtype=np.int16)
    assert trimmer.trim(silence.tobytes()) == b""
    tail = np.concatenate([voice, silence])
    assert trimmer.trim(np.concatenate([silence, tail]).tobytes()) == tail.tobytes()


def test_identity_data_is_masked_in_tool_log() -> None:
    records: list[ToolCall] = []
    make_toolset(records).dispatch("verify_identity", GOOD)
    dumped = records[0].model_dump_json()
    assert "4821" not in dumped and "1990-03-14" not in dumped


def test_unexpected_input_returns_error_instead_of_breaking_the_call() -> None:
    toolset = verified()
    assert toolset.dispatch("find_charges", {"amount_mxn": "mucho"})["status"] == "error"
    assert toolset.dispatch("transfer_to_human", {"reason": "x"})["status"] == "error"
    assert toolset.dispatch("borrar_todo", {})["error_code"] == "unknown_tool"


def test_prompt_discloses_ai_and_does_not_contain_customer_data() -> None:
    bank = load_demo_bank(now=NOW)
    greeting = build_bank_greeting(bank)
    assert "inteligencia artificial" in greeting and "transcrita" in greeting
    prompt = build_bank_system_prompt(bank, now=NOW)
    for secret in ("Mariana", "4821", "Electro Norte"):
        assert secret not in prompt


def test_bank_app_serves_page_and_refuses_calls_without_keys() -> None:
    with TestClient(create_bank_app(VoiceAgentSettings())) as client:
        assert "Banco Demo" in client.get("/").text
        assert client.get("/api/calls/latest").json() == {"call": None}
        assert len(client.get("/api/demo-data").json()["charges"]) == 7
        response = client.post("/api/offer", json={"sdp": "x", "type": "offer"})
        assert response.status_code == 503


def _agent_turn(seq: int, mouth_to_ear_ms: int | None) -> Turn:
    return Turn(
        call_id=uuid4(),
        sequence_number=seq,
        speaker=TurnSpeaker.AGENT,
        transcript="Claro.",
        started_at=NOW,
        ended_at=NOW,
        llm_ttft_ms=400,
        mouth_to_ear_ms=mouth_to_ear_ms,
    )


def test_latency_summary_uses_measured_agent_turns_only() -> None:
    turns = [_agent_turn(i, ms) for i, ms in enumerate([900, 1100, 1000, 2400, None], 1)]
    turns.append(
        Turn(
            call_id=uuid4(),
            sequence_number=9,
            speaker=TurnSpeaker.CALLER,
            transcript="Hola",
            started_at=NOW,
            ended_at=NOW,
            mouth_to_ear_ms=50,
        )
    )
    summary = latency_summary(turns)
    assert summary["turns"] == 4
    assert summary["stages"]["mouth_to_ear_ms"] == {"p50": 1000, "p95": 2400, "n": 4}
    assert summary["stages"]["llm_ttft_ms"]["n"] == 4
    assert summary["stages"]["stt_ms"] == {"p50": None, "p95": None, "n": 0}


def test_percentile_returns_a_measured_value() -> None:
    assert percentile([], 50) is None
    assert percentile([700], 95) == 700
    assert percentile(list(range(1, 101)), 95) == 95


def test_bank_app_latency_is_empty_before_any_call() -> None:
    with TestClient(create_bank_app(VoiceAgentSettings())) as client:
        body = client.get("/api/latency").json()
        assert body["calls"] == 0 and body["turns"] == 0
