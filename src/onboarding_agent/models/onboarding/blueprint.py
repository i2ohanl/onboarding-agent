"""Onboarding blueprint: the HR-defined template a per-user plan is built from.

Validation is deliberately strict: a mistake here would surface mid-onboarding
for a real new hire. Everything that can be checked without knowing a specific
employee is checked whenever a blueprint is saved, whether it arrives from the
admin console, an import or the demo seed: ids, dependencies, cycles, deadline
syntax and order, mode rules and connector actions.

Dependencies on tasks that don't apply to an employee (their conditions don't
match) count as already done when the engine builds that employee's plan, so
a conditional task never blocks anyone it doesn't apply to.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from onboarding_agent.models.core.common import Conditions, StrictModel

TASK_ID = r"^[a-z][a-z0-9_-]*$"

# "start", "start+3d", "start-2d", "start+1w" (whitespace tolerated around the sign)
_DEADLINE_RE = re.compile(r"^start(?:\s*([+-])\s*(\d+)\s*([dw]))?$")


def parse_deadline_offset(expr: str) -> int:
    """Return the deadline's offset from the start date in calendar days."""
    match = _DEADLINE_RE.match(expr.strip().lower())
    if not match:
        raise ValueError(
            f"invalid deadline '{expr}': expected 'start', 'start+Nd', 'start-Nd' or 'start+Nw'"
        )
    sign, amount, unit = match.groups()
    if sign is None:
        return 0
    days = int(amount) * (7 if unit == "w" else 1)
    return days if sign == "+" else -days


class TaskMode(StrEnum):
    AGENT_DOES = "agent_does"  # the agent completes it through a connector (after user confirmation)
    AGENT_GUIDES = "agent_guides"  # the user does it; the agent walks them through
    HUMAN_HANDLES = "human_handles"  # a person (IT, manager, HR) does it; the agent hands off and tracks


# The write actions a task may ask for, per connector. Each is a write method on
# that connector's interface in adapters/interfaces/ (a test keeps them in sync).
# Reads aren't listed: a task's connector action is something the agent *does*.
CONNECTOR_ACTIONS: dict[str, tuple[str, ...]] = {
    "hr": ("update_employee",),
    "ticketing": ("create_ticket",),
    "email": ("send_email",),
    "calendar": ("schedule_meeting",),
}


class ConnectorAction(StrictModel):
    """A call the agent makes through an adapter, e.g. hr.update_employee."""

    connector: Literal["hr", "ticketing", "email", "calendar"]
    action: str
    params: dict[str, Any] = {}

    @model_validator(mode="after")
    def _check_action(self) -> ConnectorAction:
        known = CONNECTOR_ACTIONS[self.connector]
        if self.action not in known:
            raise ValueError(
                f"unknown action '{self.action}' for connector '{self.connector}' (known: {', '.join(known)})"
            )
        return self


class BlueprintTask(StrictModel):
    id: str = Field(pattern=TASK_ID)
    title: str = Field(min_length=1, max_length=120)
    description: str = ""
    conditions: Conditions = Conditions()
    depends_on: list[str] = []
    deadline: str = Field(description="Relative to start date: 'start', 'start+3d', 'start-2d', 'start+1w'")
    mode: TaskMode
    connector_action: ConnectorAction | None = None
    owner: str | None = Field(
        default=None, description="Who handles a human_handles task, e.g. 'IT Service Desk'"
    )
    xp: int | None = Field(default=None, ge=0, description="Overrides the default XP for completing it")

    @field_validator("deadline")
    @classmethod
    def _check_deadline(cls, v: str) -> str:
        parse_deadline_offset(v)
        return v.strip().lower()

    @model_validator(mode="after")
    def _check_mode(self) -> BlueprintTask:
        if self.mode is TaskMode.AGENT_DOES and self.connector_action is None:
            raise ValueError(f"task '{self.id}': mode agent_does requires a connector_action")
        if self.mode is TaskMode.HUMAN_HANDLES and not self.owner:
            raise ValueError(f"task '{self.id}': mode human_handles requires an owner")
        return self

    @property
    def deadline_offset_days(self) -> int:
        return parse_deadline_offset(self.deadline)

    def resolve_deadline(self, start_date: date) -> date:
        return start_date + timedelta(days=self.deadline_offset_days)


class Blueprint(StrictModel):
    name: str
    tasks: list[BlueprintTask] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_graph(self) -> Blueprint:
        ids = [t.id for t in self.tasks]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate task ids: {duplicates}")

        known = set(ids)
        for task in self.tasks:
            if task.id in task.depends_on:
                raise ValueError(f"task '{task.id}' depends on itself")
            unknown = [d for d in task.depends_on if d not in known]
            if unknown:
                raise ValueError(f"task '{task.id}' depends on unknown task(s): {unknown}")

        cycle = _find_cycle({t.id: t.depends_on for t in self.tasks})
        if cycle:
            raise ValueError(f"dependency cycle: {' -> '.join(cycle)}")

        # A task due before something it waits for can never be done on time.
        by_id = {t.id: t for t in self.tasks}
        for task in self.tasks:
            for dep in (by_id[d] for d in task.depends_on):
                if task.deadline_offset_days < dep.deadline_offset_days:
                    raise ValueError(
                        f"task '{task.id}' is due at {task.deadline} but depends on "
                        f"'{dep.id}', which is due later ({dep.deadline})"
                    )
        return self

    def task(self, task_id: str) -> BlueprintTask:
        for t in self.tasks:
            if t.id == task_id:
                return t
        # KeyError, not StopIteration: inside async code a stray StopIteration
        # turns into a confusing RuntimeError.
        raise KeyError(f"no task '{task_id}' in blueprint '{self.name}'")


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    """Depth-first search; returns the first cycle found as a path, e.g. [a, b, a]."""
    WHITE, GREY, BLACK = 0, 1, 2
    colour = dict.fromkeys(graph, WHITE)
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        colour[node] = GREY
        stack.append(node)
        for dep in graph[node]:
            if colour[dep] == GREY:
                return stack[stack.index(dep):] + [dep]
            if colour[dep] == WHITE and (found := visit(dep)):
                return found
        stack.pop()
        colour[node] = BLACK
        return None

    for node in graph:
        if colour[node] == WHITE and (found := visit(node)):
            return found
    return None
