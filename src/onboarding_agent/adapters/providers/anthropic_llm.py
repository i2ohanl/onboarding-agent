"""Claude adapter for LLMProvider.

Translates neutral ChatMessages to the Messages API, streams one turn, and
returns the assistant turn both as neutral parts (for the agent) and as the
raw content blocks (``provider_raw``) so thinking blocks are replayed unchanged.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import logging

import anthropic

from onboarding_agent.adapters.interfaces.llm import (
    ChatMessage,
    LLMError,
    LLMEvent,
    LLMProvider,
    StopReason,
    SystemSegment,
    TextDelta,
    TextPart,
    ToolCallPart,
    ToolCallRequested,
    ToolResultPart,
    ToolSpec,
    TurnComplete,
    Usage,
)
from onboarding_agent.models.company.company import LLMConfig

log = logging.getLogger(__name__)

PROVIDER = "anthropic"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
# Claude ties each thinking block to the exact conversation that produced it, system prompt
# included. Our system prompt legitimately changes during a long conversation (HR edits company
# rules or the persona; a deployment updates the platform rules), which would make every replayed
# block a 400. "drop_block" tells the API to drop blocks that no longer match and carry on: the
# model loses that earlier private reasoning (and the cache misses once), not the conversation.
THINKING = {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}

_STOP_REASONS: dict[str | None, StopReason] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}

# The statuses the Anthropic SDK itself treats as worth retrying (plus any 5xx).
_RETRYABLE_STATUS = {408, 409, 429}

# Block types that must not be echoed back from *before* a fallback boundary.
_DROP_BEFORE_FALLBACK = {"thinking", "redacted_thinking", "tool_use"}


class AnthropicLLMProvider(LLMProvider):
    def __init__(
        self,
        *,
        model: str,
        max_tokens: int,
        effort: str,
        refusal_fallback: bool,
        client: anthropic.AsyncAnthropic,
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.refusal_fallback = refusal_fallback
        self._client = client

    @classmethod
    def from_config(cls, cfg: LLMConfig, credentials: dict[str, str]) -> AnthropicLLMProvider:
        return cls(
            model=cfg.model,
            max_tokens=cfg.max_tokens,
            effort=cfg.effort,
            refusal_fallback=cfg.refusal_fallback,
            client=anthropic.AsyncAnthropic(api_key=credentials["api_key"]),
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def stream_turn(
        self,
        *,
        system: Sequence[SystemSegment],
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[LLMEvent]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": _system_blocks(system),
            "messages": [_to_api_message(m) for m in messages],
            "output_config": {"effort": self.effort},
            # Automatic caching: a second cache point on the last block of the request,
            # so each call reuses the conversation the previous call already sent.
            # The system-prompt cache point (_system_blocks) is shared across employees;
            # this one is per conversation.
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            params["tools"] = [t.model_dump() for t in tools]
        params["thinking"] = THINKING
        betas = [BINDING_BETA]
        if self.refusal_fallback:
            betas.append(FALLBACK_BETA)
            params["fallbacks"] = "default"
        manager = self._client.beta.messages.stream(**params, betas=betas)

        try:
            async with manager as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(text=event.text)
                final = await stream.get_final_message()
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMError(f"Claude is temporarily unavailable: {exc}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            # The SDK has already retried these twice, so "retryable" means "try again later".
            retryable = exc.status_code in _RETRYABLE_STATUS or exc.status_code >= 500
            raise LLMError(f"Claude request failed ({exc.status_code}): {exc}", retryable=retryable) from exc

        dropped = getattr(final, "input_transformations", None) or []
        if dropped:  # expected after a system-prompt change; the turn still succeeded
            log.info("Claude dropped earlier thinking blocks: %s", dropped)
        message = _to_chat_message([block.to_dict() for block in final.content])
        for call in message.tool_calls:
            yield ToolCallRequested(call=call)
        usage = final.usage
        yield TurnComplete(
            stop_reason=_STOP_REASONS.get(final.stop_reason, "other"),
            message=message,
            usage=Usage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_input_tokens=usage.cache_read_input_tokens or 0,
                cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
            ),
            model=final.model,
        )


# ---- translation helpers (module-level so they are easy to unit test) -------

def _system_blocks(segments: Sequence[SystemSegment]) -> list[dict[str, Any]]:
    """Cache breakpoint on the LAST cacheable segment: caching is prefix-based,
    so everything before it (tools + stable system layers) is cached too."""
    blocks: list[dict[str, Any]] = [{"type": "text", "text": s.text} for s in segments]
    last_cacheable = max((i for i, s in enumerate(segments) if s.cacheable), default=None)
    if last_cacheable is not None:
        blocks[last_cacheable]["cache_control"] = {"type": "ephemeral"}
    return blocks


def _to_api_message(msg: ChatMessage) -> dict[str, Any]:
    if msg.role == "assistant" and msg.provider_raw and msg.provider_raw.get("provider") == PROVIDER:
        return {"role": "assistant", "content": msg.provider_raw["content"]}

    content: list[dict[str, Any]] = []
    for part in msg.parts:
        if isinstance(part, TextPart):
            content.append({"type": "text", "text": part.text})
        elif isinstance(part, ToolCallPart):
            content.append({"type": "tool_use", "id": part.id, "name": part.name, "input": part.input})
        elif isinstance(part, ToolResultPart):
            content.append(
                {"type": "tool_result", "tool_use_id": part.tool_call_id, "content": part.content, "is_error": part.is_error}
            )
    return {"role": msg.role, "content": content}


def _to_chat_message(blocks: list[dict[str, Any]]) -> ChatMessage:
    """Build the neutral assistant message from raw content blocks.

    With server-side fallback, a declined partial may precede a ``fallback``
    block. Its text is kept (the user already saw it), but its tool calls are
    NOT executed, and its thinking/tool_use blocks are omitted from the replay
    copy as the API requires. The fallback block itself stays in place.
    """
    boundary = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)

    replay: list[dict[str, Any]] = []
    parts: list[TextPart | ToolCallPart] = []
    for i, block in enumerate(blocks):
        kind = block.get("type")
        before_boundary = i < boundary
        if before_boundary and kind in _DROP_BEFORE_FALLBACK:
            continue
        replay.append(block)
        if kind == "text":
            parts.append(TextPart(text=block["text"]))
        elif kind == "tool_use":
            parts.append(ToolCallPart(id=block["id"], name=block["name"], input=block.get("input") or {}))

    return ChatMessage(role="assistant", parts=parts, provider_raw={"provider": PROVIDER, "content": replay})
