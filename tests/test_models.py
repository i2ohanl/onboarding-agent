from datetime import date

import pytest
from pydantic import ValidationError

from onboarding_agent.models import (
    CompanyConfig, Conditions, CustomFieldDef, DataOwner, Employee, MemoryItem, PersonaOverrides,
    PolicyDocument, ProgressionConfig, UserMemory, validate_conditions,
    coerce_custom_fields, validate_custom_fields,
)
from onboarding_agent.models.company.company import ConnectorConfig


# ---- Conditions -------------------------------------------------------------

def test_empty_conditions_match_everyone(london_employee):
    assert Conditions().matches(london_employee)
    assert Conditions().is_unrestricted
    assert Conditions({"location": []}).is_unrestricted  # empty list = no restriction


def test_conditions_are_case_insensitive_and(london_employee, austin_contractor):
    c = Conditions({"location": ["LONDON"], "employment_type": ["Full_Time", "part_time"]})
    assert c.matches(london_employee)
    assert not c.matches(austin_contractor)
    assert not Conditions({"location": ["London"], "role": ["Engineer"]}).matches(london_employee)


def test_conditions_can_use_custom_fields(london_employee):
    engineering = Conditions({"department": ["Engineering"]})
    assert not engineering.matches(london_employee)  # no department value -> no match
    in_eng = london_employee.model_copy(update={"custom_fields": {"department": "engineering"}})
    assert engineering.matches(in_eng)


def test_conditions_only_compare_strings(london_employee):
    emp = london_employee.model_copy(update={"custom_fields": {"is_manager": True}})
    assert not Conditions({"is_manager": ["true"]}).matches(emp)


def test_condition_keys_must_be_attribute_names():
    with pytest.raises(ValidationError, match="attribute names"):
        Conditions({"Employment Type": ["full_time"]})


def test_validate_conditions_against_company_attributes():
    defs = [
        CustomFieldDef(name="department", allowed_values=["Engineering", "Sales"]),
        CustomFieldDef(name="desk_number", type="number"),
    ]
    ok = Conditions({"location": ["Anywhere"], "department": ["engineering"]})
    assert validate_conditions(ok, defs, "t") == []

    bad = Conditions({"locations": ["London"], "department": ["Enginering"], "desk_number": ["12"]})
    problems = validate_conditions(bad, defs, "task 'x'")
    assert len(problems) == 3
    assert "task 'x': unknown attribute 'locations'" in problems[0]
    assert "['enginering'] not in allowed values for 'department'" in problems[1]
    assert "conditions only support string fields" in problems[2]


# ---- Employee custom fields ---------------------------------------------------

DEFS = [
    CustomFieldDef(name="tshirt_size", allowed_values=["S", "M", "L"]),
    CustomFieldDef(name="desk_number", type="number", required=True),
]


def test_custom_fields_valid():
    assert validate_custom_fields({"tshirt_size": "M", "desk_number": 12}, DEFS) == []


def test_custom_fields_reports_every_problem():
    problems = validate_custom_fields({"tshirt_size": "XXXL", "shoe": "9", "desk_number": True}, DEFS)
    assert set(problems) == {
        "unknown custom field 'shoe'",
        "custom field 'tshirt_size' must be one of ['S', 'M', 'L']",
        "custom field 'desk_number' must be a number",
    }
    assert validate_custom_fields({}, DEFS) == ["custom field 'desk_number' is required"]


def test_custom_values_are_coerced_to_declared_types():
    defs = [
        CustomFieldDef(name="visa_expiry", type="date"),
        CustomFieldDef(name="desk_number", type="number"),
        CustomFieldDef(name="weekly_hours", type="number"),
        CustomFieldDef(name="has_parking", type="boolean"),
        CustomFieldDef(name="tshirt_size", allowed_values=["S", "M", "L"]),
    ]
    raw = {"visa_expiry": "2027-01-31", "desk_number": "12", "weekly_hours": "37.5",
           "has_parking": 1, "tshirt_size": " m ", "extra": "kept"}
    assert coerce_custom_fields(raw, defs) == {
        "visa_expiry": date(2027, 1, 31), "desk_number": 12, "weekly_hours": 37.5,
        "has_parking": True, "tshirt_size": "M", "extra": "kept",
    }
    coerced = coerce_custom_fields(raw, defs)
    del coerced["extra"]
    assert validate_custom_fields(coerced, defs) == []


def test_long_integers_keep_every_digit():
    defs = [CustomFieldDef(name="badge_number", type="number")]
    assert coerce_custom_fields({"badge_number": "12345678901234567891"}, defs) == {
        "badge_number": 12345678901234567891
    }


def test_unclear_values_are_left_for_validation_to_report():
    defs = [
        CustomFieldDef(name="visa_expiry", type="date"),
        CustomFieldDef(name="desk_number", type="number"),
        CustomFieldDef(name="has_parking", type="boolean"),
    ]
    raw = {"visa_expiry": "next year", "desk_number": "nan", "has_parking": 2}
    coerced = coerce_custom_fields(raw, defs)
    assert coerced == raw
    assert len(validate_custom_fields(coerced, defs)) == 3


def test_allowed_values_ignore_case():
    assert validate_custom_fields({"tshirt_size": "m", "desk_number": 1}, DEFS) == []


@pytest.mark.parametrize("kwargs, message", [
    ({"name": "location"}, "clashes with a standard attribute"),
    ({"name": "desk_number", "type": "number", "allowed_values": ["1"]}, "only applies to string fields"),
])
def test_custom_field_definition_rules(kwargs, message):
    with pytest.raises(ValidationError, match=message):
        CustomFieldDef(**kwargs)


# ---- Data ownership -----------------------------------------------------------

def test_data_owner_tags():
    assert Employee.__data_owner__ is DataOwner.ORG
    assert PolicyDocument.__data_owner__ is DataOwner.ORG
    assert MemoryItem.__data_owner__ is DataOwner.USER
    assert PersonaOverrides.__data_owner__ is DataOwner.USER


def test_memory_item_length_limit():
    now = "2026-11-13T10:00:00Z"
    with pytest.raises(ValidationError, match="content\n  String should have at most 500 characters"):
        MemoryItem(id="m1", user_id="u1", kind="fact", content="x" * 501, source="user", created_at=now, updated_at=now)


def test_memory_is_strict_and_capped():
    from onboarding_agent.models.persona.memory import MAX_MEMORY_ITEMS

    now = "2026-11-15T10:00:00Z"
    item = {"user_id": "u1", "kind": "fact", "content": "Has a dog called Miso", "source": "user", "created_at": now, "updated_at": now}
    with pytest.raises(ValidationError, match="Extra inputs"):
        MemoryItem(id="m1", **item, visible_to_hr=True)
    UserMemory(user_id="u1", items=[{"id": f"m{i}", **item} for i in range(MAX_MEMORY_ITEMS)])
    with pytest.raises(ValidationError, match=f"at most {MAX_MEMORY_ITEMS} items"):
        UserMemory(user_id="u1", items=[{"id": f"m{i}", **item} for i in range(MAX_MEMORY_ITEMS + 1)])


# ---- Policies -----------------------------------------------------------------

def test_policy_citation_label():
    policy = PolicyDocument(policy_id="annual-leave", title="Annual leave", content="...")
    assert policy.citation_label == "Annual leave"
    dated = policy.model_copy(update={"effective_date": date(2026, 6, 1)})
    assert dated.citation_label == "Annual leave (effective 2026-06-01)"


# ---- Progression --------------------------------------------------------------

def test_progression_levels_and_xp():
    cfg = ProgressionConfig.model_validate({
        "xp_rules": [{"event_type": "task_completed", "xp": 50}],
        "levels": [{"level": 1, "min_xp": 0, "title": "A"}, {"level": 2, "min_xp": 100, "title": "B"}],
    })
    assert cfg.xp_for("task_completed") == 50
    assert cfg.xp_for("task_completed", override=80) == 80
    assert cfg.xp_for("some_future_event") == 0  # new event types need no code change
    assert cfg.level_for(99).level == 1
    assert cfg.level_for(100).level == 2


@pytest.mark.parametrize("levels,error", [
    ([{"level": 1, "min_xp": 10, "title": "A"}], "must start with level 1 at min_xp 0"),
    ([{"level": 1, "min_xp": 0, "title": "A"}, {"level": 2, "min_xp": 0, "title": "B"}],
     "strictly increasing min_xp"),
    ([{"level": 1, "min_xp": 0, "title": "A"}, {"level": 3, "min_xp": 50, "title": "C"}], "must be consecutive"),
])
def test_progression_rejects_bad_levels(levels, error):
    with pytest.raises(ValidationError, match=error):
        ProgressionConfig.model_validate({"levels": levels})


# ---- Company config -----------------------------------------------------------

def _company(**overrides) -> dict:
    base = {
        "company_name": "Acme",
        "escalation": {"name": "HR", "email": "hr@acme.example"},
        "avatars": {"ada": "/a.png"},
        "persona": {"name": "Ada", "avatar": "ada", "tone": "warm"},
    }
    return base | overrides


def test_company_config_minimal_defaults():
    cfg = CompanyConfig.model_validate(_company())
    assert cfg.llm.model == "claude-opus-5-5"
    assert cfg.llm.effort == "medium"
    assert not cfg.connectors.hr.enabled


def test_company_config_rejects_unknown_keys_and_timezones():
    with pytest.raises(ValidationError, match="Extra inputs"):
        CompanyConfig.model_validate(_company(compnay_rules=[]))
    with pytest.raises(ValidationError, match="unknown timezone"):
        CompanyConfig.model_validate(_company(timezone="Mars/Olympus"))


def test_secrets_cannot_be_pasted_into_config():
    with pytest.raises(ValidationError, match="environment variable NAMES"):
        ConnectorConfig(enabled=True, adapter="frappe", credentials_env={"api_key": "sk-live-abc123"})


def test_enabled_connector_needs_adapter():
    with pytest.raises(ValidationError, match="must name its adapter"):
        ConnectorConfig(enabled=True)


def test_persona_tone_must_be_within_limits():
    with pytest.raises(ValidationError, match="allowed_tones"):
        CompanyConfig.model_validate(_company(persona_limits={"allowed_tones": ["concise"]}))
    # Case doesn't matter, same as for user overrides.
    CompanyConfig.model_validate(_company(persona_limits={"allowed_tones": ["WARM", "concise"]}))
