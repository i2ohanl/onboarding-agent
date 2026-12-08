"""What a tool is, and what every tool gets when it runs.

Two kinds of tool:

* ``DirectTool`` runs as soon as the model calls it: lookups, and changes that
  are the employee's own say-so (ticking off a task they've done).
* ``ConfirmedTool`` changes something on the employee's behalf, so it runs in
  two steps: ``propose`` checks the input and describes the change without
  doing anything; ``execute`` runs it after the employee accepts. ``execute``
  checks everything again, because the employee may answer much later.

Each tool has a name, a description, a Pydantic input model and a JSON schema
built from it: the same shape MCP uses, so a thin MCP layer could expose them
later (TODO.md → MCP).

The signed-in employee comes from ``ToolContext``, never from the model's
input. Input models have no employee field and forbid extra keys, so a model
that tries to pass one gets an error, not someone else's data.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.adapters.interfaces.email import EmailProvider
from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.adapters.interfaces.llm import ToolSpec
from onboarding_agent.adapters.interfaces.ticketing import TicketingProvider
from onboarding_agent.models.agent.citations import CitationRegistry
from onboarding_agent.models.agent.events import ConfirmationDetail
from onboarding_agent.models.company.company import CompanyConfig
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.models.service_desk.catalog import ServiceDeskCatalog
from onboarding_agent.onboarding.due import today_in
from onboarding_agent.onboarding.service import OnboardingService

# (question, employee) -> best passages first. The real one is policies.search.search_policies
# with the embedder, store and filterable attributes bound in; tests pass a fake.
PolicySearch = Callable[[str, Employee], Awaitable[list[PolicyHit]]]


@dataclass(frozen=True)
class ToolContext:
    """Everything a tool may use, for one employee's turn."""

    employee: Employee  # the signed-in employee, loaded from HR at the start of the turn
    company: CompanyConfig
    onboarding: OnboardingService
    hr: HRProvider
    email: EmailProvider
    ticketing: TicketingProvider
    search: PolicySearch
    citations: CitationRegistry  # the conversation's [P1]... references
    clock: Callable[[], datetime]

    @property
    def today(self) -> date:
        return today_in(self.company.timezone, self.clock())


@dataclass(frozen=True)
class ToolSetup:
    """What a tool may look at, once at startup, to decide whether it's offered and how it's built.

    One object rather than parameters, so a tool that needs a new kind of setup
    adds a field here instead of changing ``build_tools`` and every caller.
    """

    company: CompanyConfig
    hr: HRProvider
    service_desk: ServiceDeskCatalog | None = None  # None: the company has no config/service_desk.yaml


class ToolRefused(Exception):
    """The tool can't do what was asked. The message goes back to the model as an error
    result, and the model may relay it, so it's speakable and first person."""


class ToolInput(BaseModel):
    """Base for tool inputs: strict, because the model's input is untrusted."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Proposal(BaseModel):
    """A change described, not yet made: becomes the ``ConfirmationRequest`` and, once
    answered, the action-log entry (which takes only the names, never the values)."""

    model_config = ConfigDict(frozen=True)

    summary: str = Field(min_length=1)
    details: tuple[ConfirmationDetail, ...] = ()
    task_id: str | None = None
    fields: tuple[str, ...] = ()
    recipient: str | None = None


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]

    @property
    @abstractmethod
    def input_model(self) -> type[BaseModel]:
        """A property, not a class attribute, so a tool can build it from config."""

    @classmethod
    def from_setup(cls, setup: ToolSetup) -> Self | None:
        """Build the tool, or None to leave it out. Offering a tool that can only fail would make
        the model promise things it can't do, so a tool that needs a connector or config checks
        for it here. The default suits tools that need nothing at startup."""
        return cls()

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, input_schema=json_schema(self.input_model))

    def parse(self, raw: dict[str, Any]) -> BaseModel:
        """Validate the model's input. Raises ToolRefused with a message the model can act on."""
        try:
            return self.input_model.model_validate(raw)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors())
            raise ToolRefused(f"That input isn't valid: {problems}.") from None


class DirectTool(Tool):
    @abstractmethod
    async def run(self, args: Any, ctx: ToolContext) -> str:
        """The result text for the model. Raises ToolRefused when it can't help."""


class ConfirmedTool(Tool):
    @abstractmethod
    async def propose(self, args: Any, ctx: ToolContext) -> Proposal:
        """Check and describe the change; change nothing. Raises ToolRefused."""

    @abstractmethod
    async def execute(self, args: Any, ctx: ToolContext) -> ActionResult:
        """Make the change after the employee accepted. Never raises for an expected failure:
        it re-checks and returns a failed ActionResult instead."""


class EmptyInput(ToolInput):
    pass


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema with nested models written out in place.

    Pydantic puts nested models under ``$defs`` and points to them with ``$ref``;
    a self-contained schema is simpler for every model provider to follow.
    """
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: inline(v) for k, v in node.items()}
        if isinstance(node, list):
            return [inline(v) for v in node]
        return node

    return inline(schema)
