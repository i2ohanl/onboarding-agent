"""The events one agent turn produces: the contract every client consumes.

The agent core never prints or sends anything. It yields these events, and each
client renders them its own way: the CLI prints them, the chat API turns each
one into an SSE message, a future voice client would speak them (principle 7).

Text stays speakable: citation markers are removed from ``TextChunk`` and sent as
``Citation`` events, in stream order, right after the text they support.

Every turn ends with exactly one ``TurnEnd``, so a client always knows whether
the agent finished, is waiting for a confirmation, or was cut off.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from onboarding_agent.adapters.base import ActionStatus


class _Event(BaseModel):
    # Built by our code, never parsed from outside, but an unknown field is still a bug.
    model_config = ConfigDict(frozen=True, extra="forbid")


class TextChunk(_Event):
    """A piece of the answer as it streams. Speakable: no citation markers, no ids."""

    type: Literal["text"] = "text"
    text: str


class Citation(_Event):
    """The policy passage behind the text just before it."""

    type: Literal["citation"] = "citation"
    number: int = Field(ge=1, description="Footnote number within this turn, in order of first use")
    policy_id: str
    label: str = Field(description="Speakable reference, e.g. 'UK Annual Leave Policy, Carrying over'")
    section: tuple[str, ...] = ()
    page: int | None = None


class ConfirmationDetail(_Event):
    """One line of what will happen, e.g. ("To", "People Team") or ("T-shirt size", "M")."""

    label: str
    value: str


class ConfirmationRequest(_Event):
    """The agent wants to change something and needs the employee's yes or no first.

    The turn ends after this (``TurnEnd(reason="awaiting_confirmation")``); the
    client answers with the ``id``, accept or reject, and that starts the next turn.
    """

    type: Literal["confirmation_request"] = "confirmation_request"
    id: str = Field(min_length=1)
    action: str = Field(description="Tool name, e.g. 'update_my_details'; for clients that style actions")
    summary: str = Field(min_length=1, description="Speakable question, e.g. 'I'll set your T-shirt size to M. OK?'")
    details: tuple[ConfirmationDetail, ...] = ()


class ActionOutcome(_Event):
    """What happened when a confirmed action ran. ``message`` is speakable, first person."""

    type: Literal["action_result"] = "action_result"
    confirmation_id: str
    status: ActionStatus
    message: str
    retryable: bool = False


TurnEndReason = Literal["complete", "awaiting_confirmation", "interrupted"]


class TurnEnd(_Event):
    """Always the last event of a turn.

    ``interrupted``: the answer broke off (e.g. the model provider failed
    mid-stream). Text already sent can't be unsent, so the client marks it as
    cut off and shows ``message``, a speakable apology; ``retryable`` says
    whether offering "try again" makes sense.
    """

    type: Literal["turn_end"] = "turn_end"
    reason: TurnEndReason
    message: str | None = None
    retryable: bool = False

    @model_validator(mode="after")
    def _check(self) -> TurnEnd:
        if self.reason == "interrupted" and not self.message:
            raise ValueError("an interrupted turn needs a message for the employee")
        if self.reason != "interrupted" and (self.message is not None or self.retryable):
            raise ValueError(f"only an interrupted turn has a message or retryable, not '{self.reason}'")
        return self


AgentEvent = Annotated[
    TextChunk | Citation | ConfirmationRequest | ActionOutcome | TurnEnd,
    Field(discriminator="type"),
]
