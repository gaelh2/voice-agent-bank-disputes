"""Offline checks for the parallel US English bank demo."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from voice_ai_agent.bank.app import create_bank_app
from voice_ai_agent.bank.data import (
    load_demo_bank,
    normalize_bank_locale,
    spoken_digit_interpretations,
    spoken_digit_runs,
)
from voice_ai_agent.bank.prompt import (
    build_bank_duration_limit_message,
    build_bank_duration_warning_message,
    build_bank_greeting,
    build_bank_system_prompt,
)
from voice_ai_agent.bank.speech import create_aura_tts, localized_voice_settings
from voice_ai_agent.bank.tools import BankToolset
from voice_ai_agent.voice.config import VoiceAgentSettings

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
GOOD = {"full_name": "Emily Carter", "card_last4": "4821", "birth_date": "1990-03-14"}


def make_toolset() -> BankToolset:
    return BankToolset(
        bank=load_demo_bank(now=NOW, locale="en-US"), call_id=uuid4(), clock=lambda: NOW
    )


def verified() -> BankToolset:
    toolset = make_toolset()
    assert toolset.dispatch("verify_identity", GOOD)["status"] == "verified"
    return toolset


def dispute(toolset: BankToolset, charge_id: str) -> dict[str, Any]:
    return toolset.dispatch(
        "open_dispute",
        {
            "charge_id": charge_id,
            "reason": "unrecognized",
            "description": "The caller did not make the purchase.",
            "customer_confirmed": True,
        },
    )


def test_english_locale_loads_us_scenario() -> None:
    bank = load_demo_bank(now=NOW, locale="en-US")
    assert bank.language == "en-US"
    assert bank.currency == "USD"
    assert bank.case_prefix == "DSP"
    assert bank.timezone == "America/Chicago"
    assert bank.customer.full_name == "Emily Carter"
    assert len(bank.charges) == 7
    assert normalize_bank_locale("en") == "en-US"
    with pytest.raises(ValueError):
        normalize_bank_locale("fr-FR")


def test_english_prompt_discloses_ai_and_uses_us_dollars() -> None:
    bank = load_demo_bank(now=NOW, locale="en-US")
    greeting = build_bank_greeting(bank)
    assert "artificial intelligence" in greeting
    assert "transcribed" in greeting
    prompt = build_bank_system_prompt(bank, now=NOW)
    assert "US English" in prompt
    assert "dollars" in prompt
    assert "Do you still have your card with you?" in prompt
    for private in ("Emily", "4821", "Northline"):
        assert private not in prompt


def test_english_duration_messages() -> None:
    bank = load_demo_bank(now=NOW, locale="en-US")
    warning = build_bank_duration_warning_message(bank, 30)
    assert "30 seconds left" in warning
    assert "handoff" in warning
    assert "Demo Bank" in build_bank_duration_limit_message(bank)


def test_english_tool_messages_schema_and_case_flow() -> None:
    toolset = make_toolset()
    missing = toolset.dispatch("find_charges", {})
    assert missing["message"] == "Verify the caller's identity first."

    bad = toolset.dispatch("verify_identity", {**GOOD, "birth_date": "1980-03-14"})
    assert "which one failed" in bad["message"]
    assert toolset.dispatch("verify_identity", GOOD)["status"] == "verified"

    result = toolset.dispatch("find_charges", {"merchant": "northline", "amount": 350})
    assert result["status"] == "found"
    charge = result["charges"][0]
    assert charge["currency"] == "USD"
    assert charge["amount"] == "348.00"

    opened = dispute(toolset, "cgo-101")
    assert opened["status"] == "opened"
    assert opened["folio"].startswith("DSP-")
    assert opened["max_response_days"] == 30
    assert opened["folio_to_say"].startswith("D, S, P, ")
    assert toolset.case_panel()["case"]["reason"] == "Unrecognized charge"


def test_english_policy_blocks_and_labels() -> None:
    toolset = verified()
    high = toolset.dispatch("find_charges", {"merchant": "Horizon Travel"})["charges"][0]
    assert high["can_open_case"]["error_code"] == "human_review_required"
    assert "reason='high_amount'" in high["can_open_case"]["message"]

    old = toolset.dispatch("find_charges", {"merchant": "Vital Force"})["charges"][0]
    assert old["can_open_case"]["error_code"] == "outside_claim_window"
    assert "More than 60 days passed" in old["can_open_case"]["message"]

    schema = toolset.build_tools_schema().standard_tools
    find = next(tool for tool in schema if tool.name == "find_charges")
    assert "amount" in find.properties
    assert "dollars" in find.properties["amount"]["description"]


def test_english_spoken_digits_and_folio_check() -> None:
    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": "Northline"})
    digits = dispute(toolset, "cgo-101")["folio"].removeprefix("DSP-")
    words = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
    toolset.caller_texts = [f"It's DSP {' '.join(words[int(d)] for d in digits)}, right?"]
    assert toolset.dispatch("check_folio", {"heard_digits": "999999"})["status"] == "correct"
    assert spoken_digit_runs("zero one two") == ["012"]
    assert spoken_digit_runs("oh, 4821, right?") == ["4821"]
    assert spoken_digit_runs("was it 4821 or not?") == ["4821"]


def test_english_folio_accepts_oh_as_zero_or_filler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("voice_ai_agent.bank.data.secrets.randbelow", lambda _: 801234)
    toolset = verified()
    toolset.dispatch("find_charges", {"merchant": "Northline"})
    assert dispute(toolset, "cgo-101")["folio"] == "DSP-901234"

    toolset.caller_texts = ["It's DSP nine oh one two three four, right?"]
    assert toolset.dispatch("check_folio", {"heard_digits": "999999"})["status"] == "correct"
    toolset.caller_texts = ["Oh, nine zero one two three four, right?"]
    assert toolset.dispatch("check_folio", {"heard_digits": "999999"})["status"] == "correct"
    assert spoken_digit_interpretations("nine oh one eight", max_length=6) == [
        ["9018", "918"]
    ]


def test_english_voice_profile_and_aura_default(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = VoiceAgentSettings(
        deepgram_api_key="x", cartesia_api_key="x", cartesia_voice_id="spanish-voice"
    )
    monkeypatch.setenv("CARTESIA_VOICE_ID_EN", "english-voice")
    localized = localized_voice_settings(settings, "en-US")
    assert localized.deepgram_language == "en-US"
    assert localized.cartesia_language == "en"
    assert localized.cartesia_voice_id == "english-voice"

    spanish_custom = localized_voice_settings(
        settings.model_copy(update={"deepgram_language": "es", "cartesia_language": "es"}),
        "es-MX",
    )
    assert spanish_custom.deepgram_language == "es"
    assert spanish_custom.cartesia_language == "es"
    english_custom = localized_voice_settings(
        settings.model_copy(update={"deepgram_language": "en", "cartesia_language": "en"}),
        "en-US",
    )
    assert english_custom.deepgram_language == "en"
    assert english_custom.cartesia_language == "en"
    monkeypatch.delenv("AURA_VOICE_EN", raising=False)
    monkeypatch.delenv("AURA_VOICE", raising=False)
    aura = create_aura_tts(localized, language="en-US")
    assert type(aura).__name__ == "DeepgramTTSService"


def test_english_app_serves_english_page_and_demo_data() -> None:
    with TestClient(create_bank_app(VoiceAgentSettings(), bank_locale="en-US")) as client:
        page = client.get("/").text
        assert "Demo Bank card disputes" in page
        assert "Start call" in page
        assert "Banco Demo" not in page
        health = client.get("/health").json()
        assert health["locale"] == "en-US"
        demo = client.get("/api/demo-data").json()
        assert demo["currency"] == "USD"
        assert demo["timezone"] == "America/Chicago"
        assert demo["customer"]["full_name"] == "Emily Carter"
        assert demo["charges"][0]["amount_cents"] == 34800
        offer = client.post("/api/offer", json={"sdp": "x", "type": "offer"})
        assert offer.status_code == 503
        assert offer.json()["detail"].startswith("Missing environment variables")
