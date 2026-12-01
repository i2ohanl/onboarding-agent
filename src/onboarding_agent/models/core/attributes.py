"""The company's employee-attribute vocabulary: standard attributes plus HR-declared custom fields.

This is what conditions (blueprint tasks, policy ``applies_to``) and employee
custom-field values are both checked against, so it lives in its own module
rather than inside either of them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from onboarding_agent.models.core.common import Conditions, StrictModel

IDENTIFIER = r"^[a-z][a-z0-9_]*$"

# Core Employee fields that conditions may filter on. Nearly every HR system has
# them; anything else a company cares about is a custom field.
STANDARD_ATTRIBUTES = ("role", "location", "employment_type")


class CustomFieldDef(StrictModel):
    """A company-defined employee field (declared in company.yaml)."""

    name: str = Field(pattern=IDENTIFIER)
    type: Literal["string", "number", "boolean", "date"] = "string"
    required: bool = False
    allowed_values: list[str] | None = None
    description: str = ""

    @model_validator(mode="after")
    def _check(self) -> CustomFieldDef:
        if self.name in STANDARD_ATTRIBUTES:
            # Employee.attribute() would always return the standard field, so the
            # custom one would be silently unreachable.
            raise ValueError(f"custom field '{self.name}' clashes with a standard attribute")
        if self.allowed_values is not None and self.type != "string":
            raise ValueError(f"custom field '{self.name}': allowed_values only applies to string fields")
        return self

    def canonical_value(self, value: str) -> str | None:
        """The declared spelling of ``value`` (case-insensitive), or None if not allowed."""
        if self.allowed_values is None:
            return value
        by_key = {v.strip().casefold(): v for v in self.allowed_values}
        return by_key.get(value.strip().casefold())


def validate_conditions(conditions: Conditions, defs: list[CustomFieldDef], where: str) -> list[str]:
    """Check a condition's keys and values against the company's attributes.

    Used when config is loaded (blueprint) and, from component 3, when a
    policy is uploaded. ``where`` names the source in messages.
    """
    problems: list[str] = []
    by_name = {d.name: d for d in defs}
    for key, values in conditions.root.items():
        if key in STANDARD_ATTRIBUTES:
            continue
        d = by_name.get(key)
        if d is None:
            known = sorted([*STANDARD_ATTRIBUTES, *by_name])
            problems.append(f"{where}: unknown attribute '{key}' (known: {', '.join(known)})")
        elif d.type != "string":
            problems.append(f"{where}: custom field '{key}' is a {d.type}; conditions only support string fields")
        else:
            unknown = [v for v in values if d.canonical_value(v) is None]
            if unknown:
                problems.append(f"{where}: {unknown} not in allowed values for '{key}': {d.allowed_values}")
    return problems

