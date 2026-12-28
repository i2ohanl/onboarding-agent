"""Wraps any HRProvider so custom-field values are converted to their declared types, and checked on writes.

HR systems send JSON, which has no date type and no agreed way to write
booleans, so a declared date arrives as "2027-01-31" and a checkbox as 1.
Doing the conversion here, once, means every HR adapter (Frappe today, others
later) gets it for free and none can forget it. Adapters stay ignorant of the
company's custom-field definitions; they only map field names and values.

Reads convert but never reject: a missing required field must not stop the
agent from reading someone's record (reporting that is the onboarding engine's
and admin console's job). Writes are checked: a value outside the declared
type or ``allowed_values`` is refused before it reaches the HR system.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.models.core.attributes import CustomFieldDef
from onboarding_agent.models.core.employee import Employee, NewEmployee, coerce_custom_fields, validate_custom_fields
from onboarding_agent.utils.speech import field_label, spoken_list


class CoercingHRProvider(HRProvider):
    def __init__(self, inner: HRProvider, custom_fields: list[CustomFieldDef]) -> None:
        self.inner = inner
        self._defs = custom_fields

    async def get_employee(self, employee_id: str) -> Employee | None:
        employee = await self.inner.get_employee(employee_id)
        if employee is None:
            return None
        coerced = coerce_custom_fields(employee.custom_fields, self._defs)
        return employee.model_copy(update={"custom_fields": coerced})

    async def update_employee(self, employee_id: str, fields: dict[str, Any]) -> ActionResult:
        # Same conversion on the way in, so "m" is written as the declared "M".
        # Standard fields aren't in the definitions and pass through unchanged.
        coerced = coerce_custom_fields(fields, self._defs)
        # Check only the custom fields being written: a partial update mustn't fail
        # because some *other* required field is empty.
        problems: list[str] = []
        spoken: list[str] = []
        for d in self._defs:
            if d.name not in coerced:
                continue
            value = coerced[d.name]
            field_problems = validate_custom_fields({d.name: value}, [d])
            if field_problems:
                problems += field_problems
                spoken.append(_spoken_problem(d, value))
        if problems:
            # `problems` (raw field names) go in data for logs; the message is for the employee.
            return ActionResult.failed(
                f"I can't save that, so nothing was changed: {'; '.join(spoken)}.", problems=problems
            )
        return await self.inner.update_employee(employee_id, coerced)

    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]:
        return await self.inner.get_leave_balances(employee_id, as_of)

    async def add_employee(self, new: NewEmployee) -> ActionResult:
        return await self.inner.add_employee(new)  # a new hire has no custom fields yet

    @property
    def writable_fields(self) -> tuple[str, ...]:
        return self.inner.writable_fields

    async def aclose(self) -> None:
        await self.inner.aclose()


_TYPE_WORDS = {"string": "text", "number": "a number", "boolean": "yes or no", "date": "a date"}


def _spoken_problem(d: CustomFieldDef, value: Any) -> str:
    """Say what's wrong with a value ``validate_custom_fields`` rejected, plainly.

    Only three things can be wrong: it's empty (and required), it's not one of
    the allowed values, or it's the wrong type. For a field with allowed values,
    listing them is more useful than naming the type, so a wrong type there
    gets the list too.
    """
    label = field_label(d.name)
    if value is None:
        return f"{label} can't be empty"
    if d.allowed_values:
        return f"{label} must be {spoken_list(d.allowed_values, last='or')}"
    return f"{label} must be {_TYPE_WORDS[d.type]}"
