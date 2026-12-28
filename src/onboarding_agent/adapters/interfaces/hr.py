from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import Any

from pydantic import BaseModel

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.models.core.employee import Employee, NewEmployee


class LeaveBalance(BaseModel):
    leave_type: str
    allocated: float
    taken: float
    pending_approval: float
    remaining: float


class HRProvider(ABC):
    """The HR system of record (employees, leave)."""

    @abstractmethod
    async def get_employee(self, employee_id: str) -> Employee | None: ...

    @abstractmethod
    async def update_employee(self, employee_id: str, fields: dict[str, Any]) -> ActionResult:
        """Update canonical/custom fields. Adapters must enforce their writable-field allowlist."""

    @abstractmethod
    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]: ...

    async def add_employee(self, new: NewEmployee) -> ActionResult:
        """Add a hire; ``data["employee_id"]`` is the id they were given.

        For HR's page only, never the agent. Off by default: most HR systems have
        their own way of adding people, and that's where it should happen.
        """
        return ActionResult.failed("I can't add people here. Please add them in the HR system itself.")

    @property
    def writable_fields(self) -> tuple[str, ...]:
        """The fields ``update_employee`` accepts (the adapter's allowlist).

        The agent offers only these to the model, so it never proposes a change
        the adapter would refuse. Empty (the default) means nothing is writable.
        """
        return ()

    async def aclose(self) -> None:
        """Release network resources."""
