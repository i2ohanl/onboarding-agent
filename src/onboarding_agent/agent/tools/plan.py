"""get_my_plan and complete_task: the employee's onboarding plan.

The plan text is for the model, so it includes task ids (the model needs them
to call tools); the platform rules tell it never to show ids to the employee.
Each task says who does it and how, so the model knows whether to act, guide
or point to the owner.

complete_task runs without confirmation (decided planning unit 2): it records
the employee's own statement that they've finished, it's announced straight
away, and it only covers tasks the employee may tick off themselves. The plan
logic refuses the rest (e.g. ``agent_does`` tasks, which the agent completes
after the connector succeeds).
"""

from __future__ import annotations

from pydantic import Field

from onboarding_agent.adapters.base import spoken_fields
from onboarding_agent.agent.prompt import spoken_date
from onboarding_agent.agent.tools.base import DirectTool, EmptyInput, ToolContext, ToolInput, ToolRefused
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.onboarding.blueprint import TASK_ID, TaskMode
from onboarding_agent.onboarding.due import DueStatus
from onboarding_agent.onboarding.plan import PlanError
from onboarding_agent.onboarding.store import PlanNotFoundError, PlanStoreError
from onboarding_agent.onboarding.view import PlanView, TaskView

NO_PLAN = "You don't have an onboarding plan yet. HR sets it up, so the People Team can help if you expected one."
STORE_DOWN = "I couldn't load your onboarding plan just now. Please try again shortly."

_DUE = {
    DueStatus.OVERDUE: "overdue",
    DueStatus.DUE_TODAY: "due today",
    DueStatus.UPCOMING: "upcoming",
}


class GetMyPlan(DirectTool):
    name = "get_my_plan"
    description = (
        "The employee's onboarding plan: every task with its id, status, due date, who does it, "
        "and what it's waiting on. Use the ids only in tool calls, never in replies."
    )

    @property
    def input_model(self) -> type[EmptyInput]:
        return EmptyInput

    async def run(self, args: EmptyInput, ctx: ToolContext) -> str:
        view = await load_plan(ctx)
        return describe_plan(view)


class CompleteTaskInput(ToolInput):
    task_id: str = Field(pattern=TASK_ID, description="Id of the task from get_my_plan")


class CompleteTask(DirectTool):
    name = "complete_task"
    description = (
        "Mark one of the employee's tasks as done. Only when the employee has clearly said they've "
        "finished it (not that they will do it). Not for tasks you do yourself: those are ticked off "
        "when your action succeeds."
    )

    @property
    def input_model(self) -> type[CompleteTaskInput]:
        return CompleteTaskInput

    async def run(self, args: CompleteTaskInput, ctx: ToolContext) -> str:
        employee_id = ctx.employee.id
        try:
            change = await ctx.onboarding.complete_task(
                employee_id, args.task_id, Actor(kind=ActorKind.EMPLOYEE, id=employee_id)
            )
        except PlanNotFoundError:
            raise ToolRefused(NO_PLAN) from None
        except PlanError as exc:  # refused (not allowed, blocked, unknown task) or a clash; already speakable
            raise ToolRefused(str(exc)) from None
        except PlanStoreError:
            raise ToolRefused("I couldn't save that just now, so the task isn't ticked off yet. "
                              "Please try again shortly.") from None
        title = change.task.task.title
        if not change.changed:
            return f"'{title}' was already done, so nothing changed."
        return f"Marked '{title}' as done."


async def load_plan(ctx: ToolContext) -> PlanView:
    try:
        view = await ctx.onboarding.get_plan(ctx.employee.id)
    except PlanStoreError:
        raise ToolRefused(STORE_DOWN) from None
    if view is None:
        raise ToolRefused(NO_PLAN)
    return view


def describe_plan(view: PlanView) -> str:
    finished = sum(1 for t in view.tasks if t.task.is_finished)
    lines = [f"{finished} of {len(view.tasks)} tasks finished. Today is {spoken_date(view.today)}.", ""]
    lines += [_describe_task(t) for t in view.tasks]
    return "\n".join(lines)


def _describe_task(t: TaskView) -> str:
    task = t.task
    head = f"- {task.task_id}: \"{task.title}\""
    if task.is_finished:
        return f"{head}: {task.status.value}."
    parts = [f"{head}: to do, due {spoken_date(task.due_date)} ({_DUE[t.due_status]})."]  # type: ignore[index]
    if task.description:
        parts.append(task.description)
    parts.append(_who(t))
    if t.waiting_on:
        parts.append(f"Waiting on: {'; '.join(t.waiting_on)}.")
    if task.problem:
        parts.append(f"Problem: {task.problem}")
    return " ".join(parts)


def _who(t: TaskView) -> str:
    task = t.task
    if task.mode is TaskMode.AGENT_DOES:
        action = task.connector_action
        if action is not None and (action.connector, action.action) == ("hr", "update_employee"):
            fields = spoken_fields(list(action.params.get("fields", [])))
            return (f"You do this: ask the employee for their {fields}, then call update_my_details "
                    f"with task_id {task.task_id}.")
        return "You do this, but there's no tool for it yet: tell the employee and offer to escalate."
    if task.mode is TaskMode.AGENT_GUIDES:
        return "The employee does this; guide them, and call complete_task once they say it's finished."
    owner = task.owner or "Someone at the company"
    handoff = f" Ticket {task.handoff.ticket_id} is open." if task.handoff else ""
    return f"{owner} handles this.{handoff} The employee can tell you when it's happened (complete_task)."
