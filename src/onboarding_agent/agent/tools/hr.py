"""get_leave_balance and update_my_details: the employee's own HR record.

update_my_details is one tool for the ``hr.update_employee`` connector action
(decided planning unit 2). Its input schema is built from config: only the
fields the HR adapter may write, each typed from the company's custom-field
definitions (T-shirt size: XS...XXL), so the model knows exactly what it can set
and a new writable field needs no code change.

With ``task_id`` it also finishes that ``agent_does`` task: the task must use
this action, every field the task asks for must be included, and the task is
marked done by the agent only after the HR system accepted the change.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, create_model

from onboarding_agent.adapters.base import ActionResult, AdapterError, NotConnectedError
from onboarding_agent.agent.tools.base import (
    ConfirmedTool,
    DirectTool,
    EmptyInput,
    Proposal,
    ToolContext,
    ToolInput,
    ToolRefused,
    ToolSetup,
)
from onboarding_agent.agent.tools.plan import load_plan
from onboarding_agent.models.agent.events import ConfirmationDetail
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.core.attributes import CustomFieldDef
from onboarding_agent.models.onboarding.blueprint import TASK_ID, TaskMode
from onboarding_agent.models.onboarding.plan import PlanTask
from onboarding_agent.onboarding.plan import PlanError
from onboarding_agent.onboarding.store import PlanNotFoundError, PlanStoreError
from onboarding_agent.utils.speech import field_label, spoken_list


# ---- leave ------------------------------------------------------------------------

class GetLeaveBalance(DirectTool):
    name = "get_leave_balance"
    description = "The employee's current leave balances from the HR system (days allocated, taken, pending, remaining)."

    @property
    def input_model(self) -> type[EmptyInput]:
        return EmptyInput

    async def run(self, args: EmptyInput, ctx: ToolContext) -> str:
        try:
            balances = await ctx.hr.get_leave_balances(ctx.employee.id, ctx.today)
        except NotConnectedError as exc:
            raise ToolRefused(str(exc)) from None
        except AdapterError:
            raise ToolRefused("I couldn't reach the HR system to check your leave just now.") from None
        if not balances:
            return "The HR system has no leave balances for this employee."
        return "\n".join(
            f"- {b.leave_type}: {_days(b.remaining)} remaining ({_days(b.allocated)} allocated, "
            f"{_days(b.taken)} taken, {_days(b.pending_approval)} waiting for approval)."
            for b in balances
        )


def _days(n: float) -> str:
    n = int(n) if float(n).is_integer() else n
    return f"{n} day" if n == 1 else f"{n} days"


# ---- updating details ------------------------------------------------------------------

_TYPES: dict[str, type] = {"number": float, "boolean": bool, "date": date}
FreeText = Annotated[str, StringConstraints(min_length=1, max_length=200)]


def _field_type(d: CustomFieldDef | None) -> Any:
    if d is None or d.type == "string":
        if d is not None and d.allowed_values:
            return Literal[tuple(d.allowed_values)]  # type: ignore[valid-type]
        return FreeText
    return _TYPES[d.type]


def _values_model(writable: tuple[str, ...], defs: list[CustomFieldDef]) -> type[BaseModel]:
    by_name = {d.name: d for d in defs}
    fields: dict[str, Any] = {}
    for name in writable:
        d = by_name.get(name)
        description = (d.description if d else "") or field_label(name)
        fields[name] = (_field_type(d) | None, Field(default=None, description=description))
    return create_model("DetailValues", __base__=ToolInput, **fields)


class UpdateMyDetails(ConfirmedTool):
    name = "update_my_details"
    description = (
        "Change the employee's own details in the HR system (only the fields listed). The employee "
        "is asked to confirm first. Pass task_id to also finish that onboarding task; it then needs "
        "every field the task asks for."
    )

    def __init__(self, writable: tuple[str, ...], custom_fields: list[CustomFieldDef]) -> None:
        if not writable:
            raise ValueError("update_my_details needs at least one writable field; don't offer it otherwise")
        values = _values_model(writable, custom_fields)
        self._input = create_model(
            "UpdateMyDetailsInput",
            __base__=ToolInput,
            values=(values, Field(description="Only the fields to change")),
            task_id=(str | None, Field(default=None, pattern=TASK_ID, description="Task to finish, from get_my_plan")),
        )

    @classmethod
    def from_setup(cls, setup: ToolSetup) -> UpdateMyDetails | None:
        """Left out when the HR adapter can write nothing (no ``writable_fields``, or HR not connected)."""
        if not setup.hr.writable_fields:
            return None
        return cls(setup.hr.writable_fields, setup.company.custom_fields)

    @property
    def input_model(self) -> type[BaseModel]:
        return self._input

    async def propose(self, args: Any, ctx: ToolContext) -> Proposal:
        values = _changes(args)
        task = await self._check_task(args.task_id, values, ctx) if args.task_id else None
        changes = spoken_list([f"{field_label(k)} to {_spoken(v)}" for k, v in values.items()])
        summary = f"I'll update your {changes} in the HR system"
        summary += f", and tick off '{task.title}'. OK?" if task else ". OK?"
        return Proposal(
            summary=summary,
            details=tuple(ConfirmationDetail(label=field_label(k), value=_spoken(v)) for k, v in values.items()),
            task_id=task.task_id if task else None,
            fields=tuple(values),
        )

    async def execute(self, args: Any, ctx: ToolContext) -> ActionResult:
        values = _changes(args)
        task: PlanTask | None = None
        if args.task_id:
            try:
                task = await self._check_task(args.task_id, values, ctx)
            except ToolRefused as exc:
                return ActionResult.failed(f"Nothing was changed: {exc}")
        try:
            result = await ctx.hr.update_employee(ctx.employee.id, values)
        except AdapterError:
            # Writes should return a failed ActionResult; don't let a misbehaving adapter crash the turn.
            return ActionResult.failed("I couldn't reach the HR system, so nothing was changed.", retryable=True)
        if not result.ok or task is None:
            return result
        return ActionResult.completed(f"{result.message} {await _finish(task, ctx)}", **result.data)

    async def _check_task(self, task_id: str, values: dict[str, Any], ctx: ToolContext) -> PlanTask:
        view = await load_plan(ctx)
        found = next((t for t in view.tasks if t.task.task_id == task_id), None)
        if found is None:
            raise ToolRefused(f"I can't find a task called '{task_id}' in your onboarding plan.")
        task = found.task
        action = task.connector_action
        if task.mode is not TaskMode.AGENT_DOES or action is None or (action.connector, action.action) != (
            "hr", "update_employee"
        ):
            raise ToolRefused(f"'{task.title}' isn't done by updating your details.")
        if task.is_finished:
            raise ToolRefused(f"'{task.title}' is already done. To change your details anyway, leave out the task.")
        if found.waiting_on:
            raise ToolRefused(f"I can't do '{task.title}' yet: it's waiting on {spoken_list(list(found.waiting_on))}.")
        missing = [f for f in action.params.get("fields", []) if f not in values]
        if missing:
            raise ToolRefused(f"To finish '{task.title}' I also need your {spoken_list([field_label(f) for f in missing])}.")
        return task


def _changes(args: Any) -> dict[str, Any]:
    values = args.values.model_dump(exclude_none=True)
    if not values:
        raise ToolRefused("There's nothing to update: give at least one field.")
    return values


def _spoken(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


async def _finish(task: PlanTask, ctx: ToolContext) -> str:
    """Tick off the task after the HR change succeeded. The change stands even if this fails."""
    employee_id = ctx.employee.id
    try:
        change = await ctx.onboarding.complete_task(employee_id, task.task_id, Actor(kind=ActorKind.AGENT, id=employee_id))
    except (PlanError, PlanNotFoundError, PlanStoreError):
        return f"But I couldn't tick off '{task.title}' just now; the People Team can do it for you."
    if not change.changed:
        return f"'{task.title}' was already ticked off."
    return f"I've also ticked off '{task.title}'."
