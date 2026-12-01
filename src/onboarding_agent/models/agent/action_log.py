"""The action log: one entry per change the agent proposed, confirmed or not.

Org-owned, so HR can audit what the agent changed on an employee's behalf and
that the employee agreed to it. It must never reveal what the employee talks
about (principle 5), so an entry holds only *what kind* of change it was:

* field NAMES, never values: the HR system already holds the values under its
  own access control, and a value like dietary requirements can reveal
  religion or health;
* no conversation text, search queries, email subjects or bodies;
* declined proposals are logged too: they show the agent asked before acting,
  but not why the employee said no.

Reads (policy searches, plan lookups) are never logged here; they stay in the
user-owned conversation.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from onboarding_agent.adapters.base import ActionStatus
from onboarding_agent.models.core.common import ATTRIBUTE_NAME, DataOwner
from onboarding_agent.models.onboarding.blueprint import TASK_ID

TOOL_NAME = r"^[a-z][a-z0-9_]*$"
# A name, not a value: also stops a value ("M", "Large") slipping in where a name belongs.
FieldName = Annotated[str, StringConstraints(pattern=ATTRIBUTE_NAME)]


class ActionDecision(StrEnum):
    CONFIRMED = "confirmed"
    DECLINED = "declined"


class ActionLogEntry(BaseModel):
    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    # extra="forbid": adding a "values" or "details" field later must be a deliberate change here.
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: uuid4().hex)
    employee_id: str = Field(min_length=1)
    action: str = Field(pattern=TOOL_NAME, description="The tool, e.g. 'update_my_details', 'escalate'")
    task_id: str | None = Field(default=None, pattern=TASK_ID, description="The plan task it was for, if any")
    fields: tuple[FieldName, ...] = Field(default=(), description="Names of the fields changed; never their values")
    recipient: str | None = Field(default=None, description="Who it went to, e.g. 'People Team'")
    decision: ActionDecision
    status: ActionStatus | None = Field(default=None, description="Result of a confirmed action; None if declined")
    at: AwareDatetime

    @model_validator(mode="after")
    def _check(self) -> ActionLogEntry:
        if self.decision is ActionDecision.DECLINED and self.status is not None:
            raise ValueError("a declined action never ran, so it has no status")
        if self.decision is ActionDecision.CONFIRMED and self.status is None:
            raise ValueError("a confirmed action needs the status it ended with")
        return self
