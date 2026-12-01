"""Action-log storage: the org-owned ``agent_action_log`` collection (append-only).

Entries hold no conversation text by construction (see ``models/agent/action_log.py``),
so this collection is safe to show HR.
"""

from __future__ import annotations

from typing import Any, Protocol

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from onboarding_agent.models.agent.action_log import ActionLogEntry
from onboarding_agent.models.core.common import DataOwner

ACTION_LOG = "agent_action_log"
assert ActionLogEntry.__data_owner__ is DataOwner.ORG  # this collection is HR-visible


class ActionLogStoreError(Exception):
    """MongoDB failed. The message is for operators, not the employee."""


class ActionLogStore(Protocol):
    async def record(self, entry: ActionLogEntry) -> None: ...

    async def list_for(self, employee_id: str) -> list[ActionLogEntry]: ...


class MongoActionLogStore:
    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._log: AsyncCollection[dict[str, Any]] = db[ACTION_LOG]

    async def ensure_ready(self) -> None:
        try:
            await self._log.create_index("id", unique=True)
            await self._log.create_index([("employee_id", 1), ("at", 1)])
        except PyMongoError as exc:
            raise ActionLogStoreError(f"couldn't set up the action log: {exc}") from exc

    async def record(self, entry: ActionLogEntry) -> None:
        doc = entry.model_dump(mode="json")
        doc["at"] = entry.at  # a native date, so it sorts and shows as a date in MongoDB tools
        try:
            await self._log.insert_one(doc)
        except PyMongoError as exc:
            raise ActionLogStoreError(f"couldn't write the action log for {entry.employee_id}: {exc}") from exc

    async def list_for(self, employee_id: str) -> list[ActionLogEntry]:
        try:
            docs = [d async for d in self._log.find({"employee_id": employee_id}, {"_id": 0}).sort("at", 1)]
        except PyMongoError as exc:
            raise ActionLogStoreError(f"couldn't read the action log for {employee_id}: {exc}") from exc
        return [ActionLogEntry.model_validate(d) for d in docs]
