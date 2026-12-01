"""CoercingHRProvider: custom fields come out (and go in) as their declared types."""

from datetime import date

import pytest
import respx

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.adapters.interfaces.hr import HRProvider

from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.adapters.providers.frappe_hr import FrappeHRProvider, FrappeSettings
from onboarding_agent.models import CustomFieldDef

BASE = "http://frappe.test"

DEFS = [
    CustomFieldDef(name="visa_expiry", type="date"),
    CustomFieldDef(name="has_parking", type="boolean"),
    CustomFieldDef(name="tshirt_size", allowed_values=["S", "M", "L"]),
]

FRAPPE_EMPLOYEE = {
    "name": "HR-EMP-00001", "employee_name": "Priya Shah", "designation": "Data Analyst",
    "branch": "London", "employment_type": "Full-time", "date_of_joining": "2026-12-01",
    "custom_visa_expiry": "2027-01-31", "custom_has_parking": 1, "custom_tshirt_size": "m",
}


def _hr() -> CoercingHRProvider:
    settings = FrappeSettings(
        base_url=BASE,
        custom_field_map={
            "visa_expiry": "custom_visa_expiry",
            "has_parking": "custom_has_parking",
            "tshirt_size": "custom_tshirt_size",
        },
        writable_fields=["tshirt_size"],
    )
    return CoercingHRProvider(FrappeHRProvider(settings, api_key="k", api_secret="s"), DEFS)


@respx.mock
async def test_frappe_values_come_out_typed():
    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": FRAPPE_EMPLOYEE})
    hr = _hr()
    emp = await hr.get_employee("HR-EMP-00001")
    assert emp.custom_fields == {"visa_expiry": date(2027, 1, 31), "has_parking": True, "tshirt_size": "M"}
    await hr.aclose()


@respx.mock
async def test_missing_employee_stays_none():
    respx.get(f"{BASE}/api/resource/Employee/nobody").respond(404)
    hr = _hr()
    assert await hr.get_employee("nobody") is None
    await hr.aclose()


@respx.mock
async def test_writes_use_the_declared_spelling():
    route = respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": {}})
    hr = _hr()
    assert (await hr.update_employee("HR-EMP-00001", {"tshirt_size": "m"})).ok
    assert route.calls.last.request.read() == b'{"custom_tshirt_size":"M"}'
    await hr.aclose()


@respx.mock
async def test_writes_outside_allowed_values_are_refused():
    route = respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": {}})
    hr = _hr()
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "XXXL"})
    assert not result.ok and not result.retryable
    assert result.message.startswith("I can't save that")
    assert result.message == "I can't save that, so nothing was changed: tshirt size must be S, M or L."
    assert result.data["problems"] == ["custom field 'tshirt_size' must be one of ['S', 'M', 'L']"]
    assert not route.called  # never reached the HR system
    await hr.aclose()


@respx.mock
async def test_partial_write_ignores_other_required_fields():
    defs = [*DEFS, CustomFieldDef(name="badge_number", required=True)]
    settings = FrappeSettings(
        base_url=BASE, custom_field_map={"tshirt_size": "custom_tshirt_size"}, writable_fields=["tshirt_size"]
    )
    hr = CoercingHRProvider(FrappeHRProvider(settings, api_key="k", api_secret="s"), defs)
    respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": {}})
    assert (await hr.update_employee("HR-EMP-00001", {"tshirt_size": "L"})).ok
    await hr.aclose()


@respx.mock
async def test_wrong_type_is_explained_plainly():
    settings = FrappeSettings(
        base_url=BASE, custom_field_map={"visa_expiry": "custom_visa_expiry"}, writable_fields=["visa_expiry"]
    )
    hr = CoercingHRProvider(FrappeHRProvider(settings, api_key="k", api_secret="s"), DEFS)
    result = await hr.update_employee("HR-EMP-00001", {"visa_expiry": "next spring"})
    assert result.message == "I can't save that, so nothing was changed: visa expiry must be a date."
    await hr.aclose()


class _RecordingHR(HRProvider):
    """Stands in for a real HR adapter, so we can see whether a write got through."""

    def __init__(self):
        self.writes = []

    async def get_employee(self, employee_id):
        return None

    async def update_employee(self, employee_id, fields):
        self.writes.append(fields)
        return ActionResult.completed("ok")

    async def get_leave_balances(self, employee_id, as_of):
        return []


TYPED_DEFS = [
    CustomFieldDef(name="nickname"),
    CustomFieldDef(name="desk_number", type="number"),
    CustomFieldDef(name="has_parking", type="boolean"),
    CustomFieldDef(name="visa_expiry", type="date"),
    CustomFieldDef(name="tshirt_size", allowed_values=["S", "M", "L"], required=True),
]


@pytest.mark.parametrize("fields,said", [
    ({"nickname": 42}, "nickname must be text"),                     # wrong type, not "can't be empty"
    ({"desk_number": "by the window"}, "desk number must be a number"),
    ({"has_parking": "maybe"}, "has parking must be yes or no"),
    ({"visa_expiry": "next spring"}, "visa expiry must be a date"),
    ({"tshirt_size": "XXXL"}, "tshirt size must be S, M or L"),
    ({"tshirt_size": 42}, "tshirt size must be S, M or L"),          # wrong type: the list is more useful
    ({"tshirt_size": None}, "tshirt size can't be empty"),
    ({"nickname": 42, "visa_expiry": "soon"}, "nickname must be text; visa expiry must be a date"),
])
async def test_rejected_writes_say_what_is_actually_wrong(fields, said):
    inner = _RecordingHR()
    result = await CoercingHRProvider(inner, TYPED_DEFS).update_employee("e1", fields)
    assert result.message == f"I can't save that, so nothing was changed: {said}."
    assert not result.retryable
    assert len(result.data["problems"]) == len(fields)
    assert inner.writes == []  # never reached the HR system


async def test_valid_writes_pass_through_converted():
    inner = _RecordingHR()
    result = await CoercingHRProvider(inner, TYPED_DEFS).update_employee(
        "e1", {"desk_number": "12", "has_parking": "yes", "tshirt_size": "m", "email": "p@x.example"}
    )
    assert result.ok
    assert inner.writes == [{"desk_number": 12, "has_parking": True, "tshirt_size": "M", "email": "p@x.example"}]


def test_writable_fields_pass_through_the_wrapper():
    assert _hr().writable_fields == ("tshirt_size",)


def test_nothing_is_writable_when_hr_is_not_connected():
    from onboarding_agent.adapters.not_connected import NotConnectedHR

    assert NotConnectedHR().writable_fields == ()
