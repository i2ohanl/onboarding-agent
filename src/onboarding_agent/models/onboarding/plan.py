"""An employee's onboarding plan: their own copy of the blueprint's tasks, with status.


Frozen, with tuples for lists: plan logic returns a new plan rather than
editing one in place, so a change that's refused or not saved can't leak.
``blocked`` and due status aren't stored: they're calculated from the plan and
today's date, so they can never be stale.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from onboarding_agent.models.core.actor import Actor
from onboarding_agent.models.core.common import DataOwner
from onboarding_agent.models.onboarding.blueprint import TASK_ID, ConnectorAction, TaskMode


class TaskStatus(StrEnum):
    """Deliberately just a checklist, not a project tracker."""

    TODO = "todo"
    DONE = "done"
    SKIPPED = "skipped"  # HR decided it isn't needed; counts as finished, so it blocks nothing


FINISHED = frozenset({TaskStatus.DONE, TaskStatus.SKIPPED})


class Handoff(BaseModel):
    """Where a human_handles task was handed off, e.g. a service-desk ticket."""

    model_config = ConfigDict(frozen=True)

    ticket_id: str = Field(min_length=1)
    url: str | None = None
    opened_at: AwareDatetime


class PlanTask(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Copied from the blueprint when the plan is built.
    task_id: str = Field(pattern=TASK_ID)
    title: str = Field(min_length=1)
    description: str = ""
    mode: TaskMode
    owner: str | None = None
    connector_action: ConnectorAction | None = None
    xp: int | None = Field(default=None, ge=0, description="Per-task XP override, for progression")
    depends_on: tuple[str, ...] = ()
    # Kept so a moved start date can recalculate due_date.
    deadline_offset_days: int
    due_date: date

    # Progress.
    status: TaskStatus = TaskStatus.TODO
    status_changed_at: AwareDatetime
    status_changed_by: Actor
    handoff: Handoff | None = None
    problem: str | None = Field(
        default=None,
        min_length=1,
        description="Something a person needs to look at, e.g. why a handoff failed. "
        "Short and speakable; HR's view filters on it. Cleared once the task is finished.",
    )

    @model_validator(mode="after")
    def _check(self) -> PlanTask:
        if self.handoff is not None and self.mode is not TaskMode.HUMAN_HANDLES:
            raise ValueError(f"task '{self.task_id}': only human_handles tasks are handed off")
        if self.problem is not None and self.is_finished:
            raise ValueError(f"task '{self.task_id}': a finished task can't have an open problem")
        return self

    @property
    def is_finished(self) -> bool:
        return self.status in FINISHED


class Plan(BaseModel):
    """One employee's plan, stored as one document. Org-owned: HR may see progress."""

    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    model_config = ConfigDict(frozen=True)

    employee_id: str = Field(min_length=1)
    blueprint_name: str = Field(min_length=1)
    start_date: date
    created_at: AwareDatetime
    created_by: Actor
    # Every saved change raises it by one; a save only succeeds if it's still the
    # version that was read, so two changes at once can't overwrite each other.
    version: int = Field(ge=1)
    tasks: tuple[PlanTask, ...]

    @model_validator(mode="after")
    def _check(self) -> Plan:
        ids = [t.task_id for t in self.tasks]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate task ids in plan: {duplicates}")
        known = set(ids)
        for task in self.tasks:
            missing = [d for d in task.depends_on if d not in known]
            if missing:
                raise ValueError(f"task '{task.task_id}' depends on task(s) not in the plan: {missing}")
        return self

    def task(self, task_id: str) -> PlanTask:
        for t in self.tasks:
            if t.task_id == task_id:
                return t
        raise KeyError(f"no task '{task_id}' in the plan for {self.employee_id}")

    @property
    def is_complete(self) -> bool:
        """Every task done or skipped: onboarding is finished."""
        return all(t.is_finished for t in self.tasks)
