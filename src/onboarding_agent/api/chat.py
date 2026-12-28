"""The chat: each turn's events streamed to the browser as they happen (SSE).

The conversation is always the signed-in employee's own, taken from their
session. Nothing in a request can name someone else's.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints

from onboarding_agent.agent.agent import MAX_MESSAGE_CHARS, Agent
from onboarding_agent.agent.stores.conversations import ConversationStore
from onboarding_agent.api.auth import Employee
from onboarding_agent.models.agent.citations import strip_markers
from onboarding_agent.models.agent.conversation import Conversation
from onboarding_agent.models.agent.events import AgentEvent, TurnEnd

log = logging.getLogger(__name__)

NOT_SAVED = "Sorry, something went wrong on my side and I may not remember this part of our chat. Please try again."
BUSY = "I'm still working on your last message. Please wait a moment."

Turn = Callable[[Conversation], AsyncIterator[AgentEvent]]


class TurnInProgress(Exception):
    pass


class Chat:
    """Runs turns in the background, so one finishes and is saved even if the browser goes away.

    One turn at a time per employee: a second tab would otherwise answer from an
    out-of-date conversation and fail to save. Kept in memory (one server).
    """

    def __init__(self, agent: Agent, conversations: ConversationStore,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.agent = agent
        self._conversations = conversations
        self._clock = clock
        self._running: dict[str, asyncio.Task[None]] = {}  # employee id -> their turn

    async def current(self, employee_id: str) -> Conversation:
        return await self._conversations.latest(employee_id) or self._blank(employee_id)

    async def start_new(self, employee_id: str) -> None:
        if employee_id in self._running:
            raise TurnInProgress
        await self._conversations.save(self._blank(employee_id), self._clock())

    def run(self, employee_id: str, turn: Turn) -> AsyncIterator[AgentEvent]:
        """Starts the turn now; the returned events can be abandoned without stopping it."""
        if employee_id in self._running:
            raise TurnInProgress
        events: asyncio.Queue[AgentEvent] = asyncio.Queue()
        self._running[employee_id] = asyncio.create_task(self._run(employee_id, turn, events))
        return _until_turn_end(events)

    async def _run(self, employee_id: str, turn: Turn, events: asyncio.Queue[AgentEvent]) -> None:
        end = TurnEnd(reason="interrupted", message=NOT_SAVED, retryable=True)
        try:
            conversation = await self.current(employee_id)
            finished = end
            async for event in turn(conversation):
                if isinstance(event, TurnEnd):
                    finished = event
                else:
                    events.put_nowait(event)
            await self._conversations.save(conversation, self._clock())
            end = finished
        except Exception:
            log.exception("chat turn failed for %s", employee_id)
        finally:
            # Last, so that whatever the browser does next finds the turn saved and over.
            del self._running[employee_id]
            events.put_nowait(end)

    def _blank(self, employee_id: str) -> Conversation:
        now = self._clock()
        return Conversation(employee_id=employee_id, created_at=now, updated_at=now)


async def _until_turn_end(events: asyncio.Queue[AgentEvent]) -> AsyncIterator[AgentEvent]:
    while True:
        event = await events.get()
        yield event
        if isinstance(event, TurnEnd):
            return


class Message(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MESSAGE_CHARS)]


class Answer(BaseModel):
    accept: bool


router = APIRouter(prefix="/api/chat")


@router.get("")
async def history(account: Employee, request: Request) -> dict[str, Any]:
    """What the page shows when it opens."""
    chat: Chat = request.app.state.chat
    conversation = await chat.current(account.employee_id)
    pending = conversation.pending
    return {
        "agent_name": chat.agent.persona.name,
        "lines": [{"role": line.role, "text": strip_markers(line.text) if line.role == "agent" else line.text}
                  for line in conversation.transcript()],
        "pending": pending and {
            "id": pending.id, "summary": pending.proposal.summary,
            "details": [{"label": label, "value": value} for label, value in pending.proposal.details],
        },
    }


@router.post("/new", status_code=204)
async def new(account: Employee, request: Request) -> None:
    try:
        await request.app.state.chat.start_new(account.employee_id)
    except TurnInProgress:
        raise HTTPException(409, BUSY) from None


@router.post("/messages")
async def send(body: Message, account: Employee, request: Request) -> StreamingResponse:
    chat: Chat = request.app.state.chat
    return _stream(chat, account.employee_id, lambda c: chat.agent.send(c, body.text))


@router.post("/confirmations/{confirmation_id}")
async def answer(confirmation_id: str, body: Answer, account: Employee, request: Request) -> StreamingResponse:
    chat: Chat = request.app.state.chat
    return _stream(chat, account.employee_id, lambda c: chat.agent.answer(c, confirmation_id, body.accept))


def _stream(chat: Chat, employee_id: str, turn: Turn) -> StreamingResponse:
    try:
        events = chat.run(employee_id, turn)
    except TurnInProgress:
        raise HTTPException(409, BUSY) from None

    async def sse() -> AsyncIterator[str]:
        async for event in events:
            yield f"data: {event.model_dump_json()}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
