"""The service desk catalogue (``config/service_desk.yaml``): what the agent may raise.

Kept out of company.yaml because a different team owns it: the service desk
adds an application or a hardware problem without touching HR's settings.

Each request type names one specific thing from a fixed list (the application,
the security group, the hardware problem), so every ticket arrives in a shape
IT already triages, and the agent can't raise tickets about anything else.
Free text goes in the ticket's details, never in the choice itself.

Conditions work as they do for blueprint tasks: on a type (only London can ask
for a building pass) or on one option (only engineers can join a production
group). They're checked against the company's attributes when the config loads.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from onboarding_agent.models.core.common import Conditions, StrictModel
from onboarding_agent.models.core.employee import Employee

REQUEST_TYPE_ID = r"^[a-z][a-z0-9-]*$"


class RequestOption(StrictModel):
    """One thing that can be asked for, e.g. the application "Salesforce"."""

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=200, description="Helps the agent pick the right option")
    conditions: Conditions = Conditions()


class RequestType(StrictModel):
    id: str = Field(pattern=REQUEST_TYPE_ID)
    name: str = Field(min_length=1, max_length=80, description="e.g. 'Access to an application'")
    description: str = Field(min_length=1, max_length=300, description="When to use it; the agent picks a type from this")
    item_label: str = Field(min_length=1, max_length=40, description="What an option is, e.g. 'Application'")
    options: list[RequestOption] = Field(min_length=1)
    category: str | None = Field(default=None, description="Sent to the service desk with the ticket")
    priority: Literal["low", "normal", "high"] = "normal"
    conditions: Conditions = Conditions()

    @model_validator(mode="after")
    def _unique_options(self) -> RequestType:
        names = [o.name.casefold() for o in self.options]
        duplicates = sorted({o.name for o in self.options if names.count(o.name.casefold()) > 1})
        if duplicates:
            raise ValueError(f"request type '{self.id}' lists these options more than once: {duplicates}")
        return self

    def option(self, name: str) -> RequestOption | None:
        """Case-insensitive, so "salesforce" finds "Salesforce"."""
        key = name.strip().casefold()
        return next((o for o in self.options if o.name.casefold() == key), None)

    def options_for(self, employee: Employee) -> list[RequestOption]:
        return [o for o in self.options if o.conditions.matches(employee)]


class ServiceDeskCatalog(StrictModel):
    desk_name: str = Field(default="IT Service Desk", min_length=1, description="How the agent names the desk")
    request_types: list[RequestType] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> ServiceDeskCatalog:
        ids = [t.id for t in self.request_types]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate request type ids: {duplicates}")
        return self

    def request_type(self, type_id: str) -> RequestType | None:
        return next((t for t in self.request_types if t.id == type_id), None)

    def every_condition(self) -> list[tuple[str, Conditions]]:
        """(where, conditions) for every type and option, for checking against the company's attributes."""
        found: list[tuple[str, Conditions]] = []
        for t in self.request_types:
            found.append((f"service desk request type '{t.id}' conditions", t.conditions))
            found += [(f"service desk option '{t.id}' → '{o.name}' conditions", o.conditions) for o in t.options]
        return found
