"""Who a policy chunk is for, in a form MongoDB's vector-search filter can match.

``Conditions`` (shared with blueprint tasks) say "no restriction" by leaving an
attribute out. Vector-search filters can't express that: they reject ``$size``
and ``$eq: []``, and a missing field matches nothing, not even ``$eq: null``
(all checked against mongodb-atlas-local). So every chunk stores EVERY
filterable attribute: a list of allowed values, or ``None`` for "everyone".
The search filter is then, per attribute, "my value OR null".

Same rules as ``Conditions.matches``: all attributes must match (AND), any
listed value may match (OR), case-insensitive, and an employee with no value
for an attribute only gets chunks unrestricted on it.
"""

from __future__ import annotations

from typing import Any

from onboarding_agent.models.core.attributes import STANDARD_ATTRIBUTES, CustomFieldDef
from onboarding_agent.models.core.common import Conditions
from onboarding_agent.models.core.employee import Employee

AUDIENCE_FIELD = "audience"


def filterable_attributes(custom_fields: list[CustomFieldDef]) -> list[str]:
    """Attributes a policy can be restricted on: the standard ones plus string custom fields.

    Matches what ``validate_conditions`` accepts, so every valid ``applies_to``
    key has an index field to filter on.
    """
    return [*STANDARD_ATTRIBUTES, *(d.name for d in custom_fields if d.type == "string")]


def encode_audience(applies_to: Conditions, attributes: list[str]) -> dict[str, list[str] | None]:
    """``{location: [london]}`` -> ``{role: None, location: ["london"], employment_type: None, ...}``.

    ``Conditions`` has already lower-cased the values; ``employee_filter`` lower-cases
    the employee's side to match.
    """
    unknown = sorted(set(applies_to.root) - set(attributes))
    if unknown:
        # validate_conditions catches this at upload; reaching here means a caller skipped it,
        # and storing the chunk would silently drop the restriction.
        raise ValueError(f"applies_to uses attributes that can't be filtered on: {unknown}")
    return {name: applies_to.root.get(name) for name in attributes}


def employee_filter(employee: Employee, attributes: list[str]) -> dict[str, Any]:
    """The ``$vectorSearch`` filter for what this employee may see."""
    clauses: list[dict[str, Any]] = []
    for name in attributes:
        path = f"{AUDIENCE_FIELD}.{name}"
        value = employee.attribute(name)
        value = value.strip().lower() if value else None
        if value:
            # $in rejects null, so "my value OR everyone" needs two clauses.
            clauses.append({"$or": [{path: {"$in": [value]}}, {path: {"$eq": None}}]})
        else:
            clauses.append({path: {"$eq": None}})
    return {"$and": clauses}


def filter_paths(attributes: list[str]) -> list[str]:
    """Document paths the vector index must declare as filter fields."""
    return [f"{AUDIENCE_FIELD}.{name}" for name in attributes]
