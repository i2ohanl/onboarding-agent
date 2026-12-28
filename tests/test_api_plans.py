"""HR's plan endpoints: the real onboarding service on in-memory fakes, with the demo blueprint."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from accounts_helpers import make_account
from onboarding_helpers import FakeHR, FakeTicketing, InMemoryPlanStore

from onboarding_agent.api.app import create_app
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Blueprint
from onboarding_agent.models.accounts.account import Role
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.onboarding.service import OnboardingService

BLUEPRINT = load_yaml_model(Path(__file__).parent.parent / "config" / "blueprint.yaml", Blueprint)
ANNA = "anna@larkspur.example"
PLAN = "/api/plans/HR-EMP-00001"


@pytest.fixture
def hr(london_employee):
    return FakeHR(london_employee)


@pytest.fixture
def desk():
    return FakeTicketing()


@pytest.fixture
def service(hr, desk):
    return OnboardingService(blueprint=BLUEPRINT, hr=hr, ticketing=desk, store=InMemoryPlanStore(),
                             timezone="Europe/London", clock=lambda: datetime(2026, 12, 2, 9, 0, tzinfo=UTC))


@pytest.fixture
async def anna(service):
    """A browser signed in as Anna from HR."""
    app = create_app()
    app.state.onboarding = service
    app.state.sessions["anna"] = make_account(email=ANNA, roles=(Role.HR,), employee_id=None)
    app.state.sessions["priya"] = make_account()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                                 cookies={"session": "anna"}) as client:
        yield client


async def start(browser, employee_id="HR-EMP-00001"):
    return await browser.post("/api/plans", json={"employee_id": employee_id})


def tasks(response):
    assert response.status_code == 200, response.text
    return {t["task"]["task_id"]: t for t in response.json()["tasks"]}


async def test_starting_onboarding_creates_a_plan_hr_can_open(anna):
    assert (await anna.get("/api/plans")).json() == []
    assert len(tasks(await start(anna, " HR-EMP-00001 "))) == 9
    plan = tasks(await anna.get(PLAN))
    assert plan["welcome-chat"]["due_status"] == "overdue"
    assert plan["laptop-setup"]["task"]["owner"] == "IT Service Desk"
    assert plan["laptop-setup"]["task"]["handoff"]["ticket_id"] == "IT-1"
    assert plan["probation-goals"]["waiting_on"] == ["First 1:1 with your manager"]
    assert [v["plan"]["employee_id"] for v in (await anna.get("/api/plans")).json()] == ["HR-EMP-00001"]


@pytest.mark.parametrize("action, status", [("complete", "done"), ("skip", "skipped")])
async def test_finishing_a_task_records_the_signed_in_hr_user_and_unblocks_others(anna, action, status):
    assert tasks(await start(anna))["probation-goals"]["blocked"]
    plan = tasks(await anna.post(f"{PLAN}/tasks/manager-1on1/{action}"))
    done = plan["manager-1on1"]["task"]
    assert done["status"] == status and done["status_changed_by"] == {"kind": "hr", "id": ANNA}
    assert not plan["probation-goals"]["blocked"]


async def test_a_task_someone_else_finished_first_keeps_their_name(anna, service):
    await start(anna)
    await service.complete_task("HR-EMP-00001", "welcome-chat", Actor(kind=ActorKind.EMPLOYEE, id="HR-EMP-00001"))
    plan = tasks(await anna.post(f"{PLAN}/tasks/welcome-chat/complete"))
    assert plan["welcome-chat"]["task"]["status_changed_by"]["kind"] == "employee"


async def test_opening_a_plan_picks_up_resolved_tickets(anna, desk):
    await start(anna)
    desk.resolve("IT-1")
    assert tasks(await anna.get(PLAN))["laptop-setup"]["task"]["status"] == "done"


async def test_a_plan_still_opens_when_the_hr_system_is_down(anna, hr):
    await start(anna)
    hr.down = True
    assert len(tasks(await anna.get(PLAN))) == 9


async def test_the_history_says_what_happened_and_who_did_it(anna):
    await start(anna)
    await anna.post(f"{PLAN}/tasks/read-handbook/skip")
    response = await anna.get(f"{PLAN}/events")
    created, ticket, skipped = response.json()
    assert created["type"] == "plan_created" and created["actor"] == {"kind": "hr", "id": ANNA}
    assert ticket["type"] == "task_handed_off" and ticket["data"] == {"ticket_id": "IT-1"}
    assert (skipped["type"], skipped["task_id"]) == ("task_skipped", "read-handbook")


async def test_problems_are_explained(anna, hr):
    def said(response):
        return response.status_code, response.json()["detail"]

    assert said(await anna.get(PLAN)) == (404, "HR-EMP-00001 has no onboarding plan.")
    assert said(await anna.post(f"{PLAN}/tasks/welcome-chat/skip")) == (404, "HR-EMP-00001 has no onboarding plan.")
    assert said(await start(anna, "HR-EMP-99999")) == (400, "I can't find HR-EMP-99999 in the HR system.")
    hr.down = True
    assert said(await start(anna)) == (502, "HR system unreachable")
    hr.down = False
    await start(anna)
    assert said(await start(anna)) == (400, "HR-EMP-00001 already has an onboarding plan.")
    await anna.post(f"{PLAN}/tasks/welcome-chat/complete")
    status, detail = said(await anna.post(f"{PLAN}/tasks/welcome-chat/skip"))
    assert status == 400 and "already done" in detail


@pytest.mark.parametrize("cookie, status", [("priya", 403), ("nobody", 401)])
async def test_only_hr_can_use_plans(anna, service, cookie, status):
    await start(anna)
    anna.cookies = {"session": cookie}
    for method, path in (("GET", "/api/plans"), ("GET", PLAN), ("GET", f"{PLAN}/events"),
                         ("POST", f"{PLAN}/tasks/welcome-chat/complete"),
                         ("POST", f"{PLAN}/tasks/welcome-chat/skip")):
        assert (await anna.request(method, path)).status_code == status
    assert (await start(anna)).status_code == status
    assert (await service.get_plan("HR-EMP-00001")).plan.version == 2  # created, laptop ticket recorded; nothing since
