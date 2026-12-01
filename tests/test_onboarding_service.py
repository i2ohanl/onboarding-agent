import logging
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from onboarding_helpers import FakeHR, FakeTicketing, InMemoryPlanStore, InterferingPlanStore

from onboarding_agent.adapters.base import ActionResult, AdapterError, NotConnectedError
from onboarding_agent.adapters.not_connected import NotConnectedTicketing
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Actor, ActorKind, Blueprint, EventType, TaskStatus
from onboarding_agent.onboarding import plan as logic
from onboarding_agent.onboarding.due import DueStatus
from onboarding_agent.onboarding.plan import ChangeRefused, PlanError
from onboarding_agent.onboarding.service import ConcurrentChangeError, OnboardingService
from onboarding_agent.onboarding.store import PlanExistsError, PlanNotFoundError

BLUEPRINT = load_yaml_model(Path(__file__).parent.parent / "config" / "blueprint.yaml", Blueprint)
HR_USER = Actor(kind=ActorKind.HR, id="hr-anna")
PRIYA = Actor(kind=ActorKind.EMPLOYEE, id="HR-EMP-00001")


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def hr(london_employee, austin_contractor):
    return FakeHR(london_employee, austin_contractor)


@pytest.fixture
def desk():
    return FakeTicketing()


@pytest.fixture
def store():
    return InterferingPlanStore()


def _service(hr, desk, store, clock, blueprint=BLUEPRINT) -> OnboardingService:
    return OnboardingService(
        blueprint=blueprint, hr=hr, ticketing=desk, store=store, timezone="Europe/London", clock=clock
    )


@pytest.fixture
def service(hr, desk, store, clock):
    return _service(hr, desk, store, clock)


async def _types(service, employee_id="HR-EMP-00001"):
    return [e.type for e in await service.list_events(employee_id)]


# ---- creating -------------------------------------------------------------------

async def test_create_builds_saves_and_opens_the_laptop_ticket(service, desk, store):
    view = await service.create_plan("HR-EMP-00001", HR_USER)
    laptop = view.task("laptop-setup").task
    assert laptop.handoff.ticket_id == "IT-1" and laptop.handoff.url == "https://desk.example/IT-1"
    assert laptop.status is TaskStatus.TODO  # waiting on IT
    assert await _types(service) == [EventType.PLAN_CREATED, EventType.TASK_HANDED_OFF]
    assert (await store.get_plan("HR-EMP-00001")).task("laptop-setup").handoff is not None


async def test_ticket_says_who_it_is_for_and_when_it_is_needed(service, desk):
    await service.create_plan("HR-EMP-00001", HR_USER)
    [request] = desk.requests
    assert request.summary == "New starter laptop: Priya Shah"
    assert request.category == "hardware" and request.requester_email == "priya@larkspur.example"
    assert "starting 01 December 2026" in request.description
    assert "Needed by 29 November 2026" in request.description


async def test_without_a_service_desk_the_handoff_becomes_a_problem(hr, store, clock):
    service = _service(hr, NotConnectedTicketing(), store, clock)
    view = await service.create_plan("HR-EMP-00001", HR_USER)
    problem = view.task("laptop-setup").task.problem
    assert problem.startswith("I wanted to raise a ticket") and "the service desk" in problem
    assert await _types(service) == [EventType.PLAN_CREATED, EventType.TASK_HANDOFF_FAILED]


@pytest.mark.parametrize("setup,problem", [
    (lambda d: setattr(d, "create_result", ActionResult.failed("The service desk said no.")),
     "The service desk said no."),
    (lambda d: setattr(d, "create_raises", AdapterError("boom")),
     "I couldn't reach the service desk to open a ticket."),
    (lambda d: setattr(d, "create_result", ActionResult.completed("Done!")),  # no ticket in data
     "I opened a ticket but couldn't read its details back"),
])
async def test_failed_ticket_creation_is_recorded_not_raised(service, desk, setup, problem):
    setup(desk)
    view = await service.create_plan("HR-EMP-00001", HR_USER)
    assert view.task("laptop-setup").task.problem.startswith(problem)


async def test_unknown_employee_is_a_clear_error(service):
    with pytest.raises(PlanError, match="I can't find HR-EMP-99999 in the HR system"):
        await service.create_plan("HR-EMP-99999", HR_USER)


async def test_hr_down_fails_create_loudly(service, hr):
    hr.down = True
    with pytest.raises(AdapterError):
        await service.create_plan("HR-EMP-00001", HR_USER)


async def test_second_plan_is_refused(service):
    await service.create_plan("HR-EMP-00001", HR_USER)
    with pytest.raises(PlanExistsError):
        await service.create_plan("HR-EMP-00001", HR_USER)


# ---- reading --------------------------------------------------------------------

async def test_unknown_plan_is_none(service):
    assert await service.get_plan("HR-EMP-00001") is None


async def test_view_calculates_blocked_and_due(service, clock):
    await service.create_plan("HR-EMP-00001", HR_USER)
    clock.now = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)  # start was 1 Dec
    view = await service.get_plan("HR-EMP-00001")
    assert view.today == date(2026, 12, 4)
    probation = view.task("probation-goals")
    assert probation.blocked and probation.waiting_on == ("First 1:1 with your manager",)
    assert probation.due_status is DueStatus.UPCOMING
    assert view.task("bank-details").due_status is DueStatus.DUE_TODAY  # start+3d
    assert view.task("welcome-chat").due_status is DueStatus.OVERDUE


async def test_list_plans_does_not_call_hr(service, hr):
    await service.create_plan("HR-EMP-00001", HR_USER)
    reads = hr.reads
    [view] = await service.list_plans()
    assert view.plan.employee_id == "HR-EMP-00001" and hr.reads == reads


# ---- refresh --------------------------------------------------------------------

async def test_moved_start_date_is_picked_up(service, hr, london_employee):
    await service.create_plan("HR-EMP-00001", HR_USER)
    hr.employees["HR-EMP-00001"] = london_employee.model_copy(update={"start_date": date(2026, 12, 8)})
    view = await service.get_plan("HR-EMP-00001")
    assert view.plan.start_date == date(2026, 12, 8)
    assert view.task("bank-details").task.due_date == date(2026, 12, 11)
    assert (await _types(service))[-1] is EventType.PLAN_RESCHEDULED


async def test_resolved_ticket_completes_the_task(service, desk):
    await service.create_plan("HR-EMP-00001", HR_USER)
    desk.resolve("IT-1")
    laptop = (await service.get_plan("HR-EMP-00001")).task("laptop-setup").task
    assert laptop.status is TaskStatus.DONE and laptop.status_changed_by.kind is ActorKind.SYSTEM
    # It unblocked IT security training.
    assert not (await service.get_plan("HR-EMP-00001")).task("it-security-training").blocked


async def test_open_ticket_changes_nothing(service, store):
    await service.create_plan("HR-EMP-00001", HR_USER)
    before = await store.get_plan("HR-EMP-00001")
    await service.get_plan("HR-EMP-00001")
    assert await store.get_plan("HR-EMP-00001") == before


async def test_deleted_ticket_is_logged_and_left_alone(service, desk, caplog):
    await service.create_plan("HR-EMP-00001", HR_USER)
    del desk.tickets["IT-1"]
    with caplog.at_level(logging.WARNING):
        view = await service.get_plan("HR-EMP-00001")
    assert view.task("laptop-setup").task.status is TaskStatus.TODO
    assert "IT-1" in caplog.text and "no longer exists" in caplog.text


async def test_hr_down_returns_the_stored_plan(service, hr, store, caplog):
    await service.create_plan("HR-EMP-00001", HR_USER)
    hr.down = True
    with caplog.at_level(logging.WARNING):
        view = await service.get_plan("HR-EMP-00001")
    assert view.plan == await store.get_plan("HR-EMP-00001")
    assert "couldn't read HR-EMP-00001 from the HR system" in caplog.text


async def test_hr_down_postpones_opening_handoffs(hr, desk, store, clock):
    service = _service(hr, desk, store, clock)
    await service.create_plan("HR-EMP-00001", HR_USER)
    # Plan saved without its handoff (e.g. created when the desk was off and the problem cleared):
    plan = await store.get_plan("HR-EMP-00001")
    store.plans["HR-EMP-00001"] = plan.model_validate(
        plan.model_dump() | {"tasks": [t.model_dump() | {"handoff": None} for t in plan.tasks]}
    )
    hr.down = True
    await service.get_plan("HR-EMP-00001")
    assert len(desk.requests) == 1  # nothing new without the employee's details
    hr.down = False
    view = await service.get_plan("HR-EMP-00001")
    assert len(desk.requests) == 2 and view.task("laptop-setup").task.handoff.ticket_id == "IT-2"


@pytest.mark.parametrize("error", [AdapterError("desk down"), NotConnectedError("desk off")])
async def test_service_desk_down_returns_the_stored_plan(service, desk, error, caplog):
    await service.create_plan("HR-EMP-00001", HR_USER)
    desk.get_raises = error
    with caplog.at_level(logging.WARNING):
        view = await service.get_plan("HR-EMP-00001")
    assert view.task("laptop-setup").task.status is TaskStatus.TODO
    assert "couldn't check ticket IT-1" in caplog.text


async def test_finished_plan_is_not_refreshed(service, hr, store):
    await service.create_plan("HR-EMP-00001", HR_USER)
    for task in (await store.get_plan("HR-EMP-00001")).tasks:
        await service.skip_task("HR-EMP-00001", task.task_id, HR_USER)
    reads = hr.reads
    assert (await service.get_plan("HR-EMP-00001")).plan.is_complete
    assert hr.reads == reads


# ---- changing -------------------------------------------------------------------

async def test_complete_task(service):
    await service.create_plan("HR-EMP-00001", HR_USER)
    change = await service.complete_task("HR-EMP-00001", "welcome-chat", PRIYA)
    assert change.changed and change.task.task.status is TaskStatus.DONE
    assert (await _types(service))[-1] is EventType.TASK_COMPLETED


async def test_completing_twice_reports_who_did_it_first(service):
    await service.create_plan("HR-EMP-00001", HR_USER)
    await service.complete_task("HR-EMP-00001", "laptop-setup", HR_USER)
    again = await service.complete_task("HR-EMP-00001", "laptop-setup", PRIYA)
    assert not again.changed and again.task.task.status_changed_by == HR_USER


async def test_refusals_pass_through(service):
    await service.create_plan("HR-EMP-00001", HR_USER)
    with pytest.raises(ChangeRefused, match="Only HR can skip"):
        await service.skip_task("HR-EMP-00001", "read-handbook", PRIYA)


async def test_change_to_a_missing_plan(service):
    with pytest.raises(PlanNotFoundError):
        await service.complete_task("HR-EMP-00001", "welcome-chat", PRIYA)


async def test_completing_a_task_opens_a_handoff_it_unblocked(hr, desk, store, clock):
    blueprint = Blueprint.model_validate({"name": "t", "tasks": [
        {"id": "sign-contract", "title": "Sign contract", "deadline": "start-5d", "mode": "agent_guides"},
        {"id": "order-laptop", "title": "Order laptop", "deadline": "start-2d", "mode": "human_handles",
         "owner": "IT", "depends_on": ["sign-contract"],
         "connector_action": {"connector": "ticketing", "action": "create_ticket", "params": {}}},
    ]})
    service = _service(hr, desk, store, clock, blueprint)
    await service.create_plan("HR-EMP-00001", HR_USER)
    assert desk.requests == []  # blocked until the contract is signed
    await service.complete_task("HR-EMP-00001", "sign-contract", PRIYA)
    [request] = desk.requests
    assert request.summary == "Order laptop: Priya Shah"  # no summary param: the task title
    assert (await service.get_plan("HR-EMP-00001")).task("order-laptop").task.handoff is not None


# ---- conflicts ------------------------------------------------------------------

def _someone_else(change):
    """An interference that saves ``change(plan)`` as another user would, just before our save.

    Saves through the plain in-memory store so it doesn't trigger interference itself.
    """
    async def interfere(store):
        plan = await store.get_plan("HR-EMP-00001")
        new, events = change(plan)
        await InMemoryPlanStore.save_plan(store, new, plan.version, events)

    return interfere


async def test_conflict_is_retried_and_the_change_lands(service, store, clock):
    await service.create_plan("HR-EMP-00001", HR_USER)
    store.interfere = _someone_else(lambda p: logic.skip_task(p, "read-handbook", HR_USER, clock()))
    store.times = 1
    change = await service.complete_task("HR-EMP-00001", "welcome-chat", PRIYA)
    plan = await store.get_plan("HR-EMP-00001")
    assert change.changed
    assert plan.task("welcome-chat").status is TaskStatus.DONE
    assert plan.task("read-handbook").status is TaskStatus.SKIPPED  # the other change wasn't lost


async def test_conflict_with_the_same_change_is_not_an_error(service, store, clock):
    await service.create_plan("HR-EMP-00001", HR_USER)
    store.interfere = _someone_else(lambda p: logic.complete_task(p, "welcome-chat", HR_USER, clock()))
    store.times = 1
    change = await service.complete_task("HR-EMP-00001", "welcome-chat", PRIYA)
    assert not change.changed and change.task.task.status_changed_by == HR_USER
    assert (await _types(service)).count(EventType.TASK_COMPLETED) == 1


async def test_three_conflicts_in_a_row_give_up(service, store, clock):
    await service.create_plan("HR-EMP-00001", HR_USER)
    tasks = iter(["read-handbook", "manager-1on1", "right-to-work-uk"])
    store.interfere = _someone_else(lambda p: logic.skip_task(p, next(tasks), HR_USER, clock()))
    store.times = 3
    with pytest.raises(ConcurrentChangeError, match="Please try again"):
        await service.complete_task("HR-EMP-00001", "welcome-chat", PRIYA)
    assert (await store.get_plan("HR-EMP-00001")).task("welcome-chat").status is TaskStatus.TODO
