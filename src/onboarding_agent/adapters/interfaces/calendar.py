"""Calendar interface. v1 ships only the not-connected stub (out of scope)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from pydantic import BaseModel, Field

from onboarding_agent.adapters.base import ActionResult


class MeetingRequest(BaseModel):
    title: str
    attendees: list[str]
    start: datetime
    duration_minutes: int = Field(default=30, ge=5)
    description: str = ""


class CalendarProvider(ABC):
    @abstractmethod
    async def schedule_meeting(self, request: MeetingRequest) -> ActionResult: ...

    async def aclose(self) -> None: ...
