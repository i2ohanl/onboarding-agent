"""Email interface. v1 ships only the not-connected stub (out of scope)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel

from onboarding_agent.adapters.base import ActionResult


class EmailMessage(BaseModel):
    to: list[str]
    subject: str
    body: str


class EmailProvider(ABC):
    @abstractmethod
    async def send_email(self, message: EmailMessage) -> ActionResult: ...

    async def aclose(self) -> None: ...
