"""File-backed demo service desk: tickets kept in a JSON file, for demos and local development.

Jira arrives in component 10. Until then this lets the demo show a real
handoff: the engine opens a ticket for ``laptop-setup``, "IT" resolves it with
``onboarding_agent.demo_desk.cli``, and the task completes itself on the next
refresh. Switching to Jira is a config change, not a code change.

Unlike the YAML HR adapter, it writes its file: tickets are created by the app
and resolved by a separate process (the IT desk CLI), so they must outlive both.
The file is therefore runtime data (gitignored), not a seed file.

Two processes can write at once, so every read-modify-write holds a lock
(``<file>.lock``), and the file is replaced atomically, so a reader never sees
half a file. ``fcntl`` is Unix-only, which covers macOS and the Docker image.

Not meant for production: there's no real service desk behind it.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketingProvider, TicketRequest
from onboarding_agent.config_loader import format_validation_error

ID_PREFIX = "DESK-"


class FileTicketingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="The tickets file, relative to where the app runs; created if missing")


class StoredTicket(TicketRequest):
    """One ticket as saved. Strict, so a hand-edited file with a typo fails instead of being misread."""

    model_config = ConfigDict(extra="forbid")

    id: str
    status: Literal["Open", "Resolved"] = "Open"
    created_at: AwareDatetime
    resolved_at: AwareDatetime | None = None

    def to_ticket(self) -> Ticket:
        return Ticket(id=self.id, summary=self.summary, status=self.status, resolved=self.status == "Resolved",
                      created_at=self.created_at)


class TicketFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tickets: list[StoredTicket] = []

    @model_validator(mode="after")
    def _unique_ids(self) -> TicketFile:
        ids = [t.id for t in self.tickets]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate ticket ids: {duplicates}")
        return self

    def next_id(self) -> str:
        """DESK-1, DESK-2, ...: one more than the highest number used, so a deleted ticket's id isn't reused."""
        numbers = [int(t.id[len(ID_PREFIX):]) for t in self.tickets
                   if t.id.startswith(ID_PREFIX) and t.id[len(ID_PREFIX):].isdigit()]
        return f"{ID_PREFIX}{max(numbers, default=0) + 1}"


class FileTicketingProvider(TicketingProvider):
    def __init__(self, settings: FileTicketingSettings, clock: Callable[[], datetime] | None = None) -> None:
        self.settings = settings
        self._path = Path(settings.path)
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def from_config(cls, settings: FileTicketingSettings, credentials: dict[str, str]) -> FileTicketingProvider:
        return cls(settings)

    # -- TicketingProvider ---------------------------------------------------

    async def create_ticket(self, request: TicketRequest) -> ActionResult:
        try:
            stored = await asyncio.to_thread(self._create, request)
        except _Unreadable:
            # A broken file stays broken until someone fixes it: not worth retrying.
            return ActionResult.failed("I couldn't raise a ticket: the service desk's records can't be read.")
        except OSError:
            return ActionResult.failed("I couldn't raise a ticket with the service desk.", retryable=True)
        ticket = stored.to_ticket()
        return ActionResult.completed(
            f"I've raised ticket {ticket.id} with the service desk.", ticket=ticket.model_dump()
        )

    async def get_ticket(self, ticket_id: str) -> Ticket | None:
        stored = (await asyncio.to_thread(self._read)).get(ticket_id)
        return stored.to_ticket() if stored else None

    async def list_tickets_for(self, requester_email: str) -> list[Ticket]:
        key = requester_email.strip().casefold()
        mine = [t for t in (await asyncio.to_thread(self._read)).values()
                if t.requester_email and t.requester_email.strip().casefold() == key]
        return [t.to_ticket() for t in sorted(mine, key=lambda t: t.created_at, reverse=True)]

    # -- the IT side (used by the demo desk CLI, not part of the interface) --

    async def list_tickets(self) -> list[StoredTicket]:
        return list((await asyncio.to_thread(self._read)).values())

    async def get_stored(self, ticket_id: str) -> StoredTicket | None:
        return (await asyncio.to_thread(self._read)).get(ticket_id)

    async def resolve_ticket(self, ticket_id: str) -> tuple[StoredTicket, bool] | None:
        """Mark a ticket resolved, as IT would: (ticket, whether it changed), or None if there's no such ticket.

        Resolving twice is a no-op (changed = False), so the CLI can say "already resolved".
        """
        return await asyncio.to_thread(self._resolve, ticket_id)

    # -- file access (blocking; run in a thread) -----------------------------

    def _create(self, request: TicketRequest) -> StoredTicket:
        with self._locked():
            data = self._load()
            stored = StoredTicket(**request.model_dump(), id=data.next_id(), created_at=self._clock())
            data.tickets.append(stored)
            self._save(data)
        return stored

    def _resolve(self, ticket_id: str) -> tuple[StoredTicket, bool] | None:
        with _as_adapter_error(), self._locked():
            data = self._load()
            for i, t in enumerate(data.tickets):
                if t.id == ticket_id:
                    if t.status == "Resolved":
                        return t, False
                    data.tickets[i] = t.model_copy(update={"status": "Resolved", "resolved_at": self._clock()})
                    self._save(data)
                    return data.tickets[i], True
        return None

    def _read(self) -> dict[str, StoredTicket]:
        with _as_adapter_error():
            return {t.id: t for t in self._load().tickets}

    def _load(self) -> TicketFile:
        """The whole file. Missing = no tickets yet; anything unreadable raises ``_Unreadable``."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return TicketFile()
        try:
            return TicketFile.model_validate(json.loads(text))
        except json.JSONDecodeError as exc:
            raise _Unreadable(f"The tickets file {self._path} isn't valid JSON: {exc}") from exc
        except ValidationError as exc:
            raise _Unreadable(f"The tickets file {self._path} is invalid:\n{format_validation_error(exc)}") from exc

    def _save(self, data: TicketFile) -> None:
        """Write to a temporary file next to it, then swap it in, so readers see the old or the new file."""
        text = json.dumps(data.model_dump(mode="json"), indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path.with_name(self._path.name + ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


class _Unreadable(Exception):
    """The tickets file exists but isn't a valid ticket file (bad JSON, wrong shape)."""


@contextmanager
def _as_adapter_error() -> Iterator[None]:
    """Reads (and the CLI's resolve) raise ``AdapterError``, per the adapter convention."""
    try:
        yield
    except _Unreadable as exc:
        raise AdapterError(str(exc)) from exc
    except OSError as exc:
        raise AdapterError(f"The tickets file can't be used: {exc}") from exc
