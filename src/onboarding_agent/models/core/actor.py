"""Who made a change: recorded on every task status change and every domain event.

HR needs to see *how* a task got done ("ticket resolved", "the employee said so",
"HR marked it"), so the actor is stored alongside the change rather than inferred.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ActorKind(StrEnum):
    EMPLOYEE = "employee"  # the new hire, through their agent or the app
    AGENT = "agent"  # the employee's agent acting through a connector (after their confirmation)
    HR = "hr"  # an HR user, from the admin console or the CLI
    SYSTEM = "system"  # the engine itself: handoffs opened, tickets found resolved, reschedules


class Actor(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ActorKind
    id: str | None = Field(
        default=None,
        min_length=1,
        description="Who exactly, when known: the employee's or HR user's id. None for the system.",
    )
