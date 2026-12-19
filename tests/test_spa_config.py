"""Pruebas unitarias de la configuración y catálogo del spa."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from voice_ai_agent.config import SpaConfig, load_spa_config


def test_default_spa_catalog_matches_requirements() -> None:
    config = load_spa_config()

    assert config.currency == "MXN"
    assert config.transfer_rules.always_transfer_on_refund is True
    assert config.transfer_rules.transfer_on_explicit_human_request is True
    assert config.transfer_rules.transfer_on_unresolvable is True
    assert config.assumptions.timezone == "America/Mexico_City"
    assert config.assumptions.default_max_concurrent_per_service == 2

    by_code = {svc.code: svc for svc in config.services}
    assert set(by_code) == {"manicure", "pedicure", "full_body_massage", "facial"}

    assert by_code["manicure"].duration_minutes == 120
    assert by_code["manicure"].price_mxn_cents == 25000

    assert by_code["pedicure"].duration_minutes == 120
    assert by_code["pedicure"].price_mxn_cents == 25000

    assert by_code["full_body_massage"].duration_minutes == 60
    assert by_code["full_body_massage"].price_mxn_cents == 50000

    assert by_code["facial"].duration_minutes == 30
    assert by_code["facial"].price_mxn_cents == 20000


def test_spa_config_rejects_duplicate_service_codes(tmp_path: Path) -> None:
    bad_file = tmp_path / "spa_bad.json"
    bad_file.write_text(
        """
        {
          "business_name": "Spa Test",
          "currency": "MXN",
          "assumptions": {
            "note": "test",
            "timezone": "America/Mexico_City",
            "default_max_concurrent_per_service": 1,
            "business_hours": {}
          },
          "transfer_rules": { "always_transfer_on_refund": true },
          "services": [
            {
              "code": "facial",
              "name": "Facial A",
              "duration_minutes": 30,
              "price_mxn_cents": 20000
            },
            {
              "code": "facial",
              "name": "Facial B",
              "duration_minutes": 30,
              "price_mxn_cents": 20000
            }
          ]
        }
        """,
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_spa_config(bad_file)


def test_spa_config_rejects_invalid_timezone() -> None:
    base = load_spa_config().model_dump()
    base["assumptions"]["timezone"] = "Not/A_Real_Zone"

    with pytest.raises(ValidationError):
        SpaConfig.model_validate(base)


def test_spa_config_rejects_invalid_business_hours() -> None:
    # Hora imposible ("99:99")
    bad_time = load_spa_config().model_dump()
    bad_time["assumptions"]["business_hours"]["monday"] = {"open": "09:00", "close": "99:99"}
    with pytest.raises(ValidationError):
        SpaConfig.model_validate(bad_time)

    # open >= close
    inverted = load_spa_config().model_dump()
    inverted["assumptions"]["business_hours"]["tuesday"] = {"open": "19:00", "close": "09:00"}
    with pytest.raises(ValidationError):
        SpaConfig.model_validate(inverted)

    equal = load_spa_config().model_dump()
    equal["assumptions"]["business_hours"]["wednesday"] = {"open": "10:00", "close": "10:00"}
    with pytest.raises(ValidationError):
        SpaConfig.model_validate(equal)

    # Nombre de día inválido
    bad_day = load_spa_config().model_dump()
    bad_day["assumptions"]["business_hours"]["lunes"] = {"open": "09:00", "close": "19:00"}
    with pytest.raises(ValidationError):
        SpaConfig.model_validate(bad_day)
