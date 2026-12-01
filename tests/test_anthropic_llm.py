"""AnthropicLLMProvider against a fake SDK client: no network, real SDK response types."""

from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage

from onboarding_agent.adapters.providers.anthropic_llm import BINDING_BETA, FALLBACK_BETA, AnthropicLLMProvider
from onboarding_agent.adapters.interfaces.llm import (
    ChatMessage, LLMError, SystemSegment, TextDelta, TextPart, ToolCallPart, ToolCallRequested, ToolResultPart,
    ToolSpec, TurnComplete,
)


def beta_message(content: list[dict], stop_reason: str = "end_turn", model: str = "claude-opus-5-5") -> BetaMessage:
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": model,
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 100,
                  "cache_creation_input_tokens": 20},
    })


class FakeStream:
    def __init__(self, texts: list[str], final, error: Exception | None = None, mid_error: Exception | None = None):
        self._texts, self._final, self._error, self._mid_error = texts, final, error, mid_error

    async def __aenter__(self):
        if self._error:
            raise self._error
        return self

    async def __aexit__(self, *exc):
        return False

    async def __aiter__(self):
        yield SimpleNamespace(type="message_start")
        for t in self._texts:
            yield SimpleNamespace(type="text", text=t)
        if self._mid_error:
            raise self._mid_error

    async def get_final_message(self):
        return self._final


class FakeMessages:
    def __init__(self, stream: FakeStream):
        self.stream_obj, self.calls = stream, []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return self.stream_obj


def make_provider(stream: FakeStream, *, fallback: bool = True):
    client = SimpleNamespace(messages=FakeMessages(stream), beta=SimpleNamespace(messages=FakeMessages(stream)))
    provider = AnthropicLLMProvider(
        model="claude-opus-5-5", max_tokens=16000, effort="medium", refusal_fallback=fallback, client=client
    )
    return provider, client


async def collect(provider, **kw):
    kw.setdefault("system", [SystemSegment(text="rules", cacheable=True), SystemSegment(text="state")])
    kw.setdefault("messages", [ChatMessage.user("How much annual leave do I get?")])
    return [e async for e in provider.stream_turn(**kw)]


async def test_text_turn_streams_deltas_then_completes():
    final = beta_message([{"type": "thinking", "thinking": "", "signature": "sig"},
                          {"type": "text", "text": "You get 25 days."}])
    provider, client = make_provider(FakeStream(["You get ", "25 days."], final))
    events = await collect(provider)

    assert [e.text for e in events if isinstance(e, TextDelta)] == ["You get ", "25 days."]
    done = events[-1]
    assert isinstance(done, TurnComplete) and done.stop_reason == "end_turn"
    assert done.message.text == "You get 25 days."
    assert done.usage.cache_read_input_tokens == 100
    assert done.usage.cache_creation_input_tokens == 20
    # thinking block kept verbatim for replay, but not exposed as a neutral part
    assert done.message.provider_raw["content"][0]["type"] == "thinking"
    assert all(isinstance(p, TextPart) for p in done.message.parts)


async def test_request_shape():
    provider, client = make_provider(FakeStream([], beta_message([{"type": "text", "text": "ok"}])))
    tool = ToolSpec(name="get_leave_balance", description="d", input_schema={"type": "object", "properties": {}})
    await collect(provider, tools=[tool])

    call = client.beta.messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"] == {"effort": "medium"}
    assert call["cache_control"] == {"type": "ephemeral"}  # caches the conversation, not just the system prompt
    assert call["betas"] == [BINDING_BETA, FALLBACK_BETA] and call["fallbacks"] == "default"
    assert call["system"] == [
        {"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "state"},
    ]
    assert call["tools"][0]["name"] == "get_leave_balance"
    # Adaptive thinking; thinking blocks that no longer match the conversation are dropped, not a 400.
    assert call["thinking"] == {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    assert client.messages.calls == []


async def test_fallback_can_be_disabled():
    provider, client = make_provider(FakeStream([], beta_message([{"type": "text", "text": "ok"}])), fallback=False)
    await collect(provider)
    [call] = client.beta.messages.calls
    assert call["betas"] == [BINDING_BETA] and "fallbacks" not in call


async def test_tool_call_turn_and_replay():
    final = beta_message(
        [{"type": "thinking", "thinking": "", "signature": "sig"},
         {"type": "text", "text": "Let me check."},
         {"type": "tool_use", "id": "toolu_1", "name": "get_leave_balance", "input": {"leave_type": "annual"}}],
        stop_reason="tool_use",
    )
    provider, client = make_provider(FakeStream(["Let me check."], final))
    events = await collect(provider)

    calls = [e.call for e in events if isinstance(e, ToolCallRequested)]
    assert [(c.id, c.name, c.input) for c in calls] == [("toolu_1", "get_leave_balance", {"leave_type": "annual"})]
    assistant = events[-1].message
    assert events[-1].stop_reason == "tool_use"

    # Next turn: the assistant message replays raw blocks; tool results map to tool_result blocks.
    tool_result = ChatMessage(role="user", parts=[ToolResultPart(tool_call_id="toolu_1", content="20 days left")])
    history = [ChatMessage.user("How much leave?"), assistant, tool_result]
    await collect(provider, messages=history)
    sent = client.beta.messages.calls[-1]["messages"]
    assert sent[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert sent[2]["content"] == [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "20 days left", "is_error": False}]


async def test_history_from_another_provider_is_rebuilt_from_neutral_parts():
    # A company that switched LLM providers mid-conversation: the old assistant turns
    # have no Claude replay copy (or another provider's), so they must be rebuilt
    # from the neutral parts, and the foreign copy must never reach Claude.
    provider, client = make_provider(FakeStream([], beta_message([{"type": "text", "text": "ok"}])))
    parts = [TextPart(text="Let me check."),
             ToolCallPart(id="call_1", name="get_leave_balance", input={"leave_type": "annual"})]
    history = [
        ChatMessage.user("How much leave?"),
        ChatMessage(role="assistant", parts=parts),                                        # no provider_raw
        ChatMessage(role="user", parts=[ToolResultPart(tool_call_id="call_1", content="20 days left")]),
        ChatMessage(role="assistant", parts=[TextPart(text="You have 20 days.")],
                    provider_raw={"provider": "other", "content": [{"type": "secret_block"}]}),
        ChatMessage.user("Thanks"),
    ]
    await collect(provider, messages=history)
    sent = client.beta.messages.calls[-1]["messages"]
    assert sent[1] == {"role": "assistant", "content": [
        {"type": "text", "text": "Let me check."},
        {"type": "tool_use", "id": "call_1", "name": "get_leave_balance", "input": {"leave_type": "annual"}},
    ]}
    assert sent[3] == {"role": "assistant", "content": [{"type": "text", "text": "You have 20 days."}]}


async def test_mid_stream_fallback_drops_declined_tool_calls_and_thinking():
    final = beta_message(
        [{"type": "thinking", "thinking": "", "signature": "declined"},
         {"type": "text", "text": "Partial "},
         {"type": "tool_use", "id": "toolu_bad", "name": "x", "input": {}},
         {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"},
          "trigger": {"type": "refusal", "category": None}},
         {"type": "text", "text": "answer."}],
        model="claude-opus-5",
    )
    provider, _ = make_provider(FakeStream([], final))
    done = (await collect(provider))[-1]

    assert done.model == "claude-opus-5"
    assert done.message.text == "Partial answer."
    assert done.message.tool_calls == []  # never execute a tool call from the declined attempt
    assert [b["type"] for b in done.message.provider_raw["content"]] == ["text", "fallback", "text"]


async def test_refusal_stop_reason():
    provider, _ = make_provider(FakeStream([], beta_message([], stop_reason="refusal")))
    done = (await collect(provider))[-1]
    assert done.stop_reason == "refusal" and done.message.parts == []


REQ = httpx2.Request("POST", "https://api.test")


def status_error(status: int) -> anthropic.APIStatusError:
    return anthropic.APIStatusError(f"status {status}", response=httpx2.Response(status, request=REQ), body=None)


@pytest.mark.parametrize("error,retryable", [
    (anthropic.APIConnectionError(request=REQ), True),
    (anthropic.RateLimitError("slow down", response=httpx2.Response(429, request=REQ), body=None), True),
    (status_error(408), True),   # request timeout
    (status_error(409), True),   # conflict
    (status_error(500), True),
    (status_error(529), True),   # overloaded
    (anthropic.BadRequestError("bad", response=httpx2.Response(400, request=REQ), body=None), False),
    (status_error(401), False),
])
async def test_errors_are_mapped(error, retryable):
    provider, _ = make_provider(FakeStream([], None, error=error))
    with pytest.raises(LLMError) as info:
        await collect(provider)
    assert info.value.retryable is retryable


async def test_error_can_arrive_after_text_was_streamed():
    # The interface contract: LLMError may follow TextDeltas, with no TurnComplete.
    stream = FakeStream(["Your leave balance", " is 12 days, and"], None,
                        mid_error=anthropic.APIConnectionError(request=REQ))
    provider, _ = make_provider(stream)
    seen = []
    with pytest.raises(LLMError) as info:
        async for event in provider.stream_turn(system=[], messages=[ChatMessage.user("leave?")]):
            seen.append(event)
    assert [e.text for e in seen] == ["Your leave balance", " is 12 days, and"]
    assert not any(isinstance(e, TurnComplete) for e in seen)
    assert info.value.retryable
