from datetime import date

import httpx
import pytest
import respx

from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.adapters.providers.frappe_hr import LEAVE_DETAILS_METHOD, FrappeHRProvider, FrappeSettings

BASE = "http://frappe.test"

FRAPPE_EMPLOYEE = {
    "name": "HR-EMP-00001",
    "employee_name": "Priya Shah",
    "company_email": "priya@larkspur.example",
    "designation": "Data Analyst",
    "custom_office": "London",
    "employment_type": "Full-time",
    "date_of_joining": "2026-12-01",
    "reports_to": "HR-EMP-00002",
    "custom_tshirt_size": "Medium",
}


@pytest.fixture
async def hr():
    settings = FrappeSettings(
        base_url=BASE,
        field_map={"location": "custom_office"},  # this install stores location in a custom field
        custom_field_map={"tshirt_size": "custom_tshirt_size"},
        writable_fields=["tshirt_size"],
        value_map={"employment_type": {"Full-time": "full_time"}, "tshirt_size": {"Medium": "M"}},
    )
    provider = FrappeHRProvider(settings, api_key="key", api_secret="secret")
    yield provider
    await provider.aclose()


@respx.mock
async def test_get_employee_maps_fields_and_authenticates(hr):
    route = respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": FRAPPE_EMPLOYEE})
    emp = await hr.get_employee("HR-EMP-00001")
    assert route.calls.last.request.headers["Authorization"] == "token key:secret"
    assert emp.name == "Priya Shah"
    assert emp.location == "London"
    assert emp.role == "Data Analyst"
    assert emp.start_date == date(2026, 12, 1)
    assert emp.custom_fields == {"tshirt_size": "M"}  # mapped from "Medium"
    assert emp.employment_type == "full_time"  # mapped from "Full-time"


@respx.mock
async def test_mapped_employee_matches_canonical_conditions(hr):
    from onboarding_agent.models import Conditions

    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": FRAPPE_EMPLOYEE})
    emp = await hr.get_employee("HR-EMP-00001")
    assert Conditions({"employment_type": ["full_time"]}).matches(emp)


@respx.mock
async def test_unmapped_values_pass_through(hr):
    doc = FRAPPE_EMPLOYEE | {"employment_type": "Apprentice"}
    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": doc})
    assert (await hr.get_employee("HR-EMP-00001")).employment_type == "Apprentice"


@respx.mock
async def test_get_employee_not_found(hr):
    respx.get(f"{BASE}/api/resource/Employee/nobody").respond(404, json={"exc_type": "DoesNotExistError"})
    assert await hr.get_employee("nobody") is None


@respx.mock
async def test_get_employee_missing_mapped_field_is_explained(hr):
    doc = {k: v for k, v in FRAPPE_EMPLOYEE.items() if k != "custom_office"}
    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": doc})
    with pytest.raises(AdapterError, match="location \\(Frappe field 'custom_office'\\)"):
        await hr.get_employee("HR-EMP-00001")


@respx.mock
async def test_read_errors_raise(hr):
    respx.get(f"{BASE}/api/resource/Employee/x").respond(500)
    with pytest.raises(AdapterError, match="500"):
        await hr.get_employee("x")
    respx.get(f"{BASE}/api/resource/Employee/y").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(AdapterError, match="request failed"):
        await hr.get_employee("y")


@respx.mock
async def test_update_employee_maps_fields(hr):
    route = respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": {}})
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "M"})
    assert result.ok
    assert result.message == "I've updated tshirt size in the HR system."
    # canonical "M" is written back as Frappe's "Medium"
    assert route.calls.last.request.read() == b'{"custom_tshirt_size":"Medium"}'


async def test_update_employee_enforces_allowlist(hr):
    # No HTTP mock: the call must be refused before any request is made.
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "L", "ctc": 999999})
    assert result.status is ActionStatus.FAILED
    assert result.message == "I'm not allowed to change ctc in the HR system; the People Team can."


@respx.mock
async def test_update_employee_failures_are_results_not_exceptions(hr):
    respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(417)
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "L"})
    assert result.status is ActionStatus.FAILED and result.data["status_code"] == 417
    assert not result.retryable  # the HR system said no; trying again won't help

    respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00002").mock(side_effect=httpx.ConnectTimeout("slow"))
    result = await hr.update_employee("HR-EMP-00002", {"tshirt_size": "L"})
    assert result.status is ActionStatus.FAILED and "couldn't reach" in result.message
    assert result.retryable


@respx.mock
@pytest.mark.parametrize("status,retryable", [(500, True), (503, True), (429, True), (404, False), (403, False)])
async def test_update_failures_say_whether_retrying_could_help(hr, status, retryable):
    respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(status)
    result = await hr.update_employee("HR-EMP-00001", {"tshirt_size": "L"})
    assert result.status is ActionStatus.FAILED
    assert result.retryable is retryable


async def test_disallowed_fields_are_not_retryable(hr):
    result = await hr.update_employee("HR-EMP-00001", {"salary": 1})
    assert result.status is ActionStatus.FAILED and not result.retryable


@respx.mock
async def test_leave_balances(hr):
    route = respx.get(f"{BASE}/api/method/{LEAVE_DETAILS_METHOD}").respond(json={"message": {
        "leave_allocation": {
            "Annual Leave": {"total_leaves": 25, "expired_leaves": 0, "leaves_taken": 3,
                             "leaves_pending_approval": 2, "remaining_leaves": 20},
        },
        "leave_approver": "manager@larkspur.example",
    }})
    balances = await hr.get_leave_balances("HR-EMP-00001", date(2026, 12, 15))
    assert route.calls.last.request.url.params["date"] == "2026-12-15"
    assert len(balances) == 1
    b = balances[0]
    assert (b.leave_type, b.allocated, b.taken, b.pending_approval, b.remaining) == ("Annual Leave", 25, 3, 2, 20)


# ---- value_map validation ------------------------------------------------------

def test_value_map_lookup_ignores_case_and_whitespace():
    s = FrappeSettings(base_url=BASE, value_map={"employment_type": {"Full-time": "full_time"}})
    assert s.to_canonical("employment_type", " full-TIME ") == "full_time"
    assert s.to_frappe("employment_type", "FULL_TIME") == "Full-time"


def test_value_map_rejects_unmapped_field_names():
    with pytest.raises(ValueError, match=r"value_map has unknown field\(s\) \['employment_typ'\]"):
        FrappeSettings(base_url=BASE, value_map={"employment_typ": {"Full-time": "full_time"}})


def test_value_map_rejects_case_clashes():
    with pytest.raises(ValueError, match="Frappe value 'full-time' maps to both 'full_time' and 'part_time'"):
        FrappeSettings(base_url=BASE, value_map={"employment_type": {"Full-time": "full_time", "full-time": "part_time"}})


def test_writable_fields_need_a_reversible_value_map():
    many_to_one = {"tshirt_size": {"Medium": "M", "Med": "M"}}
    # Fine for a read-only field: both Frappe spellings read as "M".
    FrappeSettings(base_url=BASE, custom_field_map={"tshirt_size": "custom_tshirt_size"}, value_map=many_to_one)
    # Not fine once the agent may write it: which spelling should "M" go back as?
    with pytest.raises(ValueError, match="canonical value 'M' maps to both 'Medium' and 'Med'"):
        FrappeSettings(
            base_url=BASE, custom_field_map={"tshirt_size": "custom_tshirt_size"},
            writable_fields=["tshirt_size"], value_map=many_to_one,
        )


@respx.mock
async def test_non_json_response_is_an_adapter_error(hr):
    # e.g. a proxy's HTML error page served with status 200
    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(200, text="<html>Login</html>")
    with pytest.raises(AdapterError, match="non-JSON"):
        await hr.get_employee("HR-EMP-00001")


@respx.mock
async def test_non_object_json_is_an_adapter_error(hr):
    respx.get(f"{BASE}/api/method/{LEAVE_DETAILS_METHOD}").respond(json=["unexpected"])
    with pytest.raises(AdapterError, match="unexpected JSON"):
        await hr.get_leave_balances("HR-EMP-00001", date(2027, 1, 1))


def test_misspelt_field_map_key_fails():
    with pytest.raises(ValueError, match=r"unknown Employee field\(s\) \['locaton'\]"):
        FrappeSettings(base_url=BASE, field_map={"locaton": "custom_office"})


def test_field_map_cannot_target_id_or_custom_fields():
    with pytest.raises(ValueError, match="unknown Employee field"):
        FrappeSettings(base_url=BASE, field_map={"custom_fields": "x"})


@respx.mock
async def test_employee_id_is_fully_url_encoded(hr):
    route = respx.get(f"{BASE}/api/resource/Employee/..%2FUser%2Fadmin").respond(404)
    assert await hr.get_employee("../User/admin") is None
    assert route.called


# ---- dates on write, empty and malformed leave data ----------------------------

@respx.mock
async def test_dates_are_written_as_iso_strings():
    # The coercing wrapper turns "2027-01-31" into a date; Frappe must get the string back.
    settings = FrappeSettings(
        base_url=BASE, custom_field_map={"visa_expiry": "custom_visa_expiry"}, writable_fields=["visa_expiry"]
    )
    hr = FrappeHRProvider(settings, api_key="k", api_secret="s")
    route = respx.put(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": {}})
    assert (await hr.update_employee("HR-EMP-00001", {"visa_expiry": date(2027, 1, 31)})).ok
    assert route.calls.last.request.read() == b'{"custom_visa_expiry":"2027-01-31"}'
    await hr.aclose()


@respx.mock
@pytest.mark.parametrize("message", [{}, {"leave_allocation": {}}, {"leave_allocation": None}, None])
async def test_no_leave_allocated_yet_is_an_empty_list(hr, message):
    respx.get(f"{BASE}/api/method/{LEAVE_DETAILS_METHOD}").respond(json={"message": message})
    assert await hr.get_leave_balances("HR-EMP-00001", date(2026, 12, 1)) == []


@respx.mock
@pytest.mark.parametrize("message", [
    "no leave",                                   # message isn't an object
    {"leave_allocation": ["Annual Leave"]},       # allocations aren't keyed by leave type
    {"leave_allocation": {"Annual Leave": 25}},   # one allocation isn't an object
])
async def test_malformed_leave_data_is_an_adapter_error(hr, message):
    respx.get(f"{BASE}/api/method/{LEAVE_DETAILS_METHOD}").respond(json={"message": message})
    with pytest.raises(AdapterError, match="unexpected JSON"):
        await hr.get_leave_balances("HR-EMP-00001", date(2026, 12, 1))


@respx.mock
async def test_employee_data_that_isnt_an_object_is_an_adapter_error(hr):
    respx.get(f"{BASE}/api/resource/Employee/HR-EMP-00001").respond(json={"data": ["HR-EMP-00001"]})
    with pytest.raises(AdapterError, match="unexpected JSON"):
        await hr.get_employee("HR-EMP-00001")
