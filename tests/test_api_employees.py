"""HR's add-a-hire endpoint, with a stand-in HR system. What gets stored is tested in test_integration_mongo_hr.py."""

import httpx
import pytest
from accounts_helpers import make_account
from onboarding_helpers import FakeHR

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.api.app import create_app
from onboarding_agent.models.accounts.account import Role
from onboarding_agent.models.company.company import EmployeeOptions

JO = {"name": " Jo Bloggs ", "email": "Jo@Larkspur.example", "role": "Designer", "location": "London",
      "employment_type": "part_time", "start_date": "2027-02-01", "manager_id": None}


class HiringHR(FakeHR):
    def __init__(self):
        super().__init__()
        self.added = []
        self.result = ActionResult.completed("I've added Jo Bloggs as HR-EMP-00005.", employee_id="HR-EMP-00005")

    async def add_employee(self, new):
        self.added.append(new)
        return self.result


@pytest.fixture
def hr():
    return HiringHR()


@pytest.fixture
async def anna(hr):
    """A browser signed in as Anna from HR."""
    app = create_app()
    app.state.hr = hr
    app.state.employee_options = EmployeeOptions(location=["London", "Austin"])
    app.state.sessions["anna"] = make_account(roles=(Role.HR,), employee_id=None)
    app.state.sessions["priya"] = make_account()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                                 cookies={"session": "anna"}) as client:
        yield client


async def test_adding_a_hire_returns_their_id(anna, hr):
    assert (await anna.get("/api/employees/options")).json()["location"] == ["London", "Austin"]
    response = await anna.post("/api/employees", json=JO)
    assert response.status_code == 200 and response.json()["employee_id"] == "HR-EMP-00005"
    [jo] = hr.added
    assert jo.name == "Jo Bloggs" and jo.email == "jo@larkspur.example"


@pytest.mark.parametrize("changes, status, said", [
    ({"location": "Londn"}, 400, "Location must be one of: London, Austin."),
    ({"email": "jo@larkspur"}, 400, "Please check the email: that isn't a valid email address."),
    ({"name": "  "}, 422, None),
    ({"start_date": "soon"}, 422, None),
])
async def test_mistakes_never_reach_the_hr_system(anna, hr, changes, status, said):
    response = await anna.post("/api/employees", json=JO | changes)
    assert response.status_code == status and not hr.added
    assert said is None or response.json()["detail"] == said


@pytest.mark.parametrize("retryable, status", [(False, 400), (True, 502)])
async def test_a_refusal_is_shown_as_said(anna, hr, retryable, status):
    hr.result = ActionResult.failed("I couldn't.", retryable=retryable)
    response = await anna.post("/api/employees", json=JO)
    assert (response.status_code, response.json()["detail"]) == (status, "I couldn't.")


async def test_other_hr_systems_say_to_add_people_there(anna, hr):
    hr.result = await FakeHR().add_employee(None)
    assert "in the HR system itself" in (await anna.post("/api/employees", json=JO)).json()["detail"]


@pytest.mark.parametrize("cookie, status", [("priya", 403), ("nobody", 401)])
async def test_only_hr_can_add_people(anna, hr, cookie, status):
    anna.cookies = {"session": cookie}
    assert (await anna.get("/api/employees/options")).status_code == status
    assert (await anna.post("/api/employees", json=JO)).status_code == status and not hr.added
