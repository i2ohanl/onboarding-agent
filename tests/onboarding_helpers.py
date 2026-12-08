"""Fakes shared by the onboarding tests (no MongoDB).

``InMemoryPlanStore`` follows the same rules as ``MongoPlanStore``: the same
contract tests run against both (test_onboarding_store.py and
test_integration_onboarding_store.py), so the fake can't drift from the real thing.
"""

from __future__ import annotations

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketingProvider, TicketRequest
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.core.events import DomainEvent
from onboarding_agent.models.onboarding.plan import Plan
from onboarding_agent.onboarding.store import (
    PlanExistsError,
    PlanNotFoundError,
    VersionConflict,
    check_new_version,
)


class InMemoryPlanStore:
    def __init__(self) -> None:
        # Plans and events are frozen models, so keeping the objects themselves is safe.
        self.plans: dict[str, Plan] = {}
        self.events: list[DomainEvent] = []

    async def insert_plan(self, plan: Plan, events: list[DomainEvent]) -> None:
        if plan.employee_id in self.plans:
            raise PlanExistsError(plan.employee_id)
        self.plans[plan.employee_id] = plan
        self.events += events

    async def save_plan(self, plan: Plan, expected_version: int, events: list[DomainEvent]) -> None:
        check_new_version(plan, expected_version)
        current = self.plans.get(plan.employee_id)
        if current is None:
            raise PlanNotFoundError(plan.employee_id)
        if current.version != expected_version:
            raise VersionConflict(f"the plan for {plan.employee_id} changed since version {expected_version}")
        self.plans[plan.employee_id] = plan
        self.events += events

    async def get_plan(self, employee_id: str) -> Plan | None:
        return self.plans.get(employee_id)

    async def list_plans(self) -> list[Plan]:
        return [self.plans[k] for k in sorted(self.plans)]

    async def list_events(self, employee_id: str) -> list[DomainEvent]:
        # sorted() is stable, so events sharing a timestamp keep the order they were saved in.
        return sorted((e for e in self.events if e.employee_id == employee_id), key=lambda e: e.at)


class InterferingPlanStore(InMemoryPlanStore):
    """Runs ``interfere`` just before the next save(s), to play another user saving in between.

    ``interfere`` gets the store and can save its own change, so the caller's save then
    hits a real version conflict.
    """

    def __init__(self) -> None:
        super().__init__()
        self.interfere = None
        self.times = 0

    async def save_plan(self, plan, expected_version, events):
        if self.interfere is not None and self.times > 0:
            self.times -= 1
            await self.interfere(self)
        await super().save_plan(plan, expected_version, events)


class FakeHR(HRProvider):
    """Employees in a dict; ``down = True`` makes every read fail like an outage."""

    def __init__(self, *employees: Employee) -> None:
        self.employees = {e.id: e for e in employees}
        self.down = False
        self.reads = 0

    async def get_employee(self, employee_id):
        self.reads += 1
        if self.down:
            raise AdapterError("HR system unreachable")
        return self.employees.get(employee_id)

    async def update_employee(self, employee_id, fields):
        raise NotImplementedError

    async def get_leave_balances(self, employee_id, as_of):
        raise NotImplementedError


class FakeTicketing(TicketingProvider):
    """A service desk that records what it's asked for. Set ``create_result`` or
    ``create_raises`` to make ticket creation fail; ``tickets`` holds what get_ticket returns."""

    def __init__(self) -> None:
        self.requests: list[TicketRequest] = []
        self.tickets: dict[str, Ticket] = {}
        self.requesters: dict[str, str | None] = {}  # ticket id -> who it was raised for
        self.create_result: ActionResult | None = None
        self.create_raises: Exception | None = None
        self.get_raises: Exception | None = None

    async def create_ticket(self, request):
        self.requests.append(request)
        if self.create_raises is not None:
            raise self.create_raises
        if self.create_result is not None:
            return self.create_result
        ticket = Ticket(id=f"IT-{len(self.requests)}", summary=request.summary, status="Open",
                        resolved=False, url=f"https://desk.example/IT-{len(self.requests)}")
        self.tickets[ticket.id] = ticket
        self.requesters[ticket.id] = request.requester_email
        return ActionResult.completed(f"I've raised ticket {ticket.id}.", ticket=ticket.model_dump())

    async def get_ticket(self, ticket_id):
        if self.get_raises is not None:
            raise self.get_raises
        return self.tickets.get(ticket_id)

    async def list_tickets_for(self, requester_email):
        if self.get_raises is not None:
            raise self.get_raises
        return [t for t in reversed(self.tickets.values()) if self.requesters.get(t.id) == requester_email]

    def resolve(self, ticket_id: str) -> None:
        self.tickets[ticket_id] = self.tickets[ticket_id].model_copy(update={"status": "Done", "resolved": True})
