from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from onboarding_agent.adapters.base import ActionResult


class TicketRequest(BaseModel):
    summary: str
    description: str = ""
    requester_email: str | None = None
    category: str | None = None
    priority: Literal["low", "normal", "high"] = "normal"


class Ticket(BaseModel):
    id: str
    summary: str
    status: str  # the service desk's own wording ("Done", "Resolved", "Closed - Fixed"), for showing people
    resolved: bool
    url: str | None = None
    created_at: AwareDatetime | None = None  # aware, so it converts to the company's timezone safely


class TicketingProvider(ABC):
    """Service desk used to hand work to humans (IT, facilities, HR)."""

    @abstractmethod
    async def create_ticket(self, request: TicketRequest) -> ActionResult:
        """On success, ``data['ticket']`` holds the created ``Ticket`` as a dict."""

    @abstractmethod
    async def get_ticket(self, ticket_id: str) -> Ticket | None: ...

    @abstractmethod
    async def list_tickets_for(self, requester_email: str) -> list[Ticket]:
        """Tickets raised for this person, newest first: the agent's own requests and any
        handoff opened for them. Asked of the service desk, because it knows the current status."""

    async def aclose(self) -> None: ...
