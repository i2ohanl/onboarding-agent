"""YAML HR adapter: employees read from a file, for demos and local development.

Frappe hasn't been run live yet, and the onboarding engine needs employee
records to build plans. This adapter implements the same ``HRProvider``
interface from a YAML file, so switching to Frappe (cloud or self-hosted) is
a config change, not a code change.

The file is re-read on every call, so editing it (e.g. moving a start date)
shows up straight away. Writes are kept in memory, on top of the file, until
the app restarts: the app never rewrites a git-tracked seed file.

Not meant for production: there's no real HR system behind it.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.config_loader import ConfigError, load_yaml_model
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.utils.speech import spoken_fields


class YamlHRSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="The employees file, relative to where the app runs")
    writable_fields: list[str] = []


class SeedEmployee(Employee):
    """One record in the file. Strict, so a misspelt key fails instead of being ignored."""

    model_config = ConfigDict(extra="forbid")

    leave_balances: list[LeaveBalance] = []


class EmployeeFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employees: list[SeedEmployee]

    @model_validator(mode="after")
    def _unique_ids(self) -> EmployeeFile:
        ids = [e.id for e in self.employees]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate employee ids: {duplicates}")
        return self


class YamlHRProvider(HRProvider):
    def __init__(self, settings: YamlHRSettings) -> None:
        self.settings = settings
        # employee id -> fields written since startup, applied on top of the file
        self._writes: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_config(cls, settings: YamlHRSettings, credentials: dict[str, str]) -> YamlHRProvider:
        return cls(settings)

    # -- reads ---------------------------------------------------------------

    async def get_employee(self, employee_id: str) -> Employee | None:
        record = self._load().get(employee_id)
        if record is None:
            return None
        data = record.model_dump(exclude={"leave_balances"})
        writes = self._writes.get(employee_id, {})
        # A written name is either an Employee field (e.g. email) or a custom field (e.g. tshirt_size).
        standard = {k: v for k, v in writes.items() if k in Employee.model_fields}
        custom = {k: v for k, v in writes.items() if k not in standard}
        # Validated rather than model_copy'd, so a bad write can't produce an invalid Employee.
        return Employee.model_validate(data | standard | {"custom_fields": data["custom_fields"] | custom})

    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]:
        # The file holds today's balances; as_of is ignored. No record or no balances = none allocated.
        record = self._load().get(employee_id)
        return list(record.leave_balances) if record else []

    # -- writes --------------------------------------------------------------

    @property
    def writable_fields(self) -> tuple[str, ...]:
        return tuple(self.settings.writable_fields)

    async def update_employee(self, employee_id: str, fields: dict[str, Any]) -> ActionResult:
        if not fields:
            return ActionResult.failed("There was nothing to update.")
        forbidden = sorted(set(fields) - set(self.settings.writable_fields))
        if forbidden:
            return ActionResult.failed(
                f"I'm not allowed to change {spoken_fields(forbidden)} in the HR system; the People Team can."
            )
        try:
            known = employee_id in self._load()
        except AdapterError:
            return ActionResult.failed("I couldn't read the HR records, so nothing was changed.")
        if not known:
            return ActionResult.failed("I couldn't find your record in the HR system.")
        self._writes.setdefault(employee_id, {}).update(fields)
        return ActionResult.completed(
            f"I've updated {spoken_fields(list(fields))} in the HR system.", updated=sorted(fields)
        )

    # -- helpers -------------------------------------------------------------

    def _load(self) -> dict[str, SeedEmployee]:
        try:
            data = load_yaml_model(Path(self.settings.path), EmployeeFile)
        except ConfigError as exc:
            raise AdapterError(f"The employees file can't be used: {exc}") from exc
        return {e.id: e for e in data.employees}
