"""Domain events: short, permanent records that something happened.

The engine writes each event in the same transaction as the change it
describes, so the two can never disagree. Nothing subscribes to them:
progression calculates XP by reading a user's events with the current rules,
so XP can't be lost or awarded twice, and changed rules apply to past events.

The event types are a fixed catalog (``EventType``) rather than free strings,
so config that refers to them (progression's ``xp_rules``) is checked when it
loads: a typo like ``task_complete`` fails instead of silently awarding nothing.
Adding an event type is a code change anyway, since code has to emit it.

Lives in ``core`` because several features use it: onboarding writes events,
progression reads them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, ClassVar
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from onboarding_agent.models.core.actor import Actor
from onboarding_agent.models.core.common import DataOwner


class EventType(StrEnum):
    # About the whole plan
    PLAN_CREATED = "plan_created"
    PLAN_RESCHEDULED = "plan_rescheduled"  # the start date moved in the HR system
    ONBOARDING_COMPLETED = "onboarding_completed"  # every task is done or skipped
    # About one task
    TASK_STARTED = "task_started"
    TASK_HANDED_OFF = "task_handed_off"  # a handoff (e.g. a ticket) was opened for a human_handles task
    TASK_HANDOFF_FAILED = "task_handoff_failed"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    TASK_SKIPPED = "task_skipped"


TASK_EVENTS = frozenset(t for t in EventType if t.value.startswith("task_"))


class DomainEvent(BaseModel):
    """One event, as stored. Org-owned: it describes onboarding progress, which HR may see."""

    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    # Frozen: an event is a record of the past and is never edited.
    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    type: EventType
    employee_id: str = Field(min_length=1, description="Whose onboarding this is about")
    task_id: str | None = Field(default=None, min_length=1)
    actor: Actor
    # Timezone-aware so events from different places sort correctly; a naive time is a bug.
    at: AwareDatetime
    data: dict[str, Any] = Field(default={}, description="Small extra facts, e.g. the old and new start date")

    @model_validator(mode="after")
    def _check_task_id(self) -> DomainEvent:
        if self.type in TASK_EVENTS and self.task_id is None:
            raise ValueError(f"event '{self.type}' needs a task_id")
        if self.type not in TASK_EVENTS and self.task_id is not None:
            raise ValueError(f"event '{self.type}' is about the whole plan and takes no task_id")
        return self
