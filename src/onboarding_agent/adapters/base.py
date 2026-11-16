"""Types shared by every adapter.

Convention:
  * reads return typed models (``None`` when not found) and raise
    ``AdapterError`` / ``NotConnectedError`` when they cannot answer;
  * writes return ``ActionResult`` - a failed or not-connected write is
    something the agent explains to the user, so it is data, not an exception.

Messages are spoken by the agent as-is, so they're in its own voice: first
person ("I couldn't..."), never "the agent".
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class ActionStatus(StrEnum):
    COMPLETED = "completed"
    NOT_CONNECTED = "not_connected"
    FAILED = "failed"


class ActionResult(BaseModel):
    status: ActionStatus
    message: str  # short, speakable, first person; the agent may relay it as-is
    retryable: bool = False  # only for FAILED: would trying again later plausibly work?
    data: dict[str, Any] = {}

    @property
    def ok(self) -> bool:
        return self.status is ActionStatus.COMPLETED

    @classmethod
    def completed(cls, message: str, **data: Any) -> ActionResult:
        return cls(status=ActionStatus.COMPLETED, message=message, data=data)

    @classmethod
    def failed(cls, message: str, *, retryable: bool = False, **data: Any) -> ActionResult:
        """``retryable=True`` for outages and rate limits ("try again later"); leave it
        False for things that will never work (not allowed, not found), so the agent
        points the user to a person instead."""
        return cls(status=ActionStatus.FAILED, message=message, retryable=retryable, data=data)

    @classmethod
    def not_connected(cls, message: str) -> ActionResult:
        return cls(status=ActionStatus.NOT_CONNECTED, message=message)


class AdapterError(Exception):
    """An external system failed or returned something we couldn't understand."""


class NotConnectedError(AdapterError):
    """A read was attempted on a connector the company hasn't enabled."""


def not_connected_message(intent: str, system: str) -> str:
    return f"I wanted to {intent}, but I don't have access to {system} yet."


def field_label(name: str) -> str:
    """Speakable form of a field name: ``tshirt_size`` -> "tshirt size".

    Good enough for the POC; proper labels ("T-shirt size") would need a label
    in the field's config (see TODO.md).
    """
    return name.replace("_", " ")


def spoken_list(items: list[str], last: str = "and") -> str:
    """["a", "b", "c"] -> "a, b and c" (or "a, b or c" with ``last="or"``), as a person would say it."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} {last} {items[-1]}"


def spoken_fields(names: list[str]) -> str:
    """Field names as speakable text: ["tshirt_size", "visa_expiry"] -> "tshirt size and visa expiry"."""
    return spoken_list([field_label(n) for n in names])
