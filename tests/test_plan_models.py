from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from onboarding_agent.models import Actor, ActorKind, DataOwner, Plan, PlanTask, TaskMode, TaskStatus

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
SYSTEM = Actor(kind=ActorKind.SYSTEM)


def _task(task_id: str = "welcome-chat", **overrides) -> dict:
    base = {
        "task_id": task_id,
        "title": "Meet your onboarding agent",
        "mode": "agent_guides",
        "deadline_offset_days": 0,
        "due_date": date(2027, 1, 4),
        "status_changed_at": NOW,
        "status_changed_by": SYSTEM,
    }
    return base | overrides


LAPTOP = _task(
    "laptop-setup", title="Laptop ready for day one", mode="human_handles", owner="IT Service Desk",
    connector_action={"connector": "ticketing", "action": "create_ticket", "params": {"category": "hardware"}},
    deadline_offset_days=-2, due_date=date(2027, 1, 2),
)


def _plan(*tasks: dict, **overrides) -> Plan:
    base = {
        "employee_id": "EMP-001",
        "blueprint_name": "Larkspur standard onboarding",
        "start_date": date(2027, 1, 4),
        "created_at": NOW,
        "created_by": Actor(kind=ActorKind.HR, id="hr-anna"),
        "version": 1,
        "tasks": tasks or (_task(),),
    }
    return Plan.model_validate(base | overrides)


def test_plan_round_trips_through_storage_shape():
    handed_off = LAPTOP | {
        "handoff": {"ticket_id": "IT-482", "url": "https://desk.example/IT-482", "opened_at": NOW},
    }
    plan = _plan(_task(), handed_off)
    stored = plan.model_dump(mode="json")  # what MongoDB would hold
    assert Plan.model_validate(stored) == plan
    assert stored["tasks"][1]["handoff"]["ticket_id"] == "IT-482"


def test_plan_is_org_owned_and_immutable():
    plan = _plan()
    assert Plan.__data_owner__ is DataOwner.ORG
    with pytest.raises(ValidationError, match="frozen"):
        plan.version = 2
    with pytest.raises(ValidationError, match="frozen"):
        plan.tasks[0].status = TaskStatus.DONE


def test_task_lookup():
    plan = _plan(_task(), LAPTOP)
    assert plan.task("laptop-setup").mode is TaskMode.HUMAN_HANDLES
    with pytest.raises(KeyError, match="no task 'nope'"):
        plan.task("nope")


def test_plan_is_complete_when_every_task_is_done_or_skipped():
    assert not _plan(_task(status="done"), LAPTOP).is_complete
    assert _plan(_task(status="done"), LAPTOP | {"status": "skipped"}).is_complete


def test_duplicate_task_ids_are_rejected():
    with pytest.raises(ValidationError, match="duplicate task ids"):
        _plan(_task(), _task())


def test_dependency_on_a_task_not_in_the_plan_is_rejected():
    # Dependencies on tasks that don't apply are dropped when the plan is built,
    # so one left behind is a bug in plan building.
    with pytest.raises(ValidationError, match="not in the plan: \\['right-to-work-uk'\\]"):
        _plan(_task(depends_on=["right-to-work-uk"]))


def test_statuses_are_just_a_checklist():
    assert {s.value for s in TaskStatus} == {"todo", "done", "skipped"}


def test_open_problem_is_recorded_on_an_unfinished_task():
    problem = "I couldn't open the IT ticket: I don't have access to the service desk yet."
    assert _plan(LAPTOP | {"problem": problem}).task("laptop-setup").problem == problem


@pytest.mark.parametrize("status", ["done", "skipped"])
def test_finished_task_cannot_keep_an_open_problem(status):
    with pytest.raises(ValidationError, match="can't have an open problem"):
        _plan(LAPTOP | {"status": status, "problem": "Ticket failed"})


def test_empty_problem_is_rejected():
    with pytest.raises(ValidationError, match="problem"):
        _plan(LAPTOP | {"problem": ""})


def test_only_human_handles_tasks_have_a_handoff():
    handoff = {"ticket_id": "IT-1", "opened_at": NOW}
    with pytest.raises(ValidationError, match="only human_handles"):
        _plan(_task(handoff=handoff))


@pytest.mark.parametrize("field,value", [
    ("created_at", datetime(2026, 12, 28, 9, 0)),
    ("version", 0),
    ("employee_id", ""),
])
def test_bad_plan_fields_are_rejected(field, value):
    with pytest.raises(ValidationError):
        _plan(**{field: value})


def test_bad_task_id_is_rejected():
    with pytest.raises(ValidationError, match="task_id"):
        _plan(_task("Welcome Chat"))
