"""Speakable text helpers: what the agent says must read and sound natural."""

from datetime import date

from onboarding_agent.utils.speech import field_label, spoken_date, spoken_fields, spoken_list


def test_spoken_list():
    assert spoken_list([]) == ""
    assert spoken_list(["S"]) == "S"
    assert spoken_list(["S", "M", "L"]) == "S, M and L"
    assert spoken_list(["S", "M", "L"], last="or") == "S, M or L"
    assert spoken_list(["Rock and roll", "Jazz"], last="or") == "Rock and roll or Jazz"


def test_spoken_fields():
    assert field_label("tshirt_size") == "tshirt size"
    assert spoken_fields(["tshirt_size"]) == "tshirt size"
    assert spoken_fields(["tshirt_size", "visa_expiry", "has_parking"]) == "tshirt size, visa expiry and has parking"


def test_spoken_date_has_no_zero_padding():
    assert spoken_date(date(2026, 12, 7)) == "Monday 7 December 2026"
