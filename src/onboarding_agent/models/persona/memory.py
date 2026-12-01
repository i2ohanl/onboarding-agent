"""User memory: facts and preferences the user shared, injected into the agent's context.

"Growth" is context engineering, not model training. User-owned: the user can
view and edit it; HR never sees it.

Each memory is its own stored record linked to its user by ``user_id``, so two
edits at once (two tabs, or the user and the agent) never overwrite each other.
MongoDB doesn't enforce that link: the data-access layer filters every query by
``user_id``, enforces the per-user cap before inserting, and deletes a user's
memories with the user.

Strict because users edit it through the API. Capped because every item goes
into every prompt: unbounded memory means growing cost and old items crowding
out useful context.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar, Literal

from pydantic import Field

from onboarding_agent.models.core.common import DataOwner, StrictModel

MAX_MEMORY_ITEMS = 50  # per user


class MemoryItem(StrictModel):
    """One remembered fact or preference: the stored record."""

    __data_owner__: ClassVar[DataOwner] = DataOwner.USER

    id: str
    user_id: str = Field(min_length=1, description="The user this memory belongs to")
    kind: Literal["preference", "fact"]
    content: str = Field(min_length=1, max_length=500)
    source: Literal["user", "agent"] = Field(description="Typed by the user, or proposed by the agent")
    created_at: datetime
    updated_at: datetime


class UserMemory(StrictModel):
    """All of one user's memories, as handed to prompt assembly. Not stored as one document."""

    user_id: str
    items: list[MemoryItem] = Field(default=[], max_length=MAX_MEMORY_ITEMS)
