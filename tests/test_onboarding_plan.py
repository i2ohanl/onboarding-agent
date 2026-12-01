from datetime import UTC, date, datetime, timedelta

import pytest

from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Actor, ActorKind, Blueprint, EventType, Handoff, TaskStatus
from onboarding_agent.onboarding.plan import (
    ChangeRefused,
    PlanError,
    build_plan,
    complete_task,
    is_blocked,
    ready_handoffs,
    record_handoff,
    record_handoff_failed,
    reschedule,
    skip_task,
    waiting_on,
)

NOW = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
HR = Actor(kind=ActorKind.HR, id="hr-anna")
EMPLOYEE = Actor(kind=ActorKind.EMPLOYEE, id="HR-EMP-00001")
AGENT = Actor(kind=ActorKind.AGENT)
SYSTEM = Actor(kind=ActorKind.SYSTEM)


@pytest.fixture
def blueprint() -> Blueprint:
    return load_yaml_model("config/blueprint.yaml", Blueprint)


@pytest.fixture
def plan(blueprint, london_employee):
    plan, _ = build_plan(blueprint, london_employee, HR, NOW)
    return plan


def _ids(tasks) -> set[str]:
    return {t.task_id for t in tasks}


# ---- building -------------------------------------------------------------------

def test_london_full_timer_gets_the_tasks_that_apply_to_them(plan):
    ids = _ids(plan.tasks)
    assert {"right-to-work-uk", "probation-goals"} <= ids
    assert not {"i9-verification", "contractor-agreement"} & ids
    assert len(ids) == 9


def test_austin_contractor_gets_their_own_tasks(blueprint, austin_contractor):
    plan, _ = build_plan(blueprint, austin_contractor, HR, NOW)
    ids = _ids(plan.tasks)
    assert {"i9-verification", "contractor-agreement"} <= ids
    assert not {"right-to-work-uk", "probation-goals"} & ids


def test_plan_starts_fresh_with_real_due_dates(plan, london_employee):
    assert plan.version == 1 and plan.start_date == london_employee.start_date
    assert plan.task("laptop-setup").due_date == date(2026, 11, 29)  # start-2d
    assert plan.task("probation-goals").due_date == date(2026, 12, 15)  # start+2w
    assert all(t.status is TaskStatus.TODO and t.status_changed_by == HR for t in plan.tasks)


def test_building_records_plan_created(blueprint, london_employee):
    _, events = build_plan(blueprint, london_employee, HR, NOW)
    assert [e.type for e in events] == [EventType.PLAN_CREATED]
    assert events[0].employee_id == london_employee.id and events[0].data["tasks"] == 9


def test_dependency_on_a_task_that_does_not_apply_is_dropped(austin_contractor):
    blueprint = Blueprint.model_validate({"name": "t", "tasks": [
        {"id": "uk-only", "title": "UK", "deadline": "start", "mode": "agent_guides",
         "conditions": {"location": ["London"]}},
        {"id": "after-uk", "title": "After", "deadline": "start+1d", "mode": "agent_guides",
         "depends_on": ["uk-only"]},
    ]})
    plan, _ = build_plan(blueprint, austin_contractor, HR, NOW)
    assert plan.task("after-uk").depends_on == ()
    assert not is_blocked(plan, "after-uk")


def test_no_applicable_tasks_is_an_error(austin_contractor):
    blueprint = Blueprint.model_validate({"name": "UK only", "tasks": [
        {"id": "uk-only", "title": "UK", "deadline": "start", "mode": "agent_guides",
         "conditions": {"location": ["London"]}},
    ]})
    with pytest.raises(PlanError, match="None of the onboarding tasks in 'UK only' apply to Sam Ortega"):
        build_plan(blueprint, austin_contractor, HR, NOW)


# ---- blocked --------------------------------------------------------------------

def test_task_is_blocked_until_its_dependencies_are_finished(plan):
    assert [t.task_id for t in waiting_on(plan, "probation-goals")] == ["manager-1on1"]
    plan, _ = complete_task(plan, "manager-1on1", EMPLOYEE, LATER)
    assert not is_blocked(plan, "probation-goals")


def test_skipped_dependency_unblocks(plan):
    plan, _ = skip_task(plan, "manager-1on1", HR, LATER)
    assert not is_blocked(plan, "probation-goals")


# ---- completing -----------------------------------------------------------------

def test_completing_records_who_and_when(plan):
    new, events = complete_task(plan, "welcome-chat", EMPLOYEE, LATER)
    task = new.task("welcome-chat")
    assert (task.status, task.status_changed_by, task.status_changed_at) == (TaskStatus.DONE, EMPLOYEE, LATER)
    assert new.version == plan.version + 1
    assert [(e.type, e.task_id) for e in events] == [(EventType.TASK_COMPLETED, "welcome-chat")]
    assert plan.task("welcome-chat").status is TaskStatus.TODO  # the original is untouched


def test_completing_twice_changes_nothing(plan):
    once, _ = complete_task(plan, "welcome-chat", EMPLOYEE, LATER)
    twice, events = complete_task(once, "welcome-chat", HR, LATER)
    assert twice is once and events == []


@pytest.mark.parametrize("task_id,actor", [
    ("welcome-chat", EMPLOYEE),      # agent_guides: the employee says so
    ("laptop-setup", EMPLOYEE),      # human_handles: "I got my laptop"
    ("laptop-setup", SYSTEM),        # human_handles: its ticket was resolved
    ("right-to-work-uk", HR),        # HR can always
])
def test_allowed_completions(plan, task_id, actor):
    new, _ = complete_task(plan, task_id, actor, LATER)
    assert new.task(task_id).status is TaskStatus.DONE


def test_agent_completes_agent_does_after_the_connector_worked(plan):
    plan, _ = complete_task(plan, "welcome-chat", EMPLOYEE, LATER)  # personal-details depends on it
    new, _ = complete_task(plan, "personal-details", AGENT, LATER)
    assert new.task("personal-details").status is TaskStatus.DONE


@pytest.mark.parametrize("task_id,actor,message", [
    ("personal-details", EMPLOYEE, "I complete 'Confirm your personal details' myself"),
    ("welcome-chat", SYSTEM, "can't be marked done that way"),
    ("welcome-chat", AGENT, "can't be marked done that way"),
])
def test_refused_completions(plan, task_id, actor, message):
    with pytest.raises(ChangeRefused, match=message):
        complete_task(plan, task_id, actor, LATER)


def test_blocked_task_cannot_be_completed_except_by_hr(plan):
    with pytest.raises(ChangeRefused, match="waiting on 'First 1:1 with your manager'"):
        complete_task(plan, "probation-goals", EMPLOYEE, LATER)
    new, _ = complete_task(plan, "probation-goals", HR, LATER)
    assert new.task("probation-goals").status is TaskStatus.DONE


def test_unknown_task_is_refused_in_speakable_words(plan):
    with pytest.raises(ChangeRefused, match="I can't find a task called 'hack-payroll'"):
        complete_task(plan, "hack-payroll", EMPLOYEE, LATER)


def test_employee_can_only_change_their_own_plan(plan):
    someone_else = Actor(kind=ActorKind.EMPLOYEE, id="HR-EMP-00002")
    with pytest.raises(ChangeRefused, match="only change your own onboarding plan"):
        complete_task(plan, "welcome-chat", someone_else, LATER)
    with pytest.raises(ChangeRefused, match="only change your own onboarding plan"):
        skip_task(plan, "welcome-chat", Actor(kind=ActorKind.EMPLOYEE), LATER)


def test_finishing_the_last_task_completes_onboarding(plan):
    for task in plan.tasks[:-1]:
        plan, _ = skip_task(plan, task.task_id, HR, LATER)
    last = plan.tasks[-1].task_id
    plan, events = complete_task(plan, last, HR, LATER)
    assert plan.is_complete
    assert [e.type for e in events] == [EventType.TASK_COMPLETED, EventType.ONBOARDING_COMPLETED]
    assert events[1].task_id is None


def test_completing_clears_an_open_problem(plan):
    plan, _ = record_handoff_failed(plan, "laptop-setup", "I couldn't open the ticket.", SYSTEM, LATER)
    plan, _ = complete_task(plan, "laptop-setup", HR, LATER)
    assert plan.task("laptop-setup").problem is None


# ---- skipping -------------------------------------------------------------------

def test_only_hr_can_skip(plan):
    with pytest.raises(ChangeRefused, match="Only HR can skip 'Read the key policies'"):
        skip_task(plan, "read-handbook", EMPLOYEE, LATER)
    new, events = skip_task(plan, "read-handbook", HR, LATER)
    assert new.task("read-handbook").status is TaskStatus.SKIPPED
    assert [e.type for e in events] == [EventType.TASK_SKIPPED]


def test_finished_is_final(plan):
    done, _ = complete_task(plan, "welcome-chat", EMPLOYEE, LATER)
    with pytest.raises(ChangeRefused, match="already done"):
        skip_task(done, "welcome-chat", HR, LATER)
    skipped, _ = skip_task(plan, "welcome-chat", HR, LATER)
    with pytest.raises(ChangeRefused, match="was skipped"):
        complete_task(skipped, "welcome-chat", HR, LATER)
    assert skip_task(skipped, "welcome-chat", HR, LATER) == (skipped, [])


# ---- handoffs -------------------------------------------------------------------

def test_laptop_handoff_is_ready_straight_away(plan):
    # The only human_handles task with a connector action; the others just wait on their owner.
    assert _ids(ready_handoffs(plan)) == {"laptop-setup"}


def test_recording_a_handoff(plan):
    handoff = Handoff(ticket_id="IT-482", url="https://desk.example/IT-482", opened_at=LATER)
    new, events = record_handoff(plan, "laptop-setup", handoff, SYSTEM, LATER)
    task = new.task("laptop-setup")
    assert task.handoff == handoff and task.status is TaskStatus.TODO  # still waiting on IT
    assert [(e.type, e.data["ticket_id"]) for e in events] == [(EventType.TASK_HANDED_OFF, "IT-482")]
    assert ready_handoffs(new) == []
    assert record_handoff(new, "laptop-setup", handoff, SYSTEM, LATER) == (new, [])


def test_failed_handoff_becomes_a_problem_and_is_not_retried(plan):
    message = "I wanted to open an IT ticket, but I don't have access to the service desk yet."
    new, events = record_handoff_failed(plan, "laptop-setup", message, SYSTEM, LATER)
    assert new.task("laptop-setup").problem == message
    assert [e.type for e in events] == [EventType.TASK_HANDOFF_FAILED]
    assert ready_handoffs(new) == []  # no retry on every refresh; a person looks at it
    assert record_handoff_failed(new, "laptop-setup", message, SYSTEM, LATER) == (new, [])


def test_successful_handoff_clears_an_earlier_problem(plan):
    plan, _ = record_handoff_failed(plan, "laptop-setup", "I couldn't open the ticket.", SYSTEM, LATER)
    handoff = Handoff(ticket_id="IT-483", opened_at=LATER)
    plan, _ = record_handoff(plan, "laptop-setup", handoff, SYSTEM, LATER)
    assert plan.task("laptop-setup").problem is None


@pytest.mark.parametrize("task_id", ["manager-1on1", "welcome-chat"])
def test_only_tasks_with_a_handoff_action_can_be_handed_off(plan, task_id):
    handoff = Handoff(ticket_id="X-1", opened_at=LATER)
    with pytest.raises(ChangeRefused, match="isn't something I hand off"):
        record_handoff(plan, task_id, handoff, SYSTEM, LATER)
    with pytest.raises(ChangeRefused, match="isn't something I hand off"):
        record_handoff_failed(plan, task_id, "nope", SYSTEM, LATER)


def test_second_handoff_does_not_overwrite_the_first(plan):
    plan, _ = record_handoff(plan, "laptop-setup", Handoff(ticket_id="IT-482", opened_at=LATER), SYSTEM, LATER)
    with pytest.raises(ChangeRefused, match="already been handed off \\(ticket IT-482\\)"):
        record_handoff(plan, "laptop-setup", Handoff(ticket_id="IT-999", opened_at=LATER), SYSTEM, LATER)
    with pytest.raises(ChangeRefused, match="already been handed off"):
        record_handoff_failed(plan, "laptop-setup", "Service desk down.", SYSTEM, LATER)


def test_finished_task_cannot_be_handed_off(plan):
    plan, _ = complete_task(plan, "laptop-setup", EMPLOYEE, LATER)
    with pytest.raises(ChangeRefused, match="already done"):
        record_handoff(plan, "laptop-setup", Handoff(ticket_id="IT-1", opened_at=LATER), SYSTEM, LATER)


# ---- rescheduling ---------------------------------------------------------------

def test_moved_start_date_moves_unfinished_due_dates_only(plan):
    plan, _ = complete_task(plan, "welcome-chat", EMPLOYEE, LATER)
    new, events = reschedule(plan, date(2026, 12, 8), SYSTEM, LATER)
    assert new.start_date == date(2026, 12, 8) and new.version == plan.version + 1
    assert new.task("laptop-setup").due_date == date(2026, 12, 6)  # start-2d, moved a week
    assert new.task("welcome-chat").due_date == date(2026, 12, 1)  # done: keeps its old date
    assert [e.type for e in events] == [EventType.PLAN_RESCHEDULED]
    assert events[0].data == {"old_start_date": "2026-12-01", "new_start_date": "2026-12-08"}


def test_same_start_date_changes_nothing(plan):
    assert reschedule(plan, plan.start_date, SYSTEM, LATER) == (plan, [])
