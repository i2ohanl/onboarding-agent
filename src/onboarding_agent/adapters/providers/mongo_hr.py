"""MongoDB HR adapter: employee records kept in our own database.

For companies (and the demo) without an HR system to connect to: HR can add
people here, and changes the agent makes survive a restart, neither of which the
YAML adapter can do.

``seed_path`` optionally names a YAML employees file to start from (the same
format the YAML adapter reads). On first use, anyone in the file who isn't in the
database yet is added. People already there are never overwritten, so once
someone is in the database, editing them in the file has no effect.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import to_jsonable_python
from pymongo import AsyncMongoClient, UpdateOne
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.adapters.providers.yaml_hr import EmployeeFile, SeedEmployee
from onboarding_agent.config_loader import ConfigError, load_yaml_model
from onboarding_agent.models.core.common import DataOwner
from onboarding_agent.models.core.employee import Employee, NewEmployee
from onboarding_agent.storage.mongo import connect
from onboarding_agent.utils.speech import spoken_fields

log = logging.getLogger(__name__)

EMPLOYEES = "employees"
assert Employee.__data_owner__ is DataOwner.ORG  # HR manages employee records


class MongoHRSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed_path: str | None = Field(
        default=None, min_length=1, description="Employees to start with, relative to where the app runs"
    )
    writable_fields: list[str] = []
    id_prefix: str = Field(default="EMP-", min_length=1, description="New hires get this plus the next free number")


class MongoHRProvider(HRProvider):
    def __init__(self, settings: MongoHRSettings, client: AsyncMongoClient[dict[str, Any]],
                 db: AsyncDatabase[dict[str, Any]]) -> None:
        self.settings = settings
        self._client = client
        self._employees = db[EMPLOYEES]
        self._seeded = settings.seed_path is None
        self._seeding = asyncio.Lock()

    @classmethod
    def from_config(cls, settings: MongoHRSettings, credentials: dict[str, str]) -> MongoHRProvider:
        return cls(settings, *connect())

    async def aclose(self) -> None:
        await self._client.close()

    # -- reads ---------------------------------------------------------------

    async def get_employee(self, employee_id: str) -> Employee | None:
        record = await self._read(employee_id)
        return None if record is None else Employee.model_validate(record.model_dump(exclude={"leave_balances"}))

    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]:
        # Only today's balances are stored; as_of is ignored. No record or no balances = none allocated.
        record = await self._read(employee_id)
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
        # A name is either an Employee field (e.g. email) or a custom field (e.g. tshirt_size).
        standard = {k: v for k, v in fields.items() if k in Employee.model_fields}
        custom = {k: v for k, v in fields.items() if k not in standard}
        try:
            record = await self._read(employee_id)
            if record is None:
                return ActionResult.failed("I couldn't find your record in the HR system.")
            # Checked before saving: a bad value would make the whole record unreadable.
            Employee.model_validate(record.model_dump() | standard)
            # Only the changed fields are set, so two updates at once don't undo each other.
            changes = standard | {f"custom_fields.{k}": v for k, v in custom.items()}
            await self._employees.update_one({"_id": employee_id}, {"$set": to_jsonable_python(changes)})
        except ValidationError:
            return ActionResult.failed(
                f"I can't save that value for {spoken_fields(list(standard))}, so nothing was changed."
            )
        except (AdapterError, PyMongoError) as exc:
            log.warning("couldn't update %s: %s", employee_id, exc)
            return ActionResult.failed("I couldn't reach the HR records, so nothing was changed.", retryable=True)
        return ActionResult.completed(
            f"I've updated {spoken_fields(list(fields))} in the HR system.", updated=sorted(fields)
        )

    async def add_employee(self, new: NewEmployee) -> ActionResult:
        try:
            await self._seed()
            if await self._employees.find_one({"email": new.email}, {"_id": 1}):
                return ActionResult.failed(f"Someone with the email {new.email} is already in the HR records.")
            if new.manager_id and not await self._employees.find_one({"_id": new.manager_id}, {"_id": 1}):
                return ActionResult.failed(f"I can't find a manager with the ID {new.manager_id}.")
            while True:
                employee = SeedEmployee(id=await self._next_id(), **new.model_dump())
                try:
                    await self._employees.insert_one({"_id": employee.id, **employee.model_dump(mode="json")})
                    break
                except DuplicateKeyError:
                    continue  # someone else was given that number a moment ago; take the next one
        except (AdapterError, PyMongoError) as exc:
            log.warning("couldn't add an employee: %s", exc)
            return ActionResult.failed("I couldn't reach the HR records, so nobody was added.", retryable=True)
        return ActionResult.completed(f"I've added {employee.name} as {employee.id}.", employee_id=employee.id)

    # -- helpers -------------------------------------------------------------

    async def _read(self, employee_id: str) -> SeedEmployee | None:
        await self._seed()
        try:
            doc = await self._employees.find_one({"_id": employee_id}, {"_id": 0})
        except PyMongoError as exc:
            raise _unreachable(exc) from exc
        if doc is None:
            return None
        try:
            return SeedEmployee.model_validate(doc)
        except ValidationError as exc:
            raise AdapterError(f"The HR record for {employee_id} is damaged and can't be read.") from exc

    async def _next_id(self) -> str:
        prefix = self.settings.id_prefix
        taken = self._employees.find({"_id": {"$regex": f"^{re.escape(prefix)}[0-9]+$"}}, {"_id": 1})
        highest = max([int(doc["_id"].removeprefix(prefix)) async for doc in taken], default=0)
        return f"{prefix}{highest + 1:05d}"

    async def _seed(self) -> None:
        async with self._seeding:
            if self._seeded:
                return
            assert self.settings.seed_path is not None
            try:
                people = load_yaml_model(Path(self.settings.seed_path), EmployeeFile).employees
            except ConfigError as exc:
                raise AdapterError(f"The employees file can't be used: {exc}") from exc
            # $setOnInsert: adds a missing person, leaves an existing one alone.
            adds = [UpdateOne({"_id": p.id}, {"$setOnInsert": p.model_dump(mode="json")}, upsert=True) for p in people]
            try:
                if adds:
                    await self._employees.bulk_write(adds)
            except PyMongoError as exc:
                raise _unreachable(exc) from exc
            self._seeded = True


def _unreachable(exc: PyMongoError) -> AdapterError:
    log.warning("employee records unavailable: %s", exc)  # details for operators; the message may reach HR
    return AdapterError("The employee records can't be reached right now.")
