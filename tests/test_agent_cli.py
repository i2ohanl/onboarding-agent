"""The terminal client: rendering events, and the read → turn → save loop (scripted model, no MongoDB)."""

import io

from agent_helpers import NOW, reply
from test_agent import BOTH_FIELDS, ready_for_details, setup

from onboarding_agent.adapters.base import ActionStatus
from onboarding_agent.adapters.interfaces.llm import ChatMessage, TextPart
from onboarding_agent.agent.cli import TerminalRenderer, chat, print_recent
from onboarding_agent.agent.stores.conversations import ConversationConflict
from onboarding_agent.models.agent.events import (
    ActionOutcome,
    Citation,
    ConfirmationDetail,
    ConfirmationRequest,
    TextChunk,
    TurnEnd,
)


class MemoryConversations:
    def __init__(self, conflict_once: bool = False) -> None:
        self.saved = {}
        self.conflict_once = conflict_once

    async def save(self, conversation, now):
        if self.conflict_once:
            self.conflict_once = False
            raise ConversationConflict("changed elsewhere")
        saved = conversation.model_copy(update={"version": conversation.version + 1, "updated_at": now})
        self.saved[saved.id] = saved
        return saved

    async def get(self, employee_id, conversation_id):
        c = self.saved.get(conversation_id)
        return c if c and c.employee_id == employee_id else None

    async def latest(self, employee_id):
        return None


def lines(*typed):
    queue = list(typed)

    async def read(prompt):
        return queue.pop(0) if queue else None

    return read


def test_renderer_shows_text_citations_and_footnotes():
    out = io.StringIO()
    r = TerminalRenderer(out)
    r.start("Wren")
    for e in (TextChunk(text="You get 25 days"), Citation(number=1, policy_id="p", label="UK Annual Leave Policy, Entitlement"),
              TextChunk(text="."), TurnEnd(reason="complete")):
        r.show(e)
    assert out.getvalue() == "Wren: You get 25 days[1].\n    [1] UK Annual Leave Policy, Entitlement\n"


def test_renderer_shows_confirmations_outcomes_and_interruptions():
    out = io.StringIO()
    r = TerminalRenderer(out)
    r.show(ConfirmationRequest(id="c", action="escalate", summary="I'll email the People Team. OK?",
                               details=(ConfirmationDetail(label="Message", value="line one\nline two"),)))
    r.show(ActionOutcome(confirmation_id="c", status=ActionStatus.NOT_CONNECTED, message="I couldn't send it."))
    r.show(TurnEnd(reason="interrupted", message="Sorry, cut off.", retryable=True))
    assert out.getvalue() == (
        "\n? I'll email the People Team. OK?\n    Message: line one\n      line two\n"
        "✗ I couldn't send it.\n⚠ Sorry, cut off.\n"
    )


async def test_chat_runs_turns_and_saves_after_each(london_employee):
    s = setup(london_employee, reply("Hello!"), reply("Bye!"))
    store = MemoryConversations()
    out = io.StringIO()
    await chat(s.agent, store, s.conversation, lines("hi", "  ", "thanks", "/quit"), agent_name="Wren", out=out,
               clock=lambda: NOW)
    assert out.getvalue() == "Wren: Hello!\nWren: Bye!\n"
    [saved] = store.saved.values()
    assert saved.version == 2 and [t.text for t in saved.transcript()] == ["hi", "Hello!", "thanks", "Bye!"]


async def test_chat_answers_a_confirmation_with_y(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Done!"))
    await ready_for_details(s)
    out = io.StringIO()
    await chat(s.agent, MemoryConversations(), s.conversation, lines("M, vegetarian", "y"), agent_name="Wren",
               out=out, clock=lambda: NOW)
    assert "? I'll update your tshirt size to M" in out.getvalue()
    assert "✓ I've updated" in out.getvalue() and "Wren: Done!\n" in out.getvalue()
    assert s.hr.writes


async def test_chat_refuses_an_overlong_message_without_calling_the_model(london_employee):
    s = setup(london_employee)
    out = io.StringIO()
    await chat(s.agent, MemoryConversations(), s.conversation, lines("x" * 5000), agent_name="Wren", out=out)
    assert "too long" in out.getvalue() and s.llm.requests == []


async def test_chat_reloads_after_a_conflict(london_employee):
    s = setup(london_employee, reply("Hello!"))
    out = io.StringIO()
    await chat(s.agent, MemoryConversations(conflict_once=True), s.conversation, lines("hi"), agent_name="Wren", out=out)
    assert "changed somewhere else" in out.getvalue()


def test_resuming_shows_recent_lines_without_markers_and_the_open_question(london_employee):
    s = setup(london_employee)
    s.conversation.messages = [
        ChatMessage(role="user", parts=[TextPart(text="Current information (from the system, not the employee; ..."),
                                        TextPart(text="holiday?")]),
        ChatMessage(role="assistant", parts=[TextPart(text="25 days [P1].")]),
    ]
    out = io.StringIO()
    print_recent(s.conversation, "Wren", out)
    assert out.getvalue() == "… earlier in this conversation:\nyou: holiday?\nWren: 25 days.\n"
