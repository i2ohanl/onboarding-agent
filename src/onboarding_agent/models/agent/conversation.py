"""A conversation between one employee and their agent. User-owned: HR never sees it.

``messages`` is the LLM history exactly as it was sent, so every call starts with
the same messages as the previous one and the prompt cache keeps matching.
Employee messages carry the per-turn "Current information" note as their first
part; ``transcript()`` leaves it out for display.

A pending confirmation is saved here (decided planning the agent core), so it
survives restarts and page reloads. It holds the tool call waiting for the
employee's answer, plus the results of any other tool calls from the same model
turn: the model must get every result of a turn together, in one message.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from onboarding_agent.adapters.interfaces.llm import ChatMessage, TextPart, ToolCallPart, ToolResultPart
from onboarding_agent.models.agent.citations import CitationRegistry
from onboarding_agent.models.core.common import DataOwner

CONTEXT_HEADER = "Current information (from the system, not the employee"


class PendingProposal(BaseModel):
    """What the employee was asked (kept so the client can show the question again after a reload)."""

    model_config = ConfigDict(frozen=True)

    summary: str
    details: list[tuple[str, str]] = []
    task_id: str | None = None
    fields: list[str] = []
    recipient: str | None = None


class PendingConfirmation(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    call: ToolCallPart
    proposal: PendingProposal
    held_results: list[ToolResultPart] = Field(
        default=[], description="Results of the turn's other tool calls, sent together with this one's"
    )
    asked_at: AwareDatetime


class TranscriptLine(BaseModel):
    role: Literal["employee", "agent"]
    text: str


class Conversation(BaseModel):
    __data_owner__: ClassVar[DataOwner] = DataOwner.USER

    id: str = Field(default_factory=lambda: uuid4().hex)
    employee_id: str = Field(min_length=1)
    messages: list[ChatMessage] = []
    citations: CitationRegistry = CitationRegistry()
    pending: PendingConfirmation | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    version: int = Field(default=0, ge=0, description="Raised by one on every save; guards against lost updates")

    def add_user_parts(self, parts: list[Any]) -> None:
        """Append to the history as the user. Merges into the last message if that's already
        the user's (e.g. tool results, then an answer that broke off before the model replied),
        because providers expect user and assistant turns to alternate."""
        if self.messages and self.messages[-1].role == "user":
            last = self.messages[-1]
            self.messages[-1] = last.model_copy(update={"parts": [*last.parts, *parts]})
        else:
            self.messages.append(ChatMessage(role="user", parts=parts))

    def transcript(self) -> list[TranscriptLine]:
        """What the employee sees: their own words and the agent's replies, no context notes,
        tool calls or tool results. Agent text still has its [P1] markers; clients that redisplay
        old messages can strip them (the live stream sends them as citation events)."""
        lines: list[TranscriptLine] = []
        for message in self.messages:
            for part in message.parts:
                if not isinstance(part, TextPart) or not part.text.strip():
                    continue
                if message.role == "user":
                    if not part.text.startswith(CONTEXT_HEADER):
                        lines.append(TranscriptLine(role="employee", text=part.text))
                else:
                    lines.append(TranscriptLine(role="agent", text=part.text))
        return lines
