"""What callers see when they read a plan: the stored plan plus what's calculated from it.

``blocked``, ``waiting_on`` and ``due_status`` are never stored (they'd go stale),
so they're worked out here, once, and callers (CLI, agent tools, API, console)
never recalculate them. Read-only: changes go through the service.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict

from onboarding_agent.models.onboarding.plan import Plan, PlanTask
from onboarding_agent.onboarding.due import DueStatus, due_status
from onboarding_agent.onboarding.plan import waiting_on


class TaskView(BaseModel):
    model_config = ConfigDict(frozen=True)

    task: PlanTask
    blocked: bool
    waiting_on: tuple[str, ...]  # titles of the unfinished tasks it depends on
    due_status: DueStatus | None  # None once finished


class PlanView(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan: Plan
    today: date  # in the company's timezone; due statuses are relative to it
    tasks: tuple[TaskView, ...]

    def task(self, task_id: str) -> TaskView:
        for t in self.tasks:
            if t.task.task_id == task_id:
                return t
        raise KeyError(f"no task '{task_id}' in the plan for {self.plan.employee_id}")


class TaskChange(BaseModel):
    """The result of completing or skipping a task.

    ``changed`` is False when the task was already in that state (e.g. someone
    else marked it done first); ``task.task.status_changed_by`` says who.
    """

    model_config = ConfigDict(frozen=True)

    task: TaskView
    changed: bool


def build_view(plan: Plan, today: date) -> PlanView:
    tasks = []
    for t in plan.tasks:
        blockers = waiting_on(plan, t.task_id)
        tasks.append(
            TaskView(
                task=t,
                blocked=bool(blockers),
                waiting_on=tuple(b.title for b in blockers),
                due_status=due_status(t, today),
            )
        )
    return PlanView(plan=plan, today=today, tasks=tuple(tasks))
