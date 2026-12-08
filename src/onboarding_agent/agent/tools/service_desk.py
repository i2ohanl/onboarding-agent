"""raise_service_request and get_my_requests: the employee's own service desk tickets.

One tool for every kind of request, not one per kind: the kinds and their
options come from ``config/service_desk.yaml``, which the service desk team
maintains, so a new application or hardware problem needs no code change. The
input schema is built from that file, so the model sees exactly what it may
request, and anything else fails validation before the employee is asked.

These requests aren't onboarding tasks: they're raised whenever the employee
asks, and nothing in the plan changes.

get_my_requests asks the service desk, not our own records, because only the
desk knows whether a ticket is still open. It finds tickets by the employee's
work email, so it also shows handoffs opened for them (the laptop ticket).
Raising a request therefore needs a work email too: without one the employee
couldn't find the ticket again, and IT couldn't reach them.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from onboarding_agent.adapters.base import ActionResult, AdapterError, NotConnectedError, spoken_list
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketRequest
from onboarding_agent.agent.prompt import spoken_date
from onboarding_agent.agent.tools.base import (
    ConfirmedTool,
    DirectTool,
    EmptyInput,
    Proposal,
    ToolContext,
    ToolInput,
    ToolRefused,
    ToolSetup,
)
from onboarding_agent.models.agent.events import ConfirmationDetail
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.service_desk.catalog import RequestOption, RequestType, ServiceDeskCatalog
from onboarding_agent.onboarding.due import today_in

MAX_LISTED = 20  # newest first; enough for anyone in their first months
NO_EMAIL = (
    "there's no work email on your HR record, so the service desk couldn't link the ticket to you. "
    "The People Team can add it."
)


# ---- raising a request -------------------------------------------------------------------

class RaiseServiceRequest(ConfirmedTool):
    name = "raise_service_request"
    description = (
        "Raise a ticket with the service desk for the employee: access to an application or security "
        "group, a hardware problem, or another request type listed in the input. Only those types and "
        "options can be requested; if none fits, say so and offer to escalate. Ask for anything missing "
        "from the details first. The employee sees the ticket and confirms before it's raised."
    )

    def __init__(self, catalog: ServiceDeskCatalog) -> None:
        self._catalog = catalog
        items = list(dict.fromkeys(o.name for t in catalog.request_types for o in t.options))
        self._input = create_model(
            "RaiseServiceRequestInput",
            __base__=ToolInput,
            request_type=(
                Literal[tuple(t.id for t in catalog.request_types)],  # type: ignore[valid-type]
                Field(description=_describe_types(catalog)),
            ),
            item=(
                Literal[tuple(items)],  # type: ignore[valid-type]
                Field(description="One option of the chosen request type, exactly as listed under it"),
            ),
            details=(
                str,
                Field(min_length=1, max_length=1000,
                      description="What the employee needs and why, in their own terms, for the service desk"),
            ),
        )

    @classmethod
    def from_setup(cls, setup: ToolSetup) -> RaiseServiceRequest | None:
        """Needs the ticketing connector and a catalogue (config/service_desk.yaml)."""
        if not setup.company.connectors.ticketing.enabled or setup.service_desk is None:
            return None
        return cls(setup.service_desk)

    @property
    def input_model(self) -> type[BaseModel]:
        return self._input

    async def propose(self, args: Any, ctx: ToolContext) -> Proposal:
        request_type, option = self._check(args, ctx.employee)
        desk = self._catalog.desk_name
        return Proposal(
            summary=f"I'll raise a ticket with the {desk} for {request_type.name.lower()}: {option.name}. OK?",
            details=(
                ConfirmationDetail(label="Request", value=request_type.name),
                ConfirmationDetail(label=request_type.item_label, value=option.name),
                ConfirmationDetail(label="Details", value=args.details),
            ),
            recipient=desk,
        )

    async def execute(self, args: Any, ctx: ToolContext) -> ActionResult:
        try:
            request_type, option = self._check(args, ctx.employee)
        except ToolRefused as exc:  # the catalogue or the employee changed since they confirmed
            return ActionResult.failed(f"I didn't raise the ticket: {exc}")
        try:
            return await ctx.ticketing.create_ticket(_ticket(request_type, option, args.details, ctx.employee))
        except AdapterError:
            # Writes should return a failed ActionResult; don't let a misbehaving adapter crash the turn.
            return ActionResult.failed("I couldn't reach the service desk, so no ticket was raised.", retryable=True)

    def _check(self, args: Any, employee: Employee) -> tuple[RequestType, RequestOption]:
        if not employee.email:
            raise ToolRefused(f"I can't raise a ticket for you: {NO_EMAIL}")
        request_type = self._catalog.request_type(args.request_type)
        if request_type is None or not request_type.conditions.matches(employee):
            raise ToolRefused(f"{_label(request_type, args.request_type)} isn't something I can request for you.")
        allowed = request_type.options_for(employee)
        option = request_type.option(args.item)
        if option is None or option not in allowed:
            offer = (f" I can request: {spoken_list([o.name for o in allowed], last='or')}." if allowed
                     else "")
            raise ToolRefused(
                f"{args.item} isn't something I can request for you under {request_type.name.lower()}.{offer}"
            )
        return request_type, option


def _describe_types(catalog: ServiceDeskCatalog) -> str:
    """The catalogue in words, for the model. Conditions aren't shown: they're checked when
    the request is made, and the refusal names what this employee can have instead."""
    lines = ["The kind of request. Each lists its options (pass one as item):"]
    for t in catalog.request_types:
        options = "; ".join(f"{o.name} ({o.description})" if o.description else o.name for o in t.options)
        lines.append(f"- {t.id}: {t.name}. {t.description} {t.item_label} options: {options}.")
    return "\n".join(lines)


def _label(request_type: RequestType | None, type_id: str) -> str:
    return request_type.name if request_type else type_id


def _ticket(request_type: RequestType, option: RequestOption, details: str, employee: Employee) -> TicketRequest:
    return TicketRequest(
        summary=f"{request_type.name}: {option.name} for {employee.name}",
        description=(
            f"{details}\n\n"
            f"Requested by {employee.name} ({employee.role}, {employee.location}) through their onboarding assistant."
        ),
        requester_email=employee.email,
        category=request_type.category,
        priority=request_type.priority,
    )


# ---- listing requests --------------------------------------------------------------------

class GetMyRequests(DirectTool):
    name = "get_my_requests"
    description = (
        "The employee's service desk tickets, newest first, with their current status: requests they "
        "raised and tickets opened for them (e.g. their laptop)."
    )

    @classmethod
    def from_setup(cls, setup: ToolSetup) -> GetMyRequests | None:
        """Needs the ticketing connector, but no catalogue: handoff tickets exist without one."""
        return cls() if setup.company.connectors.ticketing.enabled else None

    @property
    def input_model(self) -> type[EmptyInput]:
        return EmptyInput

    async def run(self, args: EmptyInput, ctx: ToolContext) -> str:
        email = ctx.employee.email
        if not email:
            raise ToolRefused(f"I can't look up your tickets: {NO_EMAIL}")
        try:
            tickets = await ctx.ticketing.list_tickets_for(email)
        except NotConnectedError as exc:
            raise ToolRefused(str(exc)) from None
        except AdapterError:
            raise ToolRefused("I couldn't reach the service desk to check your tickets just now.") from None
        if not tickets:
            return "The service desk has no tickets for this employee."
        lines = [_describe(t, ctx) for t in tickets[:MAX_LISTED]]
        if len(tickets) > MAX_LISTED:
            lines.append(f"(and {len(tickets) - MAX_LISTED} older tickets not shown)")
        return "\n".join(lines)


def _describe(ticket: Ticket, ctx: ToolContext) -> str:
    state = "resolved" if ticket.resolved else "still open"
    line = f"- {ticket.id}: \"{ticket.summary}\", {state} (the service desk says \"{ticket.status}\")."
    if ticket.created_at is not None:
        line += f" Raised {spoken_date(today_in(ctx.company.timezone, ticket.created_at))}."
    return line
