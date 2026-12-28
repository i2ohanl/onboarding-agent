"""Employee: fixed core fields plus company-defined custom fields."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from onboarding_agent.models.core.attributes import STANDARD_ATTRIBUTES, CustomFieldDef
from onboarding_agent.models.core.common import DataOwner

CustomValue = str | int | float | bool | date | None


class Employee(BaseModel):
    """Canonical employee record. HR adapters map their system's fields onto this."""

    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    id: str = Field(min_length=1, description="ID in the HR system of record")
    name: str = Field(min_length=1)
    email: str | None = None
    role: str = Field(min_length=1)
    location: str = Field(min_length=1)
    employment_type: str = Field(min_length=1)
    start_date: date
    manager_id: str | None = None
    custom_fields: dict[str, CustomValue] = {}

    def attribute(self, name: str) -> str | None:
        """Look up a standard attribute or a custom field by name, for ``Conditions``.

        Only string values are returned: conditions are exact-value filters, and
        comparing numbers or dates ("tenure > 2 years") would be a rules engine.
        """
        value = getattr(self, name) if name in STANDARD_ATTRIBUTES else self.custom_fields.get(name)
        return value if isinstance(value, str) else None


class NewEmployee(BaseModel):
    """A hire HR is adding. No id: the HR system gives them one."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    email: str = Field(min_length=1)  # they sign in with it, so it can't be left out here
    role: str = Field(min_length=1)
    location: str = Field(min_length=1)
    employment_type: str = Field(min_length=1)
    start_date: date
    manager_id: str | None = None


_PY_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "boolean": (bool,),
    "date": (date,),
}

_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}


def _coerce(value: Any, d: CustomFieldDef) -> Any:
    """Convert one raw value to its declared type, or return it unchanged if that's not clear-cut."""
    if value is None:
        return None
    if d.type == "string":
        return (d.canonical_value(value) or value) if isinstance(value, str) else value
    if d.type == "date" and isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return value
    if d.type == "number" and isinstance(value, str):
        # int() first: going through float would silently round long integers
        # ("12345678901234567891" -> ...168).
        try:
            return int(value.strip())
        except ValueError:
            pass
        try:
            number = float(value.strip())
        except ValueError:
            return value
        return number if math.isfinite(number) else value
    if d.type == "boolean":
        # Frappe "Check" fields arrive as 0/1.
        if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in _TRUE | _FALSE:
            return value.strip().lower() in _TRUE
    return value


def coerce_custom_fields(values: dict[str, Any], defs: list[CustomFieldDef]) -> dict[str, Any]:
    """Convert raw custom-field values (e.g. from an HR system's JSON) to their declared types.

    JSON has no date type and HR systems differ on booleans, so "2027-01-31",
    "12" or 1 arrive where a date, number or boolean was declared. String
    values in ``allowed_values`` are normalised to the declared spelling
    ("m" -> "M"). Anything that can't be converted unambiguously is left as is
    for ``validate_custom_fields`` to report. Unknown fields pass through.
    """
    by_name = {d.name: d for d in defs}
    return {k: _coerce(v, by_name[k]) if k in by_name else v for k, v in values.items()}


def validate_custom_fields(values: dict[str, CustomValue], defs: list[CustomFieldDef]) -> list[str]:
    """Check an employee's custom fields against the company's definitions.

    Expects values already passed through ``coerce_custom_fields``. Returns
    human-readable problems (empty list = valid) so the admin console can show
    all of them at once instead of failing on the first.
    """
    problems: list[str] = []
    by_name = {d.name: d for d in defs}

    for name in values.keys() - by_name.keys():
        problems.append(f"unknown custom field '{name}'")

    for d in defs:
        value = values.get(d.name)
        if value is None:
            if d.required:
                problems.append(f"custom field '{d.name}' is required")
            continue
        # bool is a subclass of int, so reject it explicitly for numbers.
        if not isinstance(value, _PY_TYPES[d.type]) or (d.type == "number" and isinstance(value, bool)):
            problems.append(f"custom field '{d.name}' must be a {d.type}")
            continue
        if isinstance(value, str) and d.canonical_value(value) is None:
            problems.append(f"custom field '{d.name}' must be one of {d.allowed_values}")
    return problems
