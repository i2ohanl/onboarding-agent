"""Building blocks shared by several domain models."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, RootModel, field_validator

if TYPE_CHECKING:
    from onboarding_agent.models.core.employee import Employee

ATTRIBUTE_NAME = r"^[a-z][a-z0-9_]*$"


class DataOwner(StrEnum):
    """Who owns a piece of persisted data (principle 5: privacy split).

    ORG  - may be shown to HR (employee record, onboarding task status, policies).
    USER - private to the employee; never served to HR roles
           (conversations, memory, persona overrides).

    Every persisted model sets ``__data_owner__`` so the data-access layer can
    enforce the split generically.
    """

    ORG = "org"
    USER = "user"


class StrictModel(BaseModel):
    """Base for config-like models that HR edits by hand: unknown keys are errors."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Conditions(RootModel[dict[str, list[str]]]):
    """Audience filter, used by blueprint tasks *and* policy ``applies_to``.

    A map from employee attribute to allowed values, e.g.
    ``{location: [London], department: [Engineering]}``. Keys can be a standard
    ``Employee`` attribute or any company-defined custom field, so HR decides
    which dimensions matter; no dimension is hardcoded here.

    Rules: an empty map matches everyone; all keys must match (AND); any value
    in a list may match (OR); matching is case-insensitive. An employee with
    no value for a key does not match: a restricted task or policy is never
    applied to someone it might not be meant for.

    Whether the keys are real attributes depends on the company's custom-field
    definitions, which this model can't see; ``validate_conditions`` in
    ``attributes.py`` checks that when the config is loaded.
    """

    root: dict[str, list[str]] = {}

    @field_validator("root")
    @classmethod
    def _normalise(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        bad = [k for k in v if not re.fullmatch(ATTRIBUTE_NAME, k)]
        if bad:
            raise ValueError(f"condition keys must be attribute names like 'location': {bad}")
        normalised = {k: [s.strip().lower() for s in values if s.strip()] for k, values in v.items()}
        # An empty list restricts nothing, so drop it instead of carrying it around.
        return {k: values for k, values in normalised.items() if values}

    def matches(self, employee: Employee) -> bool:
        for name, allowed in self.root.items():
            value = employee.attribute(name)
            if value is None or value.strip().lower() not in allowed:
                return False
        return True

    @property
    def is_unrestricted(self) -> bool:
        return not self.root
