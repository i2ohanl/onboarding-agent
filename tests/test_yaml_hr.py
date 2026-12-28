from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.adapters.interfaces.ticketing import Ticket
from onboarding_agent.adapters.providers.yaml_hr import YamlHRProvider, YamlHRSettings
from onboarding_agent.adapters.registry import build_adapters
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import CompanyConfig, validate_custom_fields

ROOT = Path(__file__).parent.parent
TODAY = date(2026, 12, 1)

PRIYA = """\
employees:
  - id: HR-EMP-00001
    name: Priya Shah
    role: Data Analyst
    location: London
    employment_type: full_time
    start_date: 2027-01-04
    custom_fields: {dietary_requirements: vegetarian}
    leave_balances:
      - {leave_type: Annual Leave, allocated: 25, taken: 0, pending_approval: 0, remaining: 25}
"""


def _provider(tmp_path, text: str = PRIYA, writable=("tshirt_size", "dietary_requirements")) -> YamlHRProvider:
    path = tmp_path / "employees.yaml"
    path.write_text(text)
    return YamlHRProvider(YamlHRSettings(path=str(path), writable_fields=list(writable)))


# ---- reads ----------------------------------------------------------------------

async def test_reads_an_employee(tmp_path):
    employee = await _provider(tmp_path).get_employee("HR-EMP-00001")
    assert employee.name == "Priya Shah" and employee.location == "London"
    assert employee.start_date == date(2027, 1, 4)
    assert employee.custom_fields == {"dietary_requirements": "vegetarian"}


async def test_unknown_employee_is_none(tmp_path):
    assert await _provider(tmp_path).get_employee("HR-EMP-99999") is None


async def test_file_edits_show_up_on_the_next_call(tmp_path):
    hr = _provider(tmp_path)
    (tmp_path / "employees.yaml").write_text(PRIYA.replace("2027-01-04", "2027-01-11"))
    assert (await hr.get_employee("HR-EMP-00001")).start_date == date(2027, 1, 11)


async def test_leave_balances(tmp_path):
    hr = _provider(tmp_path)
    [balance] = await hr.get_leave_balances("HR-EMP-00001", TODAY)
    assert (balance.leave_type, balance.remaining) == ("Annual Leave", 25)
    assert await hr.get_leave_balances("HR-EMP-99999", TODAY) == []


# ---- writes ---------------------------------------------------------------------

async def test_write_is_kept_in_memory_and_not_written_to_the_file(tmp_path):
    hr = _provider(tmp_path)
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "M"})
    assert result.ok and result.message == "I've updated tshirt size in the HR system."
    employee = await hr.get_employee("HR-EMP-00001")
    assert employee.custom_fields == {"dietary_requirements": "vegetarian", "tshirt_size": "M"}
    assert (tmp_path / "employees.yaml").read_text() == PRIYA
    # A fresh adapter (an app restart) only sees the file.
    assert "tshirt_size" not in (await _provider(tmp_path).get_employee("HR-EMP-00001")).custom_fields


async def test_write_to_a_standard_field_lands_on_the_record(tmp_path):
    hr = _provider(tmp_path, writable=["email"])
    await hr.update_employee("HR-EMP-00001", {"email": "priya@new.example"})
    employee = await hr.get_employee("HR-EMP-00001")
    assert employee.email == "priya@new.example" and "email" not in employee.custom_fields


async def test_field_outside_the_allowlist_is_refused(tmp_path):
    hr = _provider(tmp_path)
    result = await hr.update_employee("HR-EMP-00001", {"salary": 1, "tshirt_size": "M"})
    assert result.status is ActionStatus.FAILED
    assert result.message == "I'm not allowed to change salary in the HR system; the People Team can."
    assert "tshirt_size" not in (await hr.get_employee("HR-EMP-00001")).custom_fields


@pytest.mark.parametrize("employee_id,fields,message", [
    ("HR-EMP-99999", {"tshirt_size": "M"}, "I couldn't find your record in the HR system."),
    ("HR-EMP-00001", {}, "There was nothing to update."),
])
async def test_refused_writes(tmp_path, employee_id, fields, message):
    result = await _provider(tmp_path).update_employee(employee_id, fields)
    assert result.status is ActionStatus.FAILED and result.message == message


async def test_write_when_the_file_is_broken_fails_without_crashing(tmp_path):
    hr = _provider(tmp_path, "employees: [oops")
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "M"})
    assert result.status is ActionStatus.FAILED and "couldn't read the HR records" in result.message


# ---- a broken file fails loudly ---------------------------------------------------

@pytest.mark.parametrize("text,error", [
    ("employees: [oops", "not valid YAML"),
    (PRIYA.replace("    location: London\n", ""), "location"),
    (PRIYA.replace("    location:", "    locaton:"), "locaton"),  # misspelt key isn't ignored
    (PRIYA.replace("employees:", "staff:"), "staff"),
    (PRIYA + PRIYA.removeprefix("employees:\n"), "duplicate employee ids: \\['HR-EMP-00001'\\]"),
])
async def test_broken_file_raises_adapter_error(tmp_path, text, error):
    with pytest.raises(AdapterError, match=error):
        await _provider(tmp_path, text).get_employee("HR-EMP-00001")


async def test_missing_file_raises_adapter_error(tmp_path):
    hr = YamlHRProvider(YamlHRSettings(path=str(tmp_path / "nope.yaml")))
    with pytest.raises(AdapterError, match="not found"):
        await hr.get_employee("HR-EMP-00001")


def test_settings_reject_typos():
    with pytest.raises(ValidationError, match="writeable_fields"):
        YamlHRSettings(path="x.yaml", writeable_fields=["tshirt_size"])


# ---- demo setup -----------------------------------------------------------------

async def test_config_can_switch_to_the_yaml_adapter_with_custom_field_checks(monkeypatch):
    monkeypatch.chdir(ROOT)  # the path in company.yaml is relative to where the app runs
    company = load_yaml_model(ROOT / "config/company.yaml", CompanyConfig)
    company.connectors.hr.adapter = "yaml"
    company.connectors.hr.settings = {"path": "seed/employees.yaml", "writable_fields": ["tshirt_size"]}
    adapters = build_adapters(company, {"ANTHROPIC_API_KEY": "test"})
    try:
        assert isinstance(adapters.hr, CoercingHRProvider) and isinstance(adapters.hr.inner, YamlHRProvider)
        priya = await adapters.hr.get_employee("HR-EMP-00001")
        assert priya.name == "Priya Shah"
        # The wrapper still checks allowed values on writes.
        result = await adapters.hr.update_employee("HR-EMP-00001", {"tshirt_size": "XXXL"})
        assert result.status is ActionStatus.FAILED and "tshirt size must be" in result.message
    finally:
        await adapters.aclose()


async def test_every_demo_employee_is_valid_for_the_demo_company(monkeypatch):
    monkeypatch.chdir(ROOT)
    company = load_yaml_model(ROOT / "config/company.yaml", CompanyConfig)
    hr = YamlHRProvider(YamlHRSettings(path="seed/employees.yaml"))
    ids = list(hr._load())
    assert len(ids) == 4
    for employee_id in ids:
        employee = await hr.get_employee(employee_id)
        assert validate_custom_fields(employee.custom_fields, company.custom_fields) == []
        assert employee.employment_type in {"full_time", "part_time", "contractor"}


# ---- Ticket.resolved ------------------------------------------------------------

def test_ticket_must_say_whether_it_is_resolved():
    with pytest.raises(ValidationError, match="resolved"):
        Ticket(id="IT-482", summary="New starter laptop", status="Done")
    assert Ticket(id="IT-482", summary="New starter laptop", status="Done", resolved=True).resolved


def test_writable_fields_come_from_the_settings(tmp_path):
    """The agent builds update_my_details from this, so it must match what update_employee accepts."""
    assert _provider(tmp_path, writable=("tshirt_size",)).writable_fields == ("tshirt_size",)
    assert _provider(tmp_path, writable=()).writable_fields == ()
