"""Fakes and builders shared by the agent tests (no MongoDB, no network, no LLM)."""

from __future__ import annotations

from datetime import UTC, datetime

from onboarding_helpers import FakeHR, FakeTicketing, InMemoryPlanStore

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.email import EmailMessage, EmailProvider
from onboarding_agent.adapters.interfaces.hr import LeaveBalance
from onboarding_agent.adapters.not_connected import NotConnectedEmail
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.models.agent.citations import CitationRegistry
from onboarding_agent.agent.tools.base import ToolContext
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Actor, ActorKind, Blueprint, CompanyConfig, Employee
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.models.service_desk.catalog import ServiceDeskCatalog
from onboarding_agent.onboarding.service import OnboardingService

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)  # Wednesday; Priya started on Tuesday 1 December
HR_USER = Actor(kind=ActorKind.HR, id="hr-anna")


class WritableHR(FakeHR):
    """FakeHR that accepts writes to ``writable`` fields and reports leave balances."""

    def __init__(self, *employees: Employee, writable: tuple[str, ...] = ("tshirt_size", "dietary_requirements")):
        super().__init__(*employees)
        self.writable = writable
        self.writes: list[tuple[str, dict]] = []
        self.update_result: ActionResult | None = None
        self.update_raises: Exception | None = None
        self.balances: list[LeaveBalance] = []

    @property
    def writable_fields(self) -> tuple[str, ...]:
        return self.writable

    async def update_employee(self, employee_id, fields):
        if self.update_raises is not None:
            raise self.update_raises
        if self.update_result is not None:
            return self.update_result
        self.writes.append((employee_id, fields))
        return ActionResult.completed(f"I've updated {', '.join(fields)} in the HR system.")

    async def get_leave_balances(self, employee_id, as_of):
        if self.down:
            raise AdapterError("HR system unreachable")
        return self.balances


class FakeEmail(EmailProvider):
    def __init__(self, result: ActionResult | None = None, raises: Exception | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self.result = result or ActionResult.completed("Sent.")
        self.raises = raises

    async def send_email(self, message):
        if self.raises is not None:
            raise self.raises
        self.sent.append(message)
        return self.result


class FakeSearch:
    """Returns ``hits`` for any question; records the questions; ``error`` makes it fail."""

    def __init__(self, hits: list[PolicyHit] | None = None, error: Exception | None = None) -> None:
        self.hits = hits or []
        self.error = error
        self.questions: list[str] = []

    async def __call__(self, question: str, employee: Employee) -> list[PolicyHit]:
        self.questions.append(question)
        if self.error is not None:
            raise self.error
        return self.hits


def company() -> CompanyConfig:
    return load_yaml_model("config/company.yaml", CompanyConfig)


def blueprint() -> Blueprint:
    return load_yaml_model("config/blueprint.yaml", Blueprint)


def service_desk() -> ServiceDeskCatalog:
    return load_yaml_model("config/service_desk.yaml", ServiceDeskCatalog)


def make_context(employee: Employee, **overrides) -> ToolContext:
    """A context for ``employee`` with fakes everywhere; override any part by keyword."""
    config = overrides.pop("company", None) or company()
    hr = overrides.pop("hr", None) or WritableHR(employee)
    store = overrides.pop("store", None) or InMemoryPlanStore()
    onboarding = overrides.pop("onboarding", None) or OnboardingService(
        blueprint=blueprint(), hr=hr, ticketing=FakeTicketing(), store=store,
        timezone=config.timezone, clock=lambda: NOW,
    )
    return ToolContext(
        employee=employee,
        company=config,
        onboarding=onboarding,
        # Wrapped like the registry does, so values are checked as in production.
        hr=CoercingHRProvider(hr, config.custom_fields),
        email=overrides.pop("email", None) or NotConnectedEmail(),
        ticketing=overrides.pop("ticketing", None) or FakeTicketing(),
        search=overrides.pop("search", None) or FakeSearch(),
        citations=overrides.pop("citations", None) or CitationRegistry(),
        clock=lambda: NOW,
        **overrides,
    )


# ---- a scripted LLM --------------------------------------------------------------------------

from onboarding_agent.adapters.interfaces.llm import (  # noqa: E402
    ChatMessage,
    LLMError,
    LLMProvider,
    TextDelta,
    TextPart,
    ToolCallPart,
    ToolCallRequested,
    TurnComplete,
)


def reply(*chunks: str, calls: list[tuple[str, dict]] = (), stop: str | None = None, error: LLMError | None = None):
    """One scripted model turn: text in ``chunks`` (streamed piece by piece), then tool calls.
    ``error`` is raised after the text, like a connection dropping mid-answer."""
    return {"chunks": list(chunks), "calls": list(calls), "stop": stop, "error": error}


class ScriptedLLM(LLMProvider):
    """Plays back ``reply(...)`` turns in order and records every request it was sent."""

    def __init__(self, *turns: dict) -> None:
        self.turns = list(turns)
        self.requests: list[list[ChatMessage]] = []
        self.system = None
        self.tools = None
        self._call_ids = 0

    async def stream_turn(self, *, system, messages, tools=()):
        self.system, self.tools = list(system), list(tools)
        self.requests.append([m.model_copy(deep=True) for m in messages])
        if not self.turns:
            raise AssertionError("the agent called the model more often than scripted")
        turn = self.turns.pop(0)
        for chunk in turn["chunks"]:
            yield TextDelta(text=chunk)
        if turn["error"] is not None:
            raise turn["error"]
        parts: list = [TextPart(text="".join(turn["chunks"]))] if turn["chunks"] else []
        for name, args in turn["calls"]:
            self._call_ids += 1
            call = ToolCallPart(id=f"call-{self._call_ids}", name=name, input=args)
            parts.append(call)
            yield ToolCallRequested(call=call)
        stop = turn["stop"] or ("tool_use" if turn["calls"] else "end_turn")
        yield TurnComplete(stop_reason=stop, message=ChatMessage(role="assistant", parts=parts))


class MemoryActionLog:
    def __init__(self, fail: bool = False) -> None:
        self.entries = []
        self.fail = fail

    async def record(self, entry):
        if self.fail:
            raise RuntimeError("mongo down")
        self.entries.append(entry)

    async def list_for(self, employee_id):
        return [e for e in self.entries if e.employee_id == employee_id]
