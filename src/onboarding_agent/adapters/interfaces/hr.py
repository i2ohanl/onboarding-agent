from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import Any

from pydantic import BaseModel

from onboarding_agent.adapters.base import ActionResult
from onboarding_agent.models.core.employee import Employee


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

    async def aclose(self) -> None:
        """Release network resources."""
