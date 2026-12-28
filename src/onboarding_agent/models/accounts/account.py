"""An account: a person who can sign in, and what they may open.

Separate from ``Employee`` because the two have different owners: the employee
record lives in the HR system, the account lives here. ``employee_id`` links
them. It's stored rather than looked up by email each time, because emails
change (e.g. after a name change) and the link must not.

The password hash is deliberately not a field. Accounts will be listed in the
HR portal, and a hash that isn't in the model can't end up in a response or a
log line by accident; the account store hands it out separately.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import ClassVar
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from onboarding_agent.models.core.common import DataOwner

MAX_EMAIL_CHARS = 254  # the longest address email systems accept


class Role(StrEnum):
    EMPLOYEE = "employee"  # their own chat and plan
    HR = "hr"  # the HR portal; never anyone's conversations


def normalise_email(value: str) -> str:
    """The one spelling an email is stored and looked up by. Raises ValueError if it isn't one.

    Only the shape is checked: whether the address really exists is proven by
    its owner receiving the invite link.
    """
    email = value.strip().lower()
    if len(email) > MAX_EMAIL_CHARS or not re.fullmatch(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+", email):
        raise ValueError("that isn't a valid email address")
    return email


class Account(BaseModel):
    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    email: str = Field(description="Work email; what the person signs in with")
    roles: tuple[Role, ...] = Field(min_length=1)
    employee_id: str | None = Field(
        default=None, min_length=1, description="ID in the HR system; None for an HR user with no employee record"
    )
    created_at: AwareDatetime

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return normalise_email(v)

    @field_validator("roles")
    @classmethod
    def _unique_roles(cls, v: tuple[Role, ...]) -> tuple[Role, ...]:
        return tuple(sorted(set(v)))

    @model_validator(mode="after")
    def _employee_needs_a_record(self) -> Account:
        # Everything an employee sees is loaded by employee id, so without one there's nothing to show.
        if Role.EMPLOYEE in self.roles and self.employee_id is None:
            raise ValueError("an account with the employee role needs an employee_id")
        return self
