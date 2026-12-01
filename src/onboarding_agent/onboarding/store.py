"""Plan and event storage in MongoDB.

Two org-owned collections: ``onboarding_plans`` (one document per employee,
tasks inside) and ``onboarding_events`` (append-only).

Every write saves the plan and its events in one transaction, so a status
change and the event describing it can never disagree. ``save_plan`` only
succeeds if the plan's version is still the one that was read; otherwise it
raises ``VersionConflict`` and writes nothing. Retrying is the service's job,
because a retry has to re-read the plan and re-check the change.

How values are stored: timestamps as native MongoDB dates (UTC, millisecond
precision, so they sort and show as dates in MongoDB tools); calendar dates
(start and due dates) as "YYYY-MM-DD" text, because a day isn't a moment and
must read the same in London and Austin.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Protocol

import pymongo
from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from onboarding_agent.models.core.events import DomainEvent
from onboarding_agent.models.onboarding.plan import Plan
from onboarding_agent.storage.mongo import TRANSACTION_TIMEOUT_S

PLANS = "onboarding_plans"
EVENTS = "onboarding_events"


class PlanStoreError(Exception):
    """MongoDB failed. The message is for operators, not the employee."""


class PlanExistsError(Exception):
    def __init__(self, employee_id: str) -> None:
        super().__init__(f"{employee_id} already has an onboarding plan.")
        self.employee_id = employee_id


class PlanNotFoundError(Exception):
    def __init__(self, employee_id: str) -> None:
        super().__init__(f"{employee_id} has no onboarding plan.")
        self.employee_id = employee_id


class VersionConflict(Exception):
    """Someone else saved the plan since it was read. Nothing was written."""


class PlanStore(Protocol):
    """What the onboarding service needs from storage (lets tests use an in-memory fake)."""

    async def insert_plan(self, plan: Plan, events: list[DomainEvent]) -> None: ...

    async def save_plan(self, plan: Plan, expected_version: int, events: list[DomainEvent]) -> None: ...

    async def get_plan(self, employee_id: str) -> Plan | None: ...

    async def list_plans(self) -> list[Plan]: ...

    async def list_events(self, employee_id: str) -> list[DomainEvent]: ...


def check_new_version(plan: Plan, expected_version: int) -> None:
    """A saved change raises the version by exactly one; anything else is a bug in the caller."""
    if plan.version != expected_version + 1:
        raise ValueError(f"plan version {plan.version} doesn't follow the version it was read at ({expected_version})")


class MongoPlanStore:
    def __init__(self, client: AsyncMongoClient[dict[str, Any]], db: AsyncDatabase[dict[str, Any]]) -> None:
        self._client = client
        self._db = db
        self._plans: AsyncCollection[dict[str, Any]] = db[PLANS]
        self._events: AsyncCollection[dict[str, Any]] = db[EVENTS]

    async def ensure_ready(self) -> None:
        """Create the collections and indexes. Safe to run at every startup."""
        try:
            existing = set(await self._db.list_collection_names())
            for name in (PLANS, EVENTS):
                if name not in existing:
                    await self._db.create_collection(name)  # explicit: not every setup creates them inside a transaction
            # A plan's _id is its employee_id, so "one plan per employee" needs no extra index.
            await self._events.create_index("id", unique=True)
            # Oldest first; _id (MongoDB's own, increasing) orders events that share a timestamp.
            await self._events.create_index([("employee_id", 1), ("at", 1), ("_id", 1)])
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't set up onboarding storage: {exc}") from exc

    # -- writes ---------------------------------------------------------------

    async def insert_plan(self, plan: Plan, events: list[DomainEvent]) -> None:
        async def insert(session: Any) -> None:
            await self._plans.insert_one(_plan_doc(plan), session=session)
            await self._insert_events(events, session)

        try:
            await self._transaction(insert)
        except DuplicateKeyError as exc:
            raise PlanExistsError(plan.employee_id) from exc
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't save the plan for {plan.employee_id}: {exc}") from exc

    async def save_plan(self, plan: Plan, expected_version: int, events: list[DomainEvent]) -> None:
        check_new_version(plan, expected_version)

        async def save(session: Any) -> None:
            result = await self._plans.replace_one(
                {"_id": plan.employee_id, "version": expected_version}, _plan_doc(plan), session=session
            )
            if result.matched_count == 0:
                if await self._plans.count_documents({"_id": plan.employee_id}, session=session) == 0:
                    raise PlanNotFoundError(plan.employee_id)
                raise VersionConflict(f"the plan for {plan.employee_id} changed since version {expected_version}")
            await self._insert_events(events, session)

        try:
            # Our own exceptions abort the transaction and pass straight through.
            await self._transaction(save)
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't save the plan for {plan.employee_id}: {exc}") from exc

    # -- reads ----------------------------------------------------------------

    async def get_plan(self, employee_id: str) -> Plan | None:
        try:
            doc = await self._plans.find_one({"_id": employee_id}, {"_id": 0})
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't read the plan for {employee_id}: {exc}") from exc
        return None if doc is None else Plan.model_validate(doc)

    async def list_plans(self) -> list[Plan]:
        try:
            docs = [d async for d in self._plans.find({}, {"_id": 0}).sort("employee_id")]
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't list plans: {exc}") from exc
        return [Plan.model_validate(d) for d in docs]

    async def list_events(self, employee_id: str) -> list[DomainEvent]:
        try:
            cursor = self._events.find({"employee_id": employee_id}, {"_id": 0}).sort([("at", 1), ("_id", 1)])
            docs = [d async for d in cursor]
        except PyMongoError as exc:
            raise PlanStoreError(f"couldn't read events for {employee_id}: {exc}") from exc
        return [DomainEvent.model_validate(d) for d in docs]

    # -- helpers --------------------------------------------------------------

    async def _insert_events(self, events: list[DomainEvent], session: Any) -> None:
        if events:
            await self._events.insert_many([_to_bson(e.model_dump()) for e in events], session=session)

    async def _transaction(self, callback: Any) -> None:
        with pymongo.timeout(TRANSACTION_TIMEOUT_S):
            async with self._client.start_session() as session:
                await session.with_transaction(callback)


def _plan_doc(plan: Plan) -> dict[str, Any]:
    return {"_id": plan.employee_id, **_to_bson(plan.model_dump())}


def _to_bson(value: Any) -> Any:
    """Python values -> what MongoDB stores (see the module docstring)."""
    if isinstance(value, datetime):  # before date: a datetime is also a date
        return value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _to_bson(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_bson(v) for v in value]
    return value
