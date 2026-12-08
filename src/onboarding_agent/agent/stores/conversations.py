"""Conversation storage: the user-owned ``user_conversations`` collection.

Privacy (principle 5) is enforced here, not in the API: every read takes the
employee whose conversations they are and filters on it, and there is no
method that reads across employees. An HR view built on this layer simply has
nothing to call.

Saves use a version number like plans do: a save only succeeds if the
conversation is still at the version that was read, so two turns at once (two
browser tabs) can't silently overwrite each other's messages.

Stored as JSON-mode data (provider_raw and citations are plain JSON already),
plus a native ``updated_at`` so "latest conversation" sorts by real time.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

import pymongo
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from onboarding_agent.models.agent.conversation import Conversation
from onboarding_agent.models.core.common import DataOwner

CONVERSATIONS = "user_conversations"
assert Conversation.__data_owner__ is DataOwner.USER  # never served to HR


class ConversationStoreError(Exception):
    """MongoDB failed. The message is for operators, not the employee."""


class ConversationConflict(Exception):
    """The conversation was saved by another turn since it was read. Nothing was written."""


class ConversationStore(Protocol):
    async def get(self, employee_id: str, conversation_id: str) -> Conversation | None: ...

    async def latest(self, employee_id: str) -> Conversation | None: ...

    async def save(self, conversation: Conversation, now: datetime) -> Conversation:
        """Insert (version 0) or update; returns the saved copy with its new version and time."""
        ...


class MongoConversationStore:
    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._conversations: AsyncCollection[dict[str, Any]] = db[CONVERSATIONS]

    async def ensure_ready(self) -> None:
        try:
            await self._conversations.create_index([("employee_id", 1), ("updated", pymongo.DESCENDING)])
        except PyMongoError as exc:
            raise ConversationStoreError(f"couldn't set up conversation storage: {exc}") from exc

    async def get(self, employee_id: str, conversation_id: str) -> Conversation | None:
        return await self._find_one({"_id": conversation_id, "employee_id": employee_id})

    async def latest(self, employee_id: str) -> Conversation | None:
        return await self._find_one({"employee_id": employee_id}, sort=[("updated", pymongo.DESCENDING)])

    async def save(self, conversation: Conversation, now: datetime) -> Conversation:
        saved = conversation.model_copy(update={"version": conversation.version + 1, "updated_at": now})
        doc = {"_id": saved.id, **saved.model_dump(mode="json"), "updated": now}
        try:
            if conversation.version == 0:
                await self._conversations.insert_one(doc)
            else:
                result = await self._conversations.replace_one(
                    {"_id": saved.id, "employee_id": saved.employee_id, "version": conversation.version}, doc
                )
                if result.matched_count == 0:
                    raise ConversationConflict(f"conversation {saved.id} changed since version {conversation.version}")
        except PyMongoError as exc:
            raise ConversationStoreError(f"couldn't save conversation {saved.id}: {exc}") from exc
        return saved

    async def _find_one(self, query: dict[str, Any], **kwargs: Any) -> Conversation | None:
        try:
            doc = await self._conversations.find_one(query, {"_id": 0, "updated": 0}, **kwargs)
        except PyMongoError as exc:
            raise ConversationStoreError(f"couldn't read a conversation: {exc}") from exc
        return None if doc is None else Conversation.model_validate(doc)
