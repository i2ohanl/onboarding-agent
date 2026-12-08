"""Stub adapters used when a connector is disabled (or not built yet: email, calendar).

They let the agent *attempt* the action and tell the user plainly that it
doesn't have that access yet, instead of pretending or crashing.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from onboarding_agent.adapters.base import (
    ActionResult,
    NotConnectedError,
    not_connected_message,
)
from onboarding_agent.adapters.interfaces.calendar import CalendarProvider, MeetingRequest
from onboarding_agent.adapters.interfaces.email import EmailMessage, EmailProvider
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketingProvider, TicketRequest
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.utils.speech import spoken_fields, spoken_list


class NotConnectedHR(HRProvider):
    SYSTEM = "the HR system"

    async def get_employee(self, employee_id: str) -> Employee | None:
        raise NotConnectedError(not_connected_message("look up your employee record", self.SYSTEM))

    async def update_employee(self, employee_id: str, fields: dict[str, Any]) -> ActionResult:
        what = spoken_fields(list(fields)) or "your details"
        return ActionResult.not_connected(not_connected_message(f"update {what}", self.SYSTEM))

    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]:
        raise NotConnectedError(not_connected_message("check your leave balance", self.SYSTEM))


class NotConnectedTicketing(TicketingProvider):
    SYSTEM = "the service desk"

    async def create_ticket(self, request: TicketRequest) -> ActionResult:
        return ActionResult.not_connected(
            not_connected_message(f"raise a ticket: \"{request.summary}\"", self.SYSTEM)
        )

    async def get_ticket(self, ticket_id: str) -> Ticket | None:
        raise NotConnectedError(not_connected_message(f"check ticket {ticket_id}", self.SYSTEM))

    async def list_tickets_for(self, requester_email: str) -> list[Ticket]:
        raise NotConnectedError(not_connected_message("look up your requests", self.SYSTEM))


class NotConnectedEmail(EmailProvider):
    async def send_email(self, message: EmailMessage) -> ActionResult:
        to = spoken_list(message.to)
        return ActionResult.not_connected(
            not_connected_message(f"send an email to {to} about \"{message.subject}\"", "email")
        )


class NotConnectedCalendar(CalendarProvider):
    async def schedule_meeting(self, request: MeetingRequest) -> ActionResult:
        # "Tuesday 1 December at 10:00": no zero-padded day, so it reads (and speaks) naturally.
        start = request.start
        when = f"{start:%A} {start.day} {start:%B} at {start:%H:%M}"
        return ActionResult.not_connected(
            not_connected_message(f"schedule \"{request.title}\" for {when}", "your calendar")
        )
