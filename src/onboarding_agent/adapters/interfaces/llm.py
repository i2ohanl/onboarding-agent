"""Provider-neutral LLM interface.

The adapter runs exactly ONE model turn and streams it back as neutral events.
The tool-calling loop, confirmation gate and logging live in the agent core,
so they are the same whichever provider a company picks.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


# ---- request side ---------------------------------------------------------

class SystemSegment(BaseModel):
    """One layer of the system prompt. Stable layers first, marked cacheable."""

    text: str
    cacheable: bool = False


class ToolSpec(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str
    input_schema: dict[str, Any]


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ToolCallPart(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    input: dict[str, Any]


class ToolResultPart(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool_call_id: str
    content: str
    is_error: bool = False


Part = Annotated[TextPart | ToolCallPart | ToolResultPart, Field(discriminator="type")]


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    parts: list[Part]
    provider_raw: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Opaque, provider-specific copy of an assistant turn (e.g. Claude thinking "
            "blocks) used to replay it exactly. Only the adapter that wrote it reads it."
        ),
    )

    @classmethod
    def user(cls, text: str) -> ChatMessage:
        return cls(role="user", parts=[TextPart(text=text)])

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return [p for p in self.parts if isinstance(p, ToolCallPart)]


# ---- response side --------------------------------------------------------

StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]


class Usage(BaseModel):
    """Token counts for one turn. Cached tokens are counted separately from ``input_tokens``
    and priced differently (reads cheaper, writes dearer), so cost tracking needs all four."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


class TextDelta(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolCallRequested(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    call: ToolCallPart


class TurnComplete(BaseModel):
    type: Literal["turn_complete"] = "turn_complete"
    stop_reason: StopReason
    message: ChatMessage  # the full assistant message, to append to history
    usage: Usage = Usage()
    model: str | None = None  # model that actually served the turn (may differ after a fallback)


LLMEvent = TextDelta | ToolCallRequested | TurnComplete


class LLMError(Exception):
    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMProvider(ABC):
    @abstractmethod
    def stream_turn(
        self,
        *,
        system: Sequence[SystemSegment],
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[LLMEvent]:
        """Yield TextDelta*, then ToolCallRequested* (complete calls), then exactly one TurnComplete.

        Raises LLMError on provider failure. The error can come *after* some
        TextDeltas (e.g. the connection drops mid-answer), with no TurnComplete:
        that text has already been shown and can't be taken back, so the caller
        must handle a half-finished answer rather than assume failures happen
        before any output.
        """

    async def aclose(self) -> None: ...
