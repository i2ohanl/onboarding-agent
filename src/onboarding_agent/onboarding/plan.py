"""Plan logic: build a plan, decide what's blocked, change task status, reschedule.

Pure functions: no database, no network, and "now" is passed in. Each change
returns the new plan *and* the events describing it, so the store can save
both in one transaction and nothing here can half-happen.

A change that makes no difference (marking a done task done again) returns
the plan unchanged and no events. That keeps retries harmless: the service
re-applies a change after a write conflict, and if someone else already made
it, nothing is recorded twice.

Refusals raise ``ChangeRefused`` with a short message in the agent's voice,
because the agent relays them to the employee as-is.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.core.events import DomainEvent, EventType
from onboarding_agent.models.onboarding.blueprint import Blueprint, TaskMode
from onboarding_agent.models.onboarding.plan import Handoff, Plan, PlanTask, TaskStatus

Change = tuple[Plan, list[DomainEvent]]

# Who may mark a task done, by mode. HR may always (and is the only one who may skip).
# agent_does: the agent, once the connector call worked. agent_guides: the employee says so.
# human_handles: the employee ("I got my laptop") or the system (its ticket was resolved).
CAN_COMPLETE: dict[TaskMode, frozenset[ActorKind]] = {
    TaskMode.AGENT_DOES: frozenset({ActorKind.AGENT, ActorKind.HR}),
    TaskMode.AGENT_GUIDES: frozenset({ActorKind.EMPLOYEE, ActorKind.HR}),
    TaskMode.HUMAN_HANDLES: frozenset({ActorKind.EMPLOYEE, ActorKind.SYSTEM, ActorKind.HR}),
}


class PlanError(Exception):
    """A plan can't be built or changed. The message is speakable."""


class ChangeRefused(PlanError):
    """The requested change isn't allowed (unknown task, blocked, not permitted, already finished)."""


# -- building -------------------------------------------------------------------


def build_plan(blueprint: Blueprint, employee: Employee, actor: Actor, now: datetime) -> Change:
    """The employee's own copy of the blueprint tasks that apply to them, with real due dates.

    Dependencies on tasks that don't apply are dropped: they count as done, so a
    London-only task never blocks an Austin hire.
    """
    applicable = [t for t in blueprint.tasks if t.conditions.matches(employee)]
    if not applicable:
        # Almost certainly a config mistake (conditions too narrow), not a real plan.
        raise PlanError(
            f"None of the onboarding tasks in '{blueprint.name}' apply to {employee.name}, "
            "so there's no plan to create. Check the task conditions."
        )
    ids = {t.id for t in applicable}
    tasks = tuple(
        PlanTask(
            task_id=t.id,
            title=t.title,
            description=t.description,
            mode=t.mode,
            owner=t.owner,
            connector_action=t.connector_action,
            xp=t.xp,
            depends_on=tuple(d for d in t.depends_on if d in ids),
            deadline_offset_days=t.deadline_offset_days,
            due_date=t.resolve_deadline(employee.start_date),
            status_changed_at=now,
            status_changed_by=actor,
        )
        for t in applicable
    )
    plan = Plan(
        employee_id=employee.id,
        blueprint_name=blueprint.name,
        start_date=employee.start_date,
        created_at=now,
        created_by=actor,
        version=1,
        tasks=tasks,
    )
    event = _event(EventType.PLAN_CREATED, plan, actor, now, blueprint_name=blueprint.name, tasks=len(tasks))
    return plan, [event]


# -- reading --------------------------------------------------------------------


def waiting_on(plan: Plan, task_id: str) -> list[PlanTask]:
    """The unfinished tasks this one depends on (empty = not blocked)."""
    return [plan.task(d) for d in plan.task(task_id).depends_on if not plan.task(d).is_finished]


def is_blocked(plan: Plan, task_id: str) -> bool:
    return bool(waiting_on(plan, task_id))


def ready_handoffs(plan: Plan) -> list[PlanTask]:
    """human_handles tasks whose handoff (e.g. a ticket) should be opened now.

    A task with an open ``problem`` isn't retried automatically: retrying on
    every refresh while the service desk is off would pile up failures. A person
    looks at it and marks it done or skipped.
    """
    return [
        t
        for t in plan.tasks
        if t.mode is TaskMode.HUMAN_HANDLES
        and t.connector_action is not None
        and t.status is TaskStatus.TODO
        and t.handoff is None
        and t.problem is None
        and not is_blocked(plan, t.task_id)
    ]


# -- changing -------------------------------------------------------------------


def complete_task(plan: Plan, task_id: str, actor: Actor, now: datetime) -> Change:
    _check_actor(plan, actor)
    task = _find(plan, task_id)
    if task.status is TaskStatus.DONE:
        return plan, []
    if task.status is TaskStatus.SKIPPED:
        raise ChangeRefused(f"'{task.title}' was skipped, so there's nothing to mark done.")
    if actor.kind not in CAN_COMPLETE[task.mode]:
        raise ChangeRefused(_not_allowed(task, actor))
    blockers = waiting_on(plan, task_id)
    if blockers and actor.kind is not ActorKind.HR:
        names = " and ".join(f"'{b.title}'" for b in blockers)
        raise ChangeRefused(f"I can't mark '{task.title}' done yet: it's waiting on {names}.")
    return _finish(plan, task, TaskStatus.DONE, EventType.TASK_COMPLETED, actor, now)


def skip_task(plan: Plan, task_id: str, actor: Actor, now: datetime) -> Change:
    _check_actor(plan, actor)
    task = _find(plan, task_id)
    if task.status is TaskStatus.SKIPPED:
        return plan, []
    if actor.kind is not ActorKind.HR:
        raise ChangeRefused(f"Only HR can skip '{task.title}'.")
    if task.status is TaskStatus.DONE:
        raise ChangeRefused(f"'{task.title}' is already done, so it can't be skipped.")
    return _finish(plan, task, TaskStatus.SKIPPED, EventType.TASK_SKIPPED, actor, now)


def record_handoff(plan: Plan, task_id: str, handoff: Handoff, actor: Actor, now: datetime) -> Change:
    """The handoff was opened (e.g. a ticket created). Clears any earlier problem."""
    task = _find(plan, task_id)
    if task.handoff == handoff:
        return plan, []
    _check_can_hand_off(task)
    changed = _replace(task, handoff=handoff, problem=None)
    event = _event(EventType.TASK_HANDED_OFF, plan, actor, now, task_id=task_id, ticket_id=handoff.ticket_id)
    return _with_task(plan, changed), [event]


def record_handoff_failed(plan: Plan, task_id: str, message: str, actor: Actor, now: datetime) -> Change:
    """Opening the handoff didn't work; ``message`` (the adapter's, speakable) becomes the task's problem."""
    task = _find(plan, task_id)
    if task.problem == message:
        return plan, []
    _check_can_hand_off(task)
    changed = _replace(task, problem=message)
    event = _event(EventType.TASK_HANDOFF_FAILED, plan, actor, now, task_id=task_id, message=message)
    return _with_task(plan, changed), [event]


def reschedule(plan: Plan, start_date: date, actor: Actor, now: datetime) -> Change:
    """The start date moved: recalculate due dates of unfinished tasks.

    Finished tasks keep their due date, as a record of when they were due.
    """
    if start_date == plan.start_date:
        return plan, []
    tasks = tuple(
        t if t.is_finished else _replace(t, due_date=start_date + timedelta(days=t.deadline_offset_days))
        for t in plan.tasks
    )
    changed = _replace(plan, start_date=start_date, tasks=tasks, version=plan.version + 1)
    event = _event(
        EventType.PLAN_RESCHEDULED, plan, actor, now,
        old_start_date=plan.start_date.isoformat(), new_start_date=start_date.isoformat(),
    )
    return changed, [event]


# -- helpers --------------------------------------------------------------------


def _find(plan: Plan, task_id: str) -> PlanTask:
    try:
        return plan.task(task_id)
    except KeyError:
        # task_id can come from the model's tool input, so this is an expected refusal, not a crash.
        raise ChangeRefused(f"I can't find a task called '{task_id}' in your onboarding plan.") from None


def _finish(plan: Plan, task: PlanTask, status: TaskStatus, event_type: EventType, actor: Actor, now: datetime) -> Change:
    changed = _replace(task, status=status, status_changed_at=now, status_changed_by=actor, problem=None)
    new_plan = _with_task(plan, changed)
    events = [_event(event_type, plan, actor, now, task_id=task.task_id)]
    if new_plan.is_complete:
        events.append(_event(EventType.ONBOARDING_COMPLETED, plan, actor, now))
    return new_plan, events


def _check_can_hand_off(task: PlanTask) -> None:
    if task.mode is not TaskMode.HUMAN_HANDLES or task.connector_action is None:
        raise ChangeRefused(f"'{task.title}' isn't something I hand off to someone else.")
    if task.is_finished:
        raise ChangeRefused(f"'{task.title}' is already {task.status}.")
    if task.handoff is not None:
        # Overwriting would lose track of the ticket that's already open.
        raise ChangeRefused(f"'{task.title}' has already been handed off (ticket {task.handoff.ticket_id}).")


def _check_actor(plan: Plan, actor: Actor) -> None:
    """An employee can only change their own plan.

    The agent's tools take the employee from the signed-in session, never from
    the model's input; this is a second line of defence if that's ever wrong.
    """
    if actor.kind is ActorKind.EMPLOYEE and actor.id != plan.employee_id:
        raise ChangeRefused("I can only change your own onboarding plan.")


def _not_allowed(task: PlanTask, actor: Actor) -> str:
    if task.mode is TaskMode.AGENT_DOES and actor.kind is ActorKind.EMPLOYEE:
        return f"I complete '{task.title}' myself once you've confirmed the details, so it can't be ticked off by hand."
    return f"'{task.title}' can't be marked done that way."


def _with_task(plan: Plan, task: PlanTask) -> Plan:
    tasks = tuple(task if t.task_id == task.task_id else t for t in plan.tasks)
    return _replace(plan, tasks=tasks, version=plan.version + 1)


def _replace[M: (Plan, PlanTask)](model: M, **changes: Any) -> M:
    """Like ``model_copy(update=...)``, but validated: model_copy skips the model's checks."""
    return type(model).model_validate({**dict(model), **changes})


def _event(event_type: EventType, plan: Plan, actor: Actor, now: datetime, task_id: str | None = None, **data: Any) -> DomainEvent:
    return DomainEvent(type=event_type, employee_id=plan.employee_id, task_id=task_id, actor=actor, at=now, data=data)
