"""Standard interfaces the agent depends on. Adapters implement these; the agent never imports an adapter."""

from onboarding_agent.adapters.interfaces.calendar import CalendarProvider, MeetingRequest
from onboarding_agent.adapters.interfaces.email import EmailMessage, EmailProvider
from onboarding_agent.adapters.interfaces.embeddings import EmbeddingProvider
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.adapters.interfaces.llm import LLMProvider
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketingProvider, TicketRequest

__all__ = [
    "CalendarProvider", "EmailMessage", "EmailProvider", "EmbeddingProvider", "HRProvider", "LLMProvider", "LeaveBalance",
    "MeetingRequest", "Ticket", "TicketRequest", "TicketingProvider",
]
